"""Several separate questions in one message ("when was it founded, by whom, and what is studied in computer
science?"): split in the same understanding call (no extra AI call), each part searched on its own, one answer
that covers all of them, and a part the site does not answer said plainly. One question with several details of
the same thing ("when and where do I register?") is never split."""
import asyncio
import json
from pathlib import Path

import pytest

from app.chat import understand
from app.chat.service import ChatService
from app.chat.understand import separate_questions
from app.db.session import get_session
from app.llm.prompts import NO_ANSWER, GenerationRequest, Passage, build_messages

LIBRARY, TUITION, DORMS = "/students/library.html", "/students/tuition.html", "/students/dorms.html"


class SplittingLLM:
    """Understands like a real model would (with or without PART lines) and records every call."""
    name = "fake"

    def __init__(self, parts=(), intent="site"):
        self.parts, self.intent, self.calls, self.requests = list(parts), intent, [], []

    async def complete(self, system, user):
        self.calls.append("understand" if "INTENT:" in system else "other")
        q = user.split("New message:")[-1].strip()
        return f"INTENT: {self.intent}\nQUESTION: {q}\nSEARCH: {q}\n" + "".join(f"PART: {p}\n" for p in self.parts)

    async def stream(self, req: GenerationRequest):
        self.calls.append("answer")
        self.requests.append(req)
        yield "- **8:00 עד 20:00** [1]\n- **10,900 ש\"ח** [2]"


def _ask(site, llm, text):
    with get_session() as s:
        svc = ChatService(s, site, llm=llm)

        async def run():
            return [e async for e in svc.handle(text)], svc.parts

        return asyncio.run(run())


def _final(events):
    return [e for e in events if e["type"] == "final"][-1]


# ---------- is it several questions? ----------

@pytest.mark.parametrize("text, several", [
    ("מתי נוסד SCE, על ידי מי, מה לדעתך המחלקה המפורסמת ביותר, מה לומדים במדעי המחשב", True),
    ("מה שעות הפתיחה ומה הטלפון", True),
    ("איך נרשמים ומה צריך להביא?", True),
    ("מה שעות הספרייה? כמה עולה מעונות?", True),
    ("What are the library hours and what is the phone number?", True),
    ("how long is the program and is there a dorm?", True),
    # one question, even with several details or question words
    ("מתי ואיפה נרשמים", False),
    ("מתי ואיפה נרשמים?", False),
    ("מה שעות הפתיחה והכתובת של הספרייה", False),
    ("When and where do I register?", False),
    ("how long is the program?", False),
    ("כמה ספרים אפשר להשאיל עד שבועיים", False),
    ("מה ההבדל בין מדעי המחשב להנדסת תוכנה?", False),
    ("שלום, מה שעות הפתיחה?", False),
    ("תודה רבה", False),
])
def test_what_looks_like_several_questions(text, several):
    assert (separate_questions(text) >= 2) == several, (text, separate_questions(text))


def test_the_evaluation_set_agrees_with_the_check():
    """Every message of the multi-question evaluation set is seen the way the set expects."""
    path = Path(__file__).resolve().parent.parent / "evaluation" / "testset.multi.demo.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) >= 10 and any(r["expected_parts"] == 0 for r in rows)
    for r in rows:
        assert (separate_questions(r["question"]) >= 2) == (r["expected_parts"] >= 2), r["question"]


# ---------- reading the AI's reply ----------

def test_part_lines_become_parts():
    out = "INTENT: site\nQUESTION: x\nPART: מתי נוסד SCE?\nPART: מי ייסד את SCE?\n**PART:** מה לומדים במדעי המחשב?"
    u = understand.parse(out, "מתי נוסד SCE, על ידי מי, ומה לומדים במדעי המחשב?")
    assert u.parts == ["מתי נוסד SCE?", "מי ייסד את SCE?", "מה לומדים במדעי המחשב?"]


def test_a_single_question_is_never_split_even_if_the_model_splits_it():
    out = "INTENT: site\nQUESTION: מתי ואיפה נרשמים?\nPART: מתי נרשמים?\nPART: איפה נרשמים?"
    assert understand.parse(out, "מתי ואיפה נרשמים?").parts == []
    # the model wrote one PART for a message with two questions: the message's own pieces are used
    assert understand.parse("INTENT: site\nQUESTION: x\nPART: מה שעות הפתיחה?",
                            "מה שעות הפתיחה ומה הטלפון").parts == ["מה שעות הפתיחה", "מה הטלפון"]


