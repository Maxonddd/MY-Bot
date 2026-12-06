"""Stage 2: facts in an answer (numbers, times, dates, phones, emails) must be in the passages; wording
may differ. An answer with an invented hour is not given; the true lines of a longer answer are kept."""
import asyncio

from app.chat.guardrails import drop_unsupported_fact_lines, facts, unsupported_facts
from app.chat.service import ChatService
from app.db.session import get_session
from app.llm.prompts import GenerationRequest
from tests.test_new_features import client  # noqa: F401

CTX = ("הספרייה פתוחה בימים א'-ה' 8:00-17:00. טלפון: 08-6461234. מייל: info@demo.ac.il. "
       "במכללה לומדים כ-11,500 סטודנטים. המכללה נוסדה ב-1993.")


def test_facts_must_be_in_the_passages():
    assert unsupported_facts("הספרייה פתוחה עד 18:00 [1]", CTX) == ["18:00"]
    assert unsupported_facts("פתוחה מ-08:00 עד 17:00", CTX) == []  # 08:00 = 8:00
    assert unsupported_facts("התקשרו ל-086461234 או info@demo.ac.il", CTX) == []
    assert unsupported_facts("לומדים 11500 סטודנטים", CTX) == []  # 11,500 = 11500
    assert unsupported_facts("לומדים 12,000 סטודנטים", CTX) == ["12,000"]
    assert unsupported_facts("טלפון 08-6469999", CTX) == ["08-6469999"]
    assert unsupported_facts("כתבו ל-office@demo.ac.il", CTX) == ["office@demo.ac.il"]
    assert unsupported_facts("1. הרשמה\n2. תשלום", CTX) == []  # list numbers are not facts
    assert unsupported_facts("יש 2 אפשרויות", CTX) == []  # one digit: counting, not a fact
    assert unsupported_facts("מה קורה ב-2027?", CTX, question="מה קורה ב-2027?") == []  # the visitor's own number


def test_lines_with_invented_facts_are_dropped():
    answer = "**שעות:**\nהספרייה פתוחה 8:00-17:00 [1]\nבשישי פתוח עד 13:00 [1]\nאפשר להתקשר ל-08-6461234 [1]"
    kept = drop_unsupported_fact_lines(answer, CTX)
    assert "13:00" not in kept and "8:00-17:00" in kept and "08-6461234" in kept
    assert drop_unsupported_fact_lines("פתוח עד 21:00 [1]", CTX) is None


class LLM:
    name = "fake"

    def __init__(self, answer):
        self.answer = answer

    async def complete(self, system, user):
        return "site"

    async def stream(self, req: GenerationRequest):
        yield self.answer


def _final(site, llm, q):
    with get_session() as s:
        svc = ChatService(s, site, llm=llm)

        async def run():
            return [e async for e in svc.handle(q)]

        return [e for e in asyncio.run(run()) if e["type"] == "final"][-1]


def test_invented_hour_is_never_shown(site, ingested):
    final = _final(site, LLM("הספרייה פתוחה עד 23:45 בלילה [1]"), "מה שעות הפתיחה של הספרייה?")
    assert "23:45" not in final["text"] and final["kind"] != "answer"


def test_true_answer_in_other_words_is_kept(site, ingested):
    from app.retrieval.retriever import Retriever

    with get_session() as s:
        top = Retriever(s).retrieve(site.id, "מה שעות הפתיחה של הספרייה?")[0].chunk.text
    hours = [v for k, v in facts(top).items() if k.startswith("t")]
    assert hours, top
    final = _final(site, LLM(f"הספרייה פתוחה לקהל החל מ-{hours[0]} [1]"), "מה שעות הפתיחה של הספרייה?")
    assert final["kind"] == "answer" and hours[0] in final["text"]




