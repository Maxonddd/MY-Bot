"""The answering path: one understanding step, fused search, the re-ranker as the single judge, the persona
prompt, and the core guardrails. Without a language model the understanding step is skipped. The hand-over
paths (explicit request, frustration, no answer) work the same as always."""
import asyncio

import pytest

from app.chat import understand as pipeline_v2
from app.chat.service import ChatService
from app.db.session import get_session
from app.handoff.tickets import ContactDetails
from app.handoff.triggers import is_explicit_request
from app.llm.prompts import GenerationRequest, build_messages
from app.retrieval import retriever as retriever_mod
from app.retrieval.retriever import Retriever
from tests.test_new_features import client  # noqa: F401

LIBRARY = "מה שעות הפתיחה של הספרייה?"


class LLM:
    """Understanding replies with the given text; answers with the given text; remembers what it was asked."""
    name = "fake"

    def __init__(self, understanding: str = "", answer: str = "[[NO_ANSWER]]"):
        self.understanding, self.answer = understanding, answer
        self.requests: list[GenerationRequest] = []
        self.understood_calls = 0

    async def complete(self, system, user):
        if "INTENT:" in system:
            self.understood_calls += 1
            return self.understanding
        return "שלום! 😊"

    async def stream(self, req: GenerationRequest):
        self.requests.append(req)
        yield self.answer


def _run(site, llm, *questions, conv_id=None):
    """Asks the questions in one conversation; returns (all events per question, conversation id)."""
    out = []
    with get_session() as s:
        svc = ChatService(s, site, llm=llm)

        async def run():
            nonlocal conv_id
            for q in questions:
                evs = [e async for e in svc.handle(q, conversation_id=conv_id)]
                conv_id = next(e["conversation_id"] for e in evs if e["type"] == "meta")
                out.append(evs)

        asyncio.run(run())
    return out, conv_id


def _final(events):
    return [e for e in events if e["type"] == "final"][-1]


# ---------------------------------------------------------------- understanding


def test_understanding_reply_is_read_and_the_original_is_always_searched():
    u = pipeline_v2.parse("INTENT: site\nQUESTION: מתי נוסדה מילגם?\nSEARCH: שנת הקמה מילגם\nSEARCH: היסטוריה",
                          "מתי נוסד מילם")
    assert u.ok and u.intent == "site" and u.question == "מתי נוסדה מילגם?"
    assert u.queries("מתי נוסד מילם") == ["מתי נוסד מילם", "מתי נוסדה מילגם?", "שנת הקמה מילגם", "היסטוריה"]


def test_unreadable_understanding_means_the_message_as_written():
    for bad in ("", "sure! here you go", "INTENT: banana\nQUESTION: x"):
        u = pipeline_v2.parse(bad, "מה שעות הפתיחה?")
        assert not u.ok and u.intent == "site" and u.queries("מה שעות הפתיחה?") == ["מה שעות הפתיחה?"]


def test_understood_question_goes_to_the_model_with_the_visitors_own():
    from app.llm.prompts import Passage

    p = [Passage(1, "ספרייה", "http://x", "הספרייה פתוחה 8:00-20:00")]
    system, m = build_messages(GenerationRequest("מתי פתוח הסיפריה", "he", "הדגמה", p,
                                                 understood="מה שעות הפתיחה של הספרייה?"))
    assert "service representative" in system and "[[NO_ANSWER]]" in system
    assert "Understood as: מה שעות הפתיחה של הספרייה?" in m[-1]["content"]
    _, same = build_messages(GenerationRequest("מתי פתוח?", "he", "הדגמה", p, understood="מתי פתוח?"))
    assert "Understood as" not in same[-1]["content"]


# ---------------------------------------------------------------- search