def test_at_most_four_parts():
    out = "INTENT: site\n" + "".join(f"PART: שאלה מספר {i}?\n" for i in range(7))
    assert len(understand.parse(out, "מה השעות, מה הטלפון, מה הכתובת, מה המחיר, מה התנאים, מה המועד").parts) == understand.MAX_PARTS


# ---------- the answer ----------

def test_every_part_gets_its_own_passages_in_one_answer(site, ingested):
    llm = SplittingLLM(["מה שעות הפתיחה של הספרייה?", "כמה עולה שכר הלימוד?", "מה מחיר החדר במעונות?"])
    events, parts = _ask(site, llm, "מה שעות הפתיחה של הספרייה, כמה עולה שכר הלימוד, ומה מחיר החדר במעונות?")
    final = _final(events)
    assert final["kind"] == "answer" and len(parts) == 3
    assert llm.calls == ["understand", "answer"]  # no AI call more than a plain question
    req = llm.requests[0]
    assert req.parts == parts and req.style == "multi"
    urls = {p.url.split("#")[0] for p in req.passages}
    for page in (LIBRARY, TUITION, DORMS):
        assert any(u.endswith(page) for u in urls), (page, urls)  # every question has its passages


def test_a_part_the_site_does_not_answer_is_named(site, ingested):
    llm = SplittingLLM(["מה שעות הפתיחה של הספרייה?", "איזה צבע השטיח בלובי של הבניין הישן?"])
    events, parts = _ask(site, llm, "מה שעות הפתיחה של הספרייה, ואיזה צבע השטיח בלובי של הבניין הישן?")
    assert _final(events)["kind"] == "answer" and len(parts) == 2
    req = llm.requests[0]
    assert req.unanswered == [2]
    _, msgs = build_messages(req)
    assert "2. איזה צבע השטיח בלובי של הבניין הישן? - no passage was found for this one" in msgs[-1]["content"]


def test_a_plain_question_is_unchanged(site, ingested):
    """No PART lines: the same path as before (one search, no "multi" style)."""
    llm = SplittingLLM([])
    events, parts = _ask(site, llm, "מה שעות הפתיחה של הספרייה?")
    assert parts == [] and llm.calls == ["understand", "answer"]
    assert llm.requests[0].parts == [] and llm.requests[0].style != "multi"


def test_when_no_part_is_on_the_site_it_is_handled_as_one_question(site, ingested):
    llm = SplittingLLM(["מי זכה במונדיאל 1986?", "מה הבירה של אוסטרליה?"], intent="other")
    events, parts = _ask(site, llm, "מי זכה במונדיאל 1986, ומה הבירה של אוסטרליה?")
    assert parts == [] and "answer" not in llm.calls
    assert _final(events)["kind"] in ("smalltalk", "abstain", "clarify")


def test_the_prompt_lists_the_questions_and_the_rules():
    req = GenerationRequest(question="q", language="he", site_name="מכללה",
                            passages=[Passage(1, "t", "https://x/a", "טקסט")],
                            parts=["מה א?", "מה לדעתך הכי טוב?"], unanswered=[2], style="multi")
    system, msgs = build_messages(req)
    text = msgs[-1]["content"]
    assert "This message asks 2 separate questions:\n1. מה א?\n2. מה לדעתך הכי טוב? - no passage" in text
    assert "your opinion" in text and f"Do not reply with {NO_ANSWER}" in text
    assert "one \"- \" bullet per question" in system



# ---------- when the model finds fewer questions than the message has ----------

@pytest.mark.parametrize("text, pieces", [
    ("מה שעות הפתיחה של הספרייה, כמה עולה שכר הלימוד, ומה מחיר החדר במעונות?",
     ["מה שעות הפתיחה של הספרייה", "כמה עולה שכר הלימוד", "מה מחיר החדר במעונות?"]),
    ("מה דמי הרישום, באיזה בניין נמצאת הספרייה, ואפשר לשלם את שכר הלימוד בתשלומים?",
     ["מה דמי הרישום", "באיזה בניין נמצאת הספרייה", "אפשר לשלם את שכר הלימוד בתשלומים?"]),
    ("כמה זמן נמשך התואר במדעי המחשב? עד מתי מגישים בקשה למעונות?",
     ["כמה זמן נמשך התואר במדעי המחשב?", "עד מתי מגישים בקשה למעונות?"]),
    ("מתי נוסד SCE, על ידי מי, מה לדעתך המחלקה המפורסמת ביותר, מה לומדים במדעי המחשב",
     ["מתי נוסד SCE, על ידי מי", "מה לדעתך המחלקה המפורסמת ביותר", "מה לומדים במדעי המחשב"]),
    ("What are the library opening hours, and how much is the registration fee?",
     ["What are the library opening hours", "how much is the registration fee?"]),
    # one question stays whole
    ("מתי ואיפה נרשמים?", ["מתי ואיפה נרשמים?"]),
    ("כמה ספרים אפשר להשאיל ולכמה זמן?", ["כמה ספרים אפשר להשאיל ולכמה זמן?"]),
    ("מה שעות הפתיחה, הכתובת והטלפון של הספרייה", ["מה שעות הפתיחה, הכתובת והטלפון של הספרייה"]),
])
def test_the_message_is_cut_into_its_own_questions(text, pieces):
    assert understand.split_questions(text) == pieces