def test_old_repeats_do_not_lock_the_chat(site, ingested):
    """After a person was offered, the repeat count starts again: a later new question gets an answer."""
    from app.db.models import Conversation, Message

    with get_session() as s:
        conv = Conversation(site_id=site.id, language="he")
        s.add(conv)
        s.flush()
        for i, (role, kind, rep) in enumerate([("user", None, False), ("user", None, True), ("user", None, True),
                                               ("assistant", "handoff", False), ("user", None, False)]):
            s.add(Message(conversation_id=conv.id, role=role, text=f"m{i}", kind=kind, is_repeat=rep))
        s.flush()
        s.refresh(conv)
        assert ChatService._repeats_since_handoff(conv) == 0
        s.rollback()


def _hit(text):
    """A search result whose passage holds `text`."""
    return type("R", (), {"chunk": type("C", (), {"text": text, "id": "c1"})()})()


def test_suggestions_skip_what_the_answer_covered(site, ingested):
    from app.db.models import Conversation

    with get_session() as s:
        svc = ChatService(s, site)
        conv = Conversation(site_id=site.id, language="he")
        s.add(conv)
        s.flush()
        svc._offer_results = lambda offer: [_hit("שירותים שהמכללה מציעה: ספרייה. הרשמה ללימודים נפתחת באפריל.")]
        svc._site_names = lambda: "מכללת הדגמה"
        svc._page_text = lambda pid: "שירותים שהמכללה מציעה: ספרייה, מעונות, ייעוץ. שעות הספרייה. הרשמה ללימודים."

        url = "https://x.test/a"
        svc._offer_candidates = lambda topic, urls: [  # the AI questions closest to the subject
            {"q": "איזה שירותים המכללה מציעה?", "page_id": "p1", "url": url, "rel": 0.9},
            {"q": "מתי נפתחת ההרשמה ללימודים?", "page_id": "p2", "url": url, "rel": 0.8}]
        out = svc.related_questions("מה זה המכללה", [url], conv,
                                    answer="המכללה מציעה שירותים רבים: ספרייה, מעונות וייעוץ [1]", titles=["אודות"])
        assert "איזה שירותים המכללה מציעה?" not in out
        assert "מתי נפתחת ההרשמה ללימודים?" in out  # a new topic is still offered


def test_suggestions_are_about_the_same_subject(site, ingested):
    """Mey Yavne: after "מה הטלפון" the offers were a thank-you letter and a tender of 04.2026."""
    from app.db.models import Conversation

    with get_session() as s:
        svc = ChatService(s, site)
        conv = Conversation(site_id=site.id, language="he")
        s.add(conv)
        s.flush()
        svc._offer_results = lambda offer: [_hit("שעות קבלת הקהל: א-ה 8:00-13:00. מכרז 04.2026 לאספקת מערכת.")]
        svc._page_text = lambda pid: "שעות קבלת קהל, מוקד תקלות, מכרז 04.2026 לאספקת מערכת, מכתב תודה מאפרת דרעי"
        svc.embedder = type("E", (), {"name": "real-model"})()  # closeness decides (not the tests' word hashes)
        svc._offer_candidates = lambda topic, urls: [
            {"q": "מה שעות קבלת הקהל?", "page_id": "p1", "url": "u1", "rel": 0.8},
            {"q": "מהו תאריך הסגירה למכרז 04.2026 לאספקת מערכת?", "page_id": "p2", "url": "u2", "rel": 0.7},
            {"q": "לאיזה סניף יש מכתב תודה מאפרת דרעי?", "page_id": "p3", "url": "u3", "rel": 0.2}]
        out = svc.related_questions("מה הטלפון", ["https://x.test/#profile-contact"], conv)
        assert out == ["מה שעות קבלת הקהל?"]
        s.rollback()