def test_fused_search_finds_the_page_from_any_wording(site, ingested):
    with get_session() as s:
        r = Retriever(s)
        typo = r.search(site.id, ["מתי פתוחה הסיפריה"])
        both = r.search(site.id, ["מתי פתוחה הסיפריה", LIBRARY])
        wrong = r.search(site.id, [LIBRARY, "מה שכר הלימוד?"])  # a wrong rewrite only adds candidates
    assert "library" in both.results[0].chunk.url and both.confidence >= typo.confidence
    assert any("library" in x.chunk.url for x in wrong.results[:3])


def test_reranker_is_the_single_judge(site, ingested, monkeypatch):
    class Judge:
        def __init__(self, good):
            self.good = good

        def scores(self, query, items):
            return [self.good if "library" in it.chunk.url else 0.01 for it in items]

    with get_session() as s:
        r = Retriever(s)
        monkeypatch.setattr(retriever_mod, "get_reranker", lambda: Judge(0.93))
        found = r.search(site.id, ["שאלה כלשהי על הקמפוס", LIBRARY])
        assert found.judged and found.confidence == pytest.approx(0.93) and "library" in found.results[0].chunk.url
        assert found.answers()
        monkeypatch.setattr(retriever_mod, "get_reranker", lambda: Judge(0.02))
        low = r.search(site.id, [LIBRARY])
        assert not low.answers()  # below the gate: not answered from the site


# ---------------------------------------------------------------- answers


def test_typo_question_is_understood_and_answered(site, ingested):
    llm = LLM("INTENT: site\nQUESTION: מה שעות הפתיחה של הספרייה?\nSEARCH: שעות פתיחה ספרייה",
              "הספרייה פתוחה בימים א'-ה' בין **8:00** ל-**20:00** [1]")
    if True:
        (evs,), _ = _run(site, llm, "מתי פתוחה הסיפריה")
    final = _final(evs)
    assert final["kind"] == "answer" and "8:00" in final["text"]
    assert any("library" in src["url"] for src in final["sources"])
    assert llm.requests[-1].understood == "מה שעות הפתיחה של הספרייה?"


def test_invented_fact_is_never_shown(site, ingested):
    llm = LLM("INTENT: site\nQUESTION: מה שעות הפתיחה של הספרייה?", "הספרייה פתוחה עד 23:45 בלילה [1]")
    if True:  # facts are always checked
        (evs,), _ = _run(site, llm, LIBRARY)
    final = _final(evs)
    assert "23:45" not in final["text"] and final["kind"] != "answer"


def test_unreadable_understanding_still_answers(site, ingested):
    llm = LLM("I think the user wants the library", "הספרייה פתוחה בימים א'-ה' 8:00-20:00 [1]")
    if True:
        (evs,), _ = _run(site, llm, LIBRARY)
    assert _final(evs)["kind"] == "answer"


def test_offtopic_is_declined_kindly(site, ingested):
    llm = LLM("INTENT: other\nQUESTION: מי ניצח במונדיאל 1986?")
    if True:
        (evs,), _ = _run(site, llm, "מי ניצח במונדיאל 1986?")
    final = _final(evs)
    assert final["kind"] == "smalltalk" and not llm.requests  # nothing generated from the site


def test_offline_skips_the_understanding_and_still_answers(site, ingested, monkeypatch):
    from app.llm.providers import get_llm

    def boom(*a, **k):
        raise AssertionError("no AI call offline")

    llm = get_llm()
    monkeypatch.setattr(llm, "complete", boom, raising=False)
    (evs,), _ = _run(site, llm, LIBRARY)
    assert _final(evs)["kind"] == "answer"


# ---------------------------------------------------------------- hand-over (all three triggers)


def _has_form(events):
    return any(e["type"] == "handoff_form" for e in events) or any(
        e.get("kind") == "clarify" and e["type"] == "message" for e in events)