def test_fewer_parts_from_the_model_fall_back_to_the_message_pieces():
    text = "מה שעות הפתיחה של הספרייה, כמה עולה שכר הלימוד, ומה מחיר החדר במעונות?"
    two = "INTENT: site\nQUESTION: x\nPART: מה שעות הפתיחה של הספרייה?\nPART: כמה עולה שכר הלימוד?"
    assert len(understand.parse(two, text).parts) == 3  # the third is not swallowed
    none = "INTENT: site\nQUESTION: x"
    assert len(understand.parse(none, text).parts) == 3
    three = two + "\nPART: מה מחיר החדר במעונות של המכללה?"
    assert understand.parse(three, text).parts[-1] == "מה מחיר החדר במעונות של המכללה?"  # the model's wording kept


def test_without_the_ai_several_questions_are_still_answered_one_by_one(site, ingested):
    """The understanding step failed or is off: the message's own pieces are searched one by one."""
    from app.llm.providers import get_llm

    llm = get_llm()
    assert llm.name.startswith("offline")
    events, parts = _ask(site, llm, "מה שעות הפתיחה של הספרייה, כמה עולה שכר הלימוד, ומה מחיר החדר במעונות?")
    assert len(parts) == 3 and _final(events)["kind"] == "answer"


# ---------- each part searched in the website's words ----------

def test_a_part_carries_its_own_search_phrase():
    out = ("INTENT: site\nQUESTION: x\nSEARCH: היסטוריה של המכללה\n"
           "PART: מתי נוסדה המכללה? | שנת הייסוד\nPART: מי ייסד אותה? | מייסדי המכללה\n"
           "PART: מי מנהל את מחלקת מדעי המחשב? | ראש המחלקה למדעי המחשב")
    u = understand.parse(out, "מתי נוסדה המכללה וגם על ידי מי וגם מי מנהל את מחלקת מדעי המחשב")
    assert u.parts == ["מתי נוסדה המכללה?", "מי ייסד אותה?", "מי מנהל את מחלקת מדעי המחשב?"]
    assert u.part_searches == ["שנת הייסוד", "מייסדי המכללה", "ראש המחלקה למדעי המחשב"]
    # a PART without a phrase (a small model may leave it out): searched with the question alone
    u = understand.parse("INTENT: site\nPART: מה שעות הספרייה?\nPART: כמה עולה שכר הלימוד? | שכר לימוד",
                         "מה שעות הספרייה וכמה עולה שכר הלימוד?")
    assert u.part_searches == ["", "שכר לימוד"]


class PhrasingLLM(SplittingLLM):
    """Splits like a model that also writes a search phrase in the website's words after each part."""

    def __init__(self, parts, phrases, searches=()):
        super().__init__(parts)
        self.phrases, self.searches = phrases, list(searches)

    async def complete(self, system, user):
        self.calls.append("understand")
        q = user.split("New message:")[-1].strip()
        return (f"INTENT: site\nQUESTION: {q}\n" + "".join(f"SEARCH: {s}\n" for s in self.searches) +
                "".join(f"PART: {p} | {s}\n" for p, s in zip(self.parts, self.phrases)))


@pytest.fixture
def searched(monkeypatch):
    """What each search of a message was asked with: (wordings, the question it was judged against)."""
    from app.retrieval.retriever import Retriever

    seen, original = [], Retriever.search

    def spy(self, site_id, queries, k=None, **kw):
        seen.append((list(queries) if not isinstance(queries, str) else [queries], kw.get("judge_query", "")))
        return original(self, site_id, queries, k, **kw)

    monkeypatch.setattr(Retriever, "search", spy)
    return seen