def test_clicking_an_offered_question_answers_it_and_is_not_a_repeat(site, ingested):
    """Offered questions are stored with their page; a click is answered from that page, never counted as a
    repeat and never sent to the frustration hand-over."""
    import json as _json

    from app.db.models import Chunk, Message, Page
    from app.knowledge import enrich
    from app.knowledge.embeddings import get_embedder
    from app.knowledge.index import index_cache

    class QuestionsLLM:  # AI questions from each page's own title, like the learning step writes them
        name = "fake"

        def __init__(self, title):
            self.title = title

        async def complete(self, system, user):
            return _json.dumps({"summary": "s", "questions": [f"מה זה {self.title}?"]}, ensure_ascii=False)

    with get_session() as s:
        for p in s.query(Page).filter(Page.site_id == site.id, Page.content_type == "html"):
            asyncio.run(enrich.enrich_page(s, p, QuestionsLLM(p.title or "העמוד"), get_embedder()))
        s.commit()
    index_cache.invalidate(site.id)

    with get_session() as s:
        svc = ChatService(s, site)

        async def ask(q, cid=None):
            return [e async for e in svc.handle(q, conversation_id=cid)]

        found = None
        for q in ["מה שעות הפתיחה של הספרייה?", "איך נרשמים ללימודים?", "איפה נמצאים המעונות?", "מה מחיר שכר הלימוד?"]:
            ev = asyncio.run(ask(q))
            final = [e for e in ev if e["type"] == "final"][-1]
            if final.get("related"):
                found = (next(e["conversation_id"] for e in ev if e["type"] == "meta"), final)
                break
        assert found, "no answer came with offered questions"
        cid, final = found
        m = s.get(Message, final["message_id"])
        assert m.offered and all(o.get("page_id") for o in m.offered)
        for q in final["related"]:  # click every offer, one after the other
            ev = asyncio.run(ask(q, cid))
            last = [e for e in ev if e["type"] in ("final", "message")][-1]
            assert last["kind"] == "answer", (q, last)
        users = s.query(Message).filter(Message.conversation_id == cid, Message.role == "user").all()
        assert not any(u.is_repeat for u in users)
        s.query(Chunk).filter(Chunk.origin == "ai").delete()
        s.commit()
    index_cache.invalidate(site.id)




def test_learning_waits_for_visitors_and_scans(monkeypatch):
    from app import activity

    monkeypatch.setattr(activity, "POLL", 0.01)
    monkeypatch.setattr(activity, "QUIET_AFTER_CHAT", 0.05)
    st = {}

    async def run():
        with activity.chat_turn():
            waiter = asyncio.create_task(activity.wait_for_turn(st))
            await asyncio.sleep(0.05)
            assert not waiter.done() and st.get("waiting") == "chat"  # a visitor is being answered
        await asyncio.wait_for(waiter, 2)  # goes on a moment after the answer
        assert "waiting" not in st

    asyncio.run(run())


def test_combined_citations_are_not_numbers():
    from app.chat.guardrails import cited_numbers, remove_invalid_citations, strip_citations

    a = "פתוח 8:00-17:00 [1,2]. שירותים [1, 3, 4] וגם [2-3] [9]"
    assert remove_invalid_citations(a, 4).strip() == "פתוח 8:00-17:00 [1][2]. שירותים [1][3][4] וגם [2][3]"
    assert cited_numbers(a) == [1, 2, 3, 4, 9]
    assert unsupported_facts(a, "פתוח 8:00-17:00") == []
    assert strip_citations("יש 11,500 עובדים [1,2]") == "יש 11,500 עובדים"
    assert unsupported_facts("יש 11,500 עובדים", CTX.replace("11,500", "11,400")) == ["11,500"]  # real numbers still checked


def test_bold_year_is_not_a_star_number_and_ranges_count():
    ctx = "ציר זמן: 1983-2003 הקמת החברה. 2003–2015 התרחבות. מוקד טלפוני *2700."
    assert unsupported_facts("מילגם נוסדה ב-**1983** [1]", ctx) == []  # was ['*1983']
    assert unsupported_facts("נוסדה ב-*1983*", ctx) == []
    assert unsupported_facts("בשנים **2003–2015**", ctx) == []
    assert unsupported_facts("התקשרו ל-*2700", ctx) == []
    assert unsupported_facts("נוסדה ב-**1984**", ctx) == ["1984"]  # a wrong year is still caught


def test_no_empty_answer_bubble():
    from app.chat.guardrails import visible_answer

    assert visible_answer("**מקורות:**\n[1] אודות") == ""
    assert visible_answer("[1][2]") == ""
    assert visible_answer("") == ""
    assert visible_answer("מילגם נוסדה ב-1983 [1]\n\nמקורות:\n- אודות") == "מילגם נוסדה ב-1983 [1]"