def test_explicit_request_by_pattern_and_by_understanding(site, ingested):
    if True:
        (evs,), _ = _run(site, LLM(), "אפשר נציג?")  # caught by the pattern, before any AI step
        assert _has_form(evs)
        text = "אפשר לקבל טיפול אישי בפנייה שלי?"
        assert not is_explicit_request(text)
        llm = LLM("INTENT: person\nQUESTION: אפשר לדבר עם נציג?")
        (evs,), _ = _run(site, llm, text)  # only the understanding step sees it
    assert _has_form(evs) and not llm.requests


def test_frustration_hands_over(site, ingested):
    llm = LLM("INTENT: site\nQUESTION: x")
    if True:
        (evs,), _ = _run(site, llm, "זה ממש מעצבן, אתה לא עוזר בכלל!!!")
    assert _has_form(evs) and llm.understood_calls == 0


def test_no_answer_asks_back_then_offers_a_person_with_summary_and_card(site, ingested):
    llm = LLM("INTENT: site\nQUESTION: האם יש בריכה אולימפית?")  # the model never finds it in the passages
    questions = ["האם יש בריכה אולימפית?", "יש מקום לשחות בקמפוס?", "איפה שוחים אצלכם?",
                 "יש בריכה?", "בריכת שחייה קיימת?", "אפשר לשחות?"]
    if True:
        runs, conv_id = _run(site, llm, *questions)
    kinds = [_final(evs)["kind"] if any(e["type"] == "final" for e in evs) else "handoff" for evs in runs]
    assert kinds[0] in ("abstain", "clarify")  # first a search and a question back, never a person at once
    first_form = next(i for i, evs in enumerate(runs) if _has_form(evs))
    assert first_form >= 1
    with get_session() as s:
        svc = ChatService(s, site, llm=llm)
        conv = svc.get_conversation(conv_id)
        if conv.handoff_state == "clarify":  # the department asks one question first
            conv.handoff_state, conv.clarify_answer = "collect", "בריכה"
        res = asyncio.run(svc.submit_contact(conv, ContactDetails(name="ישראל ישראלי", phone="0501234567")))
        assert res["ok"] and res["contact_card"]
        from app.db.models import Ticket

        t = s.get(Ticket, res["ticket_id"])
        assert t.summary and t.reason == "no_answer"


# ---------------------------------------------------------------- v1 against v2 comparison


def test_typo_variants_look_like_real_mistakes():
    from app.quality.e2e import typo, typo_question

    assert typo("מילגם") == "מילם"  # the case from the field: "מתי נוסד מילם"
    assert typo("אבגד") == "אגבד" and typo("אבג") is None
    assert typo_question("מתי נוסדה מילגם?", {"מילגם"}) == "מתי נוסדה מילם?"


def test_end_to_end_report_scores_the_whole_chat_and_keeps_history(site, ingested, monkeypatch, tmp_path):
    import re

    from sqlalchemy import delete, func, select

    from app.db.models import CheckQuestion, Conversation
    from app.llm import providers
    from app.quality import checks, e2e

    class E2ELLM(LLM):
        async def complete(self, system, user):
            if "INTENT:" in system:
                q = re.search(r"New message: (.*)", user).group(1)
                return f"INTENT: {'other' if 'מונדיאל' in q else 'site'}\nQUESTION: {q}"
            return "שלום"

        async def stream(self, req):
            self.requests.append(req)
            ok = any("8:00" in p.text for p in req.passages) and "ספרי" in req.question
            yield "הספרייה פתוחה בימים א'-ה' 8:00-20:00 [1]" if ok else "[[NO_ANSWER]]"

    monkeypatch.setattr(providers, "get_llm", lambda: E2ELLM())
    monkeypatch.setattr(e2e, "_path", lambda site_id, suffix: tmp_path / f"{suffix}.json")
    with get_session() as s:
        cq = checks.add(s, site.id, "מה שעות הפתיחה של הספרייה במכללה?", "הספרייה פתוחה בימים א'-ה' 8:00-20:00")
        s.commit()
        cq_id = s.scalar(select(CheckQuestion.id).where(CheckQuestion.question == cq.question))
        convs = s.scalar(select(func.count(Conversation.id)))
    try:
        first = asyncio.run(e2e.run(site.id))
        second = asyncio.run(e2e.run(site.id))
    finally:
        with get_session() as s:
            s.execute(delete(CheckQuestion).where(CheckQuestion.id == cq_id))
            s.commit()
    groups = {i["group"] for i in first["items"]}
    assert {"checks", "natural", "typos", "offtopic", "missing"} <= groups
    mine = next(i for i in first["items"] if i["q"] == cq.question)
    assert mine["res"]["kind"] == "answer" and mine["res"]["grade"] == "ok"
    assert first["row"]["declined"] == 100.0 and first["row"]["admitted"] == 100.0
    runs = e2e.latest(site.id)["runs"]
    assert len(runs) == 2 and runs[0]["created_at"] == second["created_at"]  # newest first, both kept
    assert [i["q"] for i in second["items"]] == [i["q"] for i in first["items"]]  # the same questions
    with get_session() as s:
        assert s.scalar(select(func.count(Conversation.id))) == convs  # throw-away conversations