def test_a_differently_worded_part_is_searched_in_the_sites_words(site, ingested, searched):
    """Seen on SCE: "who MANAGES the computer science department" was not found in a split message, although the
    site says "the HEAD of the department" and a plain question found it: the part was searched in its own words
    only. Now its search phrase in the website's words is searched as well, and the page is found."""
    llm = PhrasingLLM(["מה שעות הפתיחה של הספרייה?", "מי מנהל את מחלקת מדעי המחשב?"],
                      ["שעות פתיחה ספרייה", "ראש המחלקה למדעי המחשב"], searches=["שעות הספרייה"])
    events, parts = _ask(site, llm, "מה שעות הפתיחה של הספרייה ומי מנהל את מחלקת מדעי המחשב?")
    assert len(parts) == 2 and _final(events)["kind"] == "answer"
    asked = dict((judge, queries) for queries, judge in searched if judge in parts)
    assert asked["מי מנהל את מחלקת מדעי המחשב?"][:2] == ["מי מנהל את מחלקת מדעי המחשב?", "ראש המחלקה למדעי המחשב"]
    req = llm.requests[0]
    assert req.unanswered == []
    assert any("ראש המחלקה למדעי המחשב" in p.text for p in req.passages)


def test_the_messages_general_phrases_are_added_only_with_a_re_ranker(site, ingested, searched, monkeypatch):
    """With a re-ranker every candidate is judged against its own part, so the message's general phrases only add
    candidates. Without one, they could make a part look answered by another part's page: left out."""
    from app.retrieval import retriever as r

    llm = PhrasingLLM(["מה שעות הפתיחה של הספרייה?", "כמה עולה שכר הלימוד?"], ["שעות ספרייה", "שכר לימוד"],
                      searches=["מעונות הסטודנטים"])
    _ask(site, llm, "מה שעות הפתיחה של הספרייה וכמה עולה שכר הלימוד?")
    assert all("מעונות הסטודנטים" not in queries for queries, judge in searched if judge.startswith(("מה", "כמה")))

    class Judge:  # a re-ranker that likes every passage
        def scores(self, query, results):
            return [0.9 for _ in results]

    monkeypatch.setattr(r, "get_reranker", lambda: Judge())
    searched.clear()
    _ask(site, PhrasingLLM(llm.parts, llm.phrases, searches=["מעונות הסטודנטים"]),
         "מה שעות הפתיחה של הספרייה וכמה עולה שכר הלימוד?")
    per_part = [queries for queries, judge in searched if judge in llm.parts]
    assert per_part and all("מעונות הסטודנטים" in q for q in per_part)


def test_a_small_word_with_and_stays_with_its_question_word():
    assert understand.split_questions("כמה עולה שכר הלימוד, ועם מי מדברים כדי לקבל ייעוץ?") == \
        ["כמה עולה שכר הלימוד", "עם מי מדברים כדי לקבל ייעוץ?"]



# ---------- the model gives up on the whole message ----------

class GivingUpLLM(SplittingLLM):
    """Like a small model: answers "not found" for everything when one of the questions is not on the site."""

    def __init__(self, parts, again="- **8:00 עד 20:00** [1]"):
        super().__init__(parts)
        self.again = again

    async def stream(self, req):
        self.calls.append("answer")
        self.requests.append(req)
        yield NO_ANSWER if req.unanswered or not self.again else self.again


def test_when_the_model_gives_up_the_found_questions_are_answered(site, ingested):
    llm = GivingUpLLM(["מה שעות הפתיחה של הספרייה?", "איזה צבע השטיח בלובי של הבניין הישן?"])
    events, parts = _ask(site, llm, "מה שעות הפתיחה של הספרייה, ואיזה צבע השטיח בלובי של הבניין הישן?")
    final = _final(events)
    assert final["kind"] == "answer", final
    assert llm.calls == ["understand", "answer", "answer"]  # asked once more, only then
    again = llm.requests[1]
    assert again.parts == [] and again.question == "מה שעות הפתיחה של הספרייה?" and again.unanswered == []
    assert "8:00" in final["text"]
    assert "- **איזה צבע השטיח בלובי של הבניין הישן?** לא מצאתי על זה מידע באתר." in final["text"]  # written here


def test_if_it_gives_up_again_the_message_is_not_answered(site, ingested):
    llm = GivingUpLLM(["מה שעות הפתיחה של הספרייה?", "איזה צבע השטיח בלובי של הבניין הישן?"], again="")
    events, _ = _ask(site, llm, "מה שעות הפתיחה של הספרייה, ואיזה צבע השטיח בלובי של הבניין הישן?")
    assert _final(events)["kind"] in ("abstain", "clarify")