def test_empty_answer_becomes_not_found(site, ingested):
    final = _final(site, LLM("**1777**\n\nמקורות: [1]"), "מתי נוסדה המכללה?")
    assert final["kind"] != "answer" and final["text"].strip() and not final["sources"]


def test_learning_reply_with_hebrew_abbreviations():
    from app.knowledge.enrich import parse, parse_contexts

    assert parse('SUMMARY: הנהלת החברה\nQ: מי המנכ"ל?\nQ: מה עושה חברת בע"מ?')[1] == ['מי המנכ"ל?', 'מה עושה חברת בע"מ?']
    assert parse('{"summary": "x", "questions": ["מי המנכ"ל של החברה?"]}')[1] == ["מי המנכ״ל של החברה?"]
    assert parse_contexts('[1] הקטע על המנכ"ל של החברה\n[2] רשימת השירותים של החברה', "")[2].startswith("רשימת")


def test_ollama_gets_num_ctx_with_every_request(monkeypatch):
    import json as _json

    import httpx

    from app.llm import providers

    seen = []

    def handler(request):
        seen.append((request.url.path, _json.loads(request.content)))
        if _json.loads(request.content).get("stream"):
            body = "\n".join(_json.dumps({"message": {"content": c}, "done": False}) for c in ["של", "ום"]) + \
                "\n" + _json.dumps({"done": True})
            return httpx.Response(200, text=body)
        return httpx.Response(200, json={"message": {"content": "תשובה"}})

    real = httpx.AsyncClient
    monkeypatch.setattr(providers.httpx, "AsyncClient",
                        lambda *a, **k: real(transport=httpx.MockTransport(handler), **{x: y for x, y in k.items() if x != "transport"}))
    p = providers.OpenAIProvider(model="chatbot-he", base_url="http://localhost:11434/v1", api_key="ollama")

    async def run():
        out = await p.complete("sys", "user")
        streamed = "".join([t async for t in p.stream(GenerationRequest(question="מה?", language="he", site_name="x", passages=[]))])
        return out, streamed

    out, streamed = asyncio.run(run())
    assert out == "תשובה" and streamed == "שלום"
    assert all(path == "/api/chat" and body["options"]["num_ctx"] == 8192 for path, body in seen)


def test_card_keeps_founding_year_in_other_words():
    """The site says "1983-2003: מילגם החלה את דרכה"; the card says "נוסדה ב-1983". The year is checked exactly,
    the wording by meaning (here: a fake meaning check), so the founding year is not dropped any more."""
    from app.knowledge.profile import verify

    source = "אודות מילגם\n1983-2003 יסודות של מקצועיות ושקט תפעולי. מילגם החלה את דרכה בשנת 1983 כחברה קטנה."
    card = {"history": "מילגם נוסדה בשנת 1983.", "what_we_do": "", "name": "מילגם"}
    assert verify(card, source, meaning_ok=lambda t: True)["history"] == "מילגם נוסדה בשנת 1983."
    assert verify({**card, "history": "מילגם נוסדה בשנת 1984."}, source, meaning_ok=lambda t: True)["history"] == ""


def test_learning_again_never_loses_a_confirmed_part(client):
    from app.db.models import Page
    from app.knowledge import profile
    from app.knowledge.embeddings import get_embedder
    from app.knowledge.index import index_cache
    from app.sites.registry import get_registry

    site = get_registry().get("demo-college")

    class First:
        name = "fake"

        async def complete(self, system, user):
            import re as _re
            phone = _re.search(r"0\d-?\d{7}", user)
            return ('{"name": "", "what_we_do": "", "services": [], "address": "", "phones": ["%s"], "emails": [], '
                    '"hours": "", "history": ""}' % (phone.group(0) if phone else ""))

    class Second(First):
        async def complete(self, system, user):
            return '{"name": "", "what_we_do": "", "services": [], "address": "", "phones": [], "emails": [], "hours": "", "history": ""}'

    with get_session() as s:
        first = asyncio.run(profile.build(s, site, First(), get_embedder()))
        had = {r["key"] for r in profile.list_profile(s, site.id)}
        if "contact" in had:
            asyncio.run(profile.build(s, site, Second(), get_embedder()))
            assert "contact" in {r["key"] for r in profile.list_profile(s, site.id)}  # kept: still on the site
        for p in s.query(Page).filter(Page.url.like("%#profile-%")).all():
            s.delete(p)
        s.commit()
    index_cache.invalidate(site.id)
    assert first["ok"]