def test_english_named_bot_gets_its_hebrew_name(site, ingested):
    """A bot configured with an English name ("Milgam") writes its Hebrew name to visitors and fixes typos in
    it. This used to fail silently (a missing import): the prompts got the English name and the spelling
    fixer got no organisation names at all."""
    from app.chat.service import display_name, org_name_words

    english = site.model_copy(update={"name": "Demo College"})
    with get_session() as s:
        name = display_name(s, english, "he")  # must not raise
        words = org_name_words(s, english)
    assert name and "demo" in {w.lower() for w in words}


# ---------------------------------------------------------------- fixes after the first Milgam comparison


def test_reranker_scores_are_not_squeezed_by_a_second_sigmoid():
    """sentence-transformers already returns probabilities for bge-reranker-v2-m3. A second sigmoid turned an
    unrelated question's ~0.00 into 0.50 (seen on Milgam: 0.500-0.501 unrelated, 0.525-0.731 related)."""
    import numpy as np

    from app.retrieval.retriever import CrossEncoderReranker

    class nn:  # stand-ins for torch.nn.Sigmoid / torch.nn.Identity (torch is not needed for the tests)
        class Sigmoid:
            pass

        class Identity:
            pass

    class Model:
        def __init__(self, act):
            self.activation_fn = act

    r = CrossEncoderReranker.__new__(CrossEncoderReranker)
    r.gives_probabilities = CrossEncoderReranker._applies_sigmoid(Model(nn.Sigmoid()))
    assert r.gives_probabilities is True
    assert np.allclose(r._probs([0.0004, 0.93]), [0.0004, 0.93])  # kept as they are
    r.gives_probabilities = CrossEncoderReranker._applies_sigmoid(Model(nn.Identity()))
    assert r.gives_probabilities is False
    assert np.allclose(r._probs([-8.0, 3.0]), [1 / (1 + np.exp(8)), 1 / (1 + np.exp(-3))], atol=1e-6)
    r.gives_probabilities = None  # unknown version: decided by the values
    assert np.allclose(r._probs([0.2, 0.9]), [0.2, 0.9]) and r._probs([-5.0, 2.0])[0] < 0.01


class _AllRelevant:
    def scores(self, query, items):
        return [0.9 for _ in items]


def test_general_knowledge_answer_is_not_given_for_a_non_site_question(site, ingested, monkeypatch):
    monkeypatch.setattr(retriever_mod, "get_reranker", lambda: _AllRelevant())  # the search lets it through
    llm = LLM("INTENT: general\nQUESTION: מי זכה במונדיאל 1986?", "ארגנטינה זכתה בגביע העולם בכדורגל.")
    if True:
        (evs,), _ = _run(site, llm, "מי זכה במונדיאל 1986?")
    final = _final(evs)
    assert final["kind"] == "smalltalk" and "ארגנטינה" not in final["text"]


def test_site_question_answer_is_not_blocked_by_low_overlap(site, ingested, monkeypatch):
    monkeypatch.setattr(retriever_mod, "get_reranker", lambda: _AllRelevant())
    llm = LLM("INTENT: site\nQUESTION: מה שעות הפתיחה של הספרייה?", "אפשר להגיע מוקדם בבוקר ועד הערב [1]")
    if True:
        (evs,), _ = _run(site, llm, LIBRARY)
    assert _final(evs)["kind"] == "answer"  # the overlap guard is only for messages that are not about the site


def test_understanding_gets_the_organisation_name_only(site, ingested, monkeypatch):
    seen = {}
    real = pipeline_v2.understand

    async def spy(llm, text, **kw):
        seen.update(kw)
        return await real(llm, text, **kw)

    monkeypatch.setattr(pipeline_v2, "understand", spy)
    if True:
        _run(site, LLM("INTENT: site\nQUESTION: " + LIBRARY, "[[NO_ANSWER]]"), LIBRARY)
    with get_session() as s:
        from app.chat.service import display_name

        assert seen["names"] == display_name(s, site, "he") == seen["site_name"]


def test_ollama_connection_is_tried_again(monkeypatch):
    import httpx

    from app.llm import providers

    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectTimeout("busy", request=request)
        if request.content and b'"stream": true' in request.content.replace(b'"stream":true', b'"stream": true'):
            return httpx.Response(200, text='{"message":{"content":"שלום"}}\n{"done":true}\n')
        return httpx.Response(200, json={"message": {"content": "תשובה"}})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    async def no_wait(_):
        return None

    monkeypatch.setattr(providers.asyncio, "sleep", no_wait)
    p = providers.OpenAIProvider(model="chatbot-he", base_url="http://localhost:11434/v1", api_key="ollama")
    assert asyncio.run(p.complete("s", "u")) == "תשובה" and calls["n"] == 2

    calls["n"] = 0

    async def stream():
        return "".join([t async for t in p._ollama_stream([{"role": "user", "content": "x"}])])

    assert asyncio.run(stream()) == "שלום" and calls["n"] == 2

    def always_down(request):
        raise httpx.ConnectError("down", request=request)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(always_down), **kw))
    with pytest.raises(httpx.ConnectError):
        asyncio.run(p.complete("s", "u"))  # gives up after the extra tries, with the real error


def test_persona_prompt_forbids_filling_gaps_by_inference():
    """Seen on Milgam: "the level of education is not stated, but it can be inferred that a degree is relevant"."""
    from app.llm.prompts import SYSTEM_PROMPT

    assert "can be inferred" in SYSTEM_PROMPT and "not on the site" in SYSTEM_PROMPT
    assert "A clear conclusion from the" not in SYSTEM_PROMPT


def test_question_set_of_the_v1_v2_comparison_goes_on(site, monkeypatch, tmp_path):
    """The questions saved by the v1/v2 comparison are the end-to-end report's questions (comparable scores),
    with the "missing" group added once; its v2 row is the first point of the history."""
    import json

    from app.quality import e2e

    monkeypatch.setattr(e2e, "_path", lambda site_id, suffix: tmp_path / f"{suffix}.json")
    old = [{"q": "שאלה ישנה", "group": "natural"}]
    (tmp_path / "pipelines.questions.json").write_text(json.dumps({"items": old}), encoding="utf-8")
    (tmp_path / "pipelines.json").write_text(json.dumps({"created_at": "2026-12-03T16:36:00+00:00", "rows": [
        {"pipeline": "v1", "answered": 82.8}, {"pipeline": "v2", "answered": 100.0}]}), encoding="utf-8")
    items = asyncio.run(e2e.questions(site, LLM()))
    assert items[0] == old[0] and {i["group"] for i in items[1:]} == {"missing"}
    assert asyncio.run(e2e.questions(site, LLM())) == items  # saved: the next run asks the same
    runs = e2e.latest(site.id)["runs"]
    assert runs[0]["row"] == {"answered": 100.0} and runs[0]["label"].startswith("v2")