def test_relative_sitemap_address():
    import httpx

    from app.ingestion.crawler import Crawler
    from app.sites.registry import get_registry

    site = get_registry().get("demo-college").model_copy(deep=True)
    site.base_url = "https://example.test/"
    asked = []

    def handler(request):
        asked.append(str(request.url))
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, text='<urlset><url><loc>/a</loc></url></urlset>')
        return httpx.Response(404)

    cr = Crawler(site, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    found = asyncio.run(cr._read_sitemaps(cr.client if hasattr(cr, "client") else httpx.AsyncClient(
        transport=httpx.MockTransport(handler)), ["/sitemap.xml", "mailto:x", ""]))
    assert found == ["https://example.test/a"] and "https://example.test/sitemap.xml" in asked


def test_a_complete_question_is_never_answered_with_i_did_not_understand():
    from app.chat.service import is_full_question

    assert is_full_question("מתי מכללת הדגמה נוסדה?")
    assert is_full_question("אפשר להביא כלב למשרדים שלכם")  # a question word, no question mark
    assert not is_full_question("מכללת הדגמה")  # loose words: asking back is right
    assert not is_full_question("חדווה")


def test_summary_of_a_list_is_not_thrown_away(site, ingested):
    from app.retrieval.retriever import Retriever

    with get_session() as s:
        top = Retriever(s).retrieve(site.id, "מה שעות הפתיחה של הספרייה?")[0].chunk.text
    hour = [v for k, v in facts(top).items() if k.startswith("t")][0]
    # one sentence in the site's words with the fact, two in other words: lexical support 1/3
    answer = f"הספרייה פתוחה מ-{hour} [1]. בנוסף יש מרחב נעים ושקט למבקרים. כדאי להגיע מוקדם בבוקר."
    final = _final(site, LLM(answer), "מה שעות הפתיחה של הספרייה?")
    assert final["kind"] == "answer" and hour in final["text"]






def test_added_brackets_and_remarks(site, ingested):
    from app.nlp.intents import by_pattern

    assert by_pattern("אבל הרגע ידעת את זה") == "you_knew"
    assert by_pattern("קודם ענית על זה") == "you_knew"
    assert by_pattern("מתי נוסדה המכללה?") is None
    final = _final(site, LLM("x"), "אבל הרגע ידעת את זה")
    assert final["kind"] == "tool" and "מצטער" in final["text"]


def test_no_questions_about_the_page_itself():
    from app.knowledge.enrich import about_the_page, parse

    reply = "SUMMARY: x\nQ: האם יש תפריט ניווט באתר?\nQ: מהו נושא המאמר על פנגו?\nQ: מתי נפתחת ההרשמה?"
    assert parse(reply)[1] == ["מתי נפתחת ההרשמה?"]
    assert not about_the_page("איך מגיעים למשרדי החברה?")







def test_numbers_written_in_other_words_are_not_called_invented():
    """Mey Yavne: the site says "כ-35 אלף צרכנים", the answer said "35,000": the fact check turned a right
    answer into "not found" (on a question the bot itself had offered)."""
    from app.chat.guardrails import unsupported_facts

    site = "מעניק שירותי מים לכ-35 אלף צרכנים בעיר יבנה ולכ-23 אלף צרכנים בגן יבנה"
    assert unsupported_facts("כ-35,000 צרכנים ביבנה וכ-23,000 בגן יבנה [1]", site) == []
    assert unsupported_facts("כ-58,000 צרכנים", site) == ["58,000"]  # a sum the site never wrote