def test_test_runs_wait_for_visitors_and_do_not_block_them(site, ingested, monkeypatch):
    """The check questions and the end-to-end report are the bot's own questions: they never count as a
    visitor (so learning does not wait for them), and they wait while a visitor is being answered."""
    import time

    from app import activity

    seen = []
    real_enter = activity.chat_turn.__enter__

    def spy(self):
        seen.append(1)
        return real_enter(self)

    monkeypatch.setattr(activity.chat_turn, "__enter__", spy)
    with get_session() as s:
        svc = ChatService(s, site, llm=LLM("INTENT: site\nQUESTION: " + LIBRARY), internal=True)

        async def ask():
            return [e async for e in svc.handle(LIBRARY)]

        asyncio.run(ask())
    assert seen == []  # not a visitor

    monkeypatch.setattr(activity, "POLL", 0.01)
    monkeypatch.setattr(activity, "_last_chat", time.monotonic())  # a visitor just asked
    st = {}
    t0 = time.monotonic()
    monkeypatch.setattr(activity, "MAX_CHAT_WAIT", 0.05)
    asyncio.run(activity.wait_for_visitors(st))
    assert time.monotonic() - t0 >= 0.04 and "waiting" not in st


# ---------------------------------------------------------------- fixes after Mey Yavne, One Zero and Kannot


def test_understanding_survives_markdown_numbering_and_comma_lists():
    u = pipeline_v2.parse("הנה הניתוח:\n1. **INTENT:** site\n2. **QUESTION:** איך מתקבלים לכפר הנוער כנות?\n"
                          "3. **SEARCH:** קבלה, הרשמה; תנאי קבלה", "ואיך מתקבלים אליו")
    assert u.ok and u.question == "איך מתקבלים לכפר הנוער כנות?"
    assert u.searches == ["קבלה", "הרשמה", "תנאי קבלה"]  # one search each, not one long phrase


def test_unreadable_understanding_of_a_follow_up_reads_it_with_the_question_before(site, ingested, monkeypatch):
    seen = []
    real = Retriever.search

    def spy(self, site_id, queries, *a, **kw):
        seen.append((list(queries) if not isinstance(queries, str) else [queries], kw.get("judge_query")))
        return real(self, site_id, queries, *a, **kw)

    monkeypatch.setattr(Retriever, "search", spy)
    llm = LLM("I am not sure what the visitor means", "הספרייה פתוחה בימים א'-ה' 8:00-20:00 [1]")
    _run(site, llm, LIBRARY, "ומתי היא סגורה?")
    queries, judge = seen[-1]
    assert "ומתי היא סגורה?" in queries and f"{LIBRARY} ומתי היא סגורה?" in queries
    assert judge == f"{LIBRARY} ומתי היא סגורה?"


def test_one_or_two_loose_words_need_a_stronger_match(site, ingested, monkeypatch):
    from app.chat.service import is_loose_words

    assert is_loose_words("חדווה") and is_loose_words("שכר לימוד")
    assert not is_loose_words("מה שכר הלימוד?") and not is_loose_words("כמה עולה שכר לימוד")

    class Judge:
        def scores(self, query, items):
            return [0.12 for _ in items]  # above the gate for a question, below it for loose words

    monkeypatch.setattr(retriever_mod, "get_reranker", lambda: Judge())
    with get_session() as s:
        found = Retriever(s).search(site.id, "ספרייה")
    assert found.answers() and not found.answers(loose=True)


def test_answer_without_sources_that_shares_nothing_with_the_site_is_not_given(site, ingested):
    llm = LLM("INTENT: site\nQUESTION: " + LIBRARY, "יזלמה היא מילה בסלנג שמשמעותה לצאת לבלות.")
    (evs,), _ = _run(site, llm, LIBRARY)
    final = _final(evs)
    assert final["kind"] != "answer" and "יזלמה" not in final["text"]


def test_answer_label_and_placeholders_never_reach_the_visitor():
    from app.chat.guardrails import visible_answer

    assert visible_answer("**תשובה:** הספרייה פתוחה עד 20:00 [1]") == "הספרייה פתוחה עד 20:00 [1]"
    assert visible_answer("הבנק הוקם בשנת [שנה לא מצוינת].\nהוא בנק דיגיטלי [2]") == "הוא בנק דיגיטלי [2]"
    assert visible_answer("ראו סעיף [1] ו-[2]") == "ראו סעיף [1] ו-[2]"  # citations stay


def test_knowledge_card_reads_a_phone_written_as_one_string():
    """One Zero / Kannot log: phones=['+', '9', '7', '2', ...]: a single string was read letter by letter."""
    from app.knowledge.profile import verify

    src = "כפר הנוער כנות. טלפון: +972 8-854-8111, פקס 08-8548112. מייל info@knot.org.il. נוסד בשנת 1950."
    card = verify({"phones": "+972 8-854-8111, 08-8548112", "emails": "info@knot.org.il",
                   "history": "הוקם בשנת [שנה לא מצוינת]"}, src)
    assert card["phones"] == ["+972 8-854-8111", "08-8548112"] and card["emails"] == ["info@knot.org.il"]
    assert card["history"] == ""  # a placeholder is not a fact


def test_thin_pages_get_no_ai_questions():
    from app.knowledge.enrich import is_thin

    assert is_thin("גלריה\nתמונה 1\nתמונה 2")
    assert is_thin("\n".join(f"אירוע {i}" for i in range(40)))  # a list of captions, not sentences
    assert not is_thin("הספרייה של המכללה פתוחה לסטודנטים בימים ראשון עד חמישי בין השעות שמונה בבוקר לשמונה "
                       "בערב. אפשר לשאול ספרים, ללמוד בחדרי הלימוד השקטים ולהשתמש במחשבים. בימי שישי הספרייה סגורה.")


# ---------------------------------------------------------------- conversation commands in plain words


def test_command_words():
    from app.nlp.commands import is_end, is_new_chat, rework

    for t in ("סיים את השיחה", "לסיים שיחה", "סגור את הצ'אט", "אין לי עוד שאלות תודה", "זהו תודה ביי", "end chat"):
        assert is_end(t), t
    assert not is_end("זהו?") and not is_end("מתי הספרייה נסגרת?") and not is_end("תסגור את המשמרת")
    assert is_end("לא תודה", after_anything_else=True) and not is_end("לא תודה")  # only after "anything else?"
    for t in ("שיחה חדשה", "התחל מחדש", "בוא נתחיל מההתחלה", "נקה שיחה", "start over"):
        assert is_new_chat(t), t
    assert rework("תסכם בקצרה") == "shorter" and rework("תרחיב על זה") == "longer"
    assert rework("תסביר במילים פשוטות") == "simpler" and rework("אפשר יותר פרטים?") == "longer"
    assert rework("תסכם לי את תנאי הקבלה") is None  # a new question, not a command on the last answer
    assert rework("מה שעות הפתיחה בקצרה") is None


def test_ending_the_chat_in_words_really_closes_it(site, ingested):
    from app.db.models import Conversation

    llm = LLM("INTENT: site\nQUESTION: " + LIBRARY, "הספרייה פתוחה בימים א'-ה' 8:00-20:00 [1]")
    (first, bye), conv_id = _run(site, llm, LIBRARY, "סיים את השיחה")
    final = _final(bye)
    assert final["kind"] == "closed" and final["closed"] is True
    with get_session() as s:
        assert s.get(Conversation, conv_id).closed_at is not None
    (again,), new_id = _run(site, llm, LIBRARY, conv_id=conv_id)
    assert new_id != conv_id  # the next message starts a new conversation


def test_no_thanks_after_anything_else_closes(site, ingested):
    from app.chat import live
    from app.db.models import Conversation

    llm = LLM("INTENT: site\nQUESTION: " + LIBRARY, "הספרייה פתוחה בימים א'-ה' 8:00-20:00 [1]")
    (_,), conv_id = _run(site, llm, LIBRARY)
    with get_session() as s:
        conv = s.get(Conversation, conv_id)
        live._system(s, conv, "idle_check", live.text("idle_check", "he", minutes=3), role="assistant")
        s.commit()
    (evs,), _ = _run(site, llm, "לא תודה", conv_id=conv_id)
    assert _final(evs).get("closed") is True


def test_new_chat_in_words(site, ingested):
    from app.db.models import Conversation

    llm = LLM("INTENT: site\nQUESTION: " + LIBRARY, "הספרייה פתוחה בימים א'-ה' 8:00-20:00 [1]")
    (_, reset), conv_id = _run(site, llm, LIBRARY, "בוא נתחיל מההתחלה")
    assert any(e["type"] == "reset" for e in reset)
    with get_session() as s:
        assert s.get(Conversation, conv_id).closed_at is not None


def test_rework_of_the_last_answer_uses_its_pages_without_a_new_search(site, ingested, monkeypatch):
    calls = []
    real = Retriever.search

    def spy(self, *a, **kw):
        calls.append(a)
        return real(self, *a, **kw)

    monkeypatch.setattr(Retriever, "search", spy)
    llm = LLM("INTENT: site\nQUESTION: " + LIBRARY, "הספרייה פתוחה בימים א'-ה' 8:00-20:00 [1]")
    (_, short), _ = _run(site, llm, LIBRARY, "תסכם בקצרה")
    assert len(calls) == 1  # only the first question searched
    req = llm.requests[-1]
    assert "תסכם בקצרה" in req.question and "Your previous answer" in req.question and LIBRARY in req.question
    assert all("library" in p.url for p in req.passages) and req.style == "fact"
    assert _final(short)["kind"] == "answer"

    calls.clear()
    _run(site, llm, LIBRARY, "תסכם לי את תנאי הקבלה")  # a new question: searched as usual
    assert len(calls) == 2


def test_a_page_with_nothing_to_learn_is_not_left_forever(site, ingested):
    """Kannot: 103 pages stayed "left to learn" after every run (galleries, widget text only). A page that was
    tried is marked for its current version; it is tried again only when its content changes."""
    from app.db.models import Page
    from app.knowledge.enrich import pages_to_do

    with get_session() as s:
        before = set(pages_to_do(s, site.id))
        page = s.get(Page, next(iter(before)))
        page.ai_skipped_hash = page.content_hash
        s.flush()
        for c in page.chunks:  # contexts done, so only the AI questions would keep it "left"
            c.context = c.context if c.context is not None else ""
        s.flush()
        assert page.id not in pages_to_do(s, site.id)
        page.content_hash = "changed"  # the page changed: it is tried again
        s.flush()
        assert page.id in pages_to_do(s, site.id)
        s.rollback()


def test_site_wide_lines_are_not_read_by_the_learning(site, ingested):
    """Kannot: every page began with an accessibility widget's help text; the learning read only that."""
    from app.db.models import Page
    from app.knowledge.embeddings import get_embedder
    from app.knowledge.enrich import enrich_page

    seen = []

    class Reader:
        name = "fake"

        async def complete(self, system, user):
            seen.append(user)
            return "SUMMARY: הספרייה\nQ: מתי הספרייה פתוחה?"

    with get_session() as s:
        page = next(p for p in s.query(Page).filter(Page.site_id == site.id) if "library" in p.url)
        own = [c for c in page.chunks if c.origin != "ai"]
        first = next(l.strip() for c in own for l in c.text.splitlines() if l.strip())
        asyncio.run(enrich_page(s, page, Reader(), get_embedder(), {first}))
        s.rollback()
    assert seen and first not in seen[0]
