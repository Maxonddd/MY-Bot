"""A conversation opened in English is answered in English, even when the site's passages are in Hebrew (seen in
the evaluation: "When and where do I register?" got a Hebrew answer)."""
import asyncio

from app.chat.service import ChatService
from app.db.session import get_session
from app.llm.prompts import GenerationRequest, Passage, build_messages
from app.nlp.text import detect_language

HEBREW = "סטודנטים בינלאומיים צריכים רמת עברית של B1 לפחות, כי הקורסים בשנה הראשונה נלמדים בעברית [1]."
ENGLISH = "International students need a Hebrew level of at least B1, since first-year courses are taught in Hebrew [1]."


class DriftingLLM:
    """Answers in Hebrew first (pulled by the passages); in English when asked again, unless stubborn."""
    name = "fake"

    def __init__(self, stubborn=False):
        self.stubborn, self.asked = stubborn, []

    async def complete(self, system, user):
        q = user.split("New message:")[-1].strip()
        return f"INTENT: site\nQUESTION: {q}"

    async def stream(self, req: GenerationRequest):
        self.asked.append(req.question)
        again = "(Answer only in English" in req.question
        yield ENGLISH if again and not self.stubborn else HEBREW


def _ask(site, llm, text):
    with get_session() as s:
        svc = ChatService(s, site, llm=llm)

        async def run():
            return [e async for e in svc.handle(text)]

        return [e for e in asyncio.run(run()) if e["type"] == "final"][-1]


def test_the_first_message_sets_the_language():
    assert detect_language("When and where do I register?", "he") == "en"
    assert detect_language("מתי נרשמים?", "en") == "he"


def test_an_english_question_gets_an_english_answer(site, ingested):
    llm = DriftingLLM()
    final = _ask(site, llm, "What Hebrew level do international students need?")
    assert final["kind"] == "answer" and final["text"].startswith("International students")
    assert len(llm.asked) == 2  # asked once more, in English


def test_if_asked_again_it_still_drifts_the_facts_are_kept(site, ingested):
    llm = DriftingLLM(stubborn=True)
    final = _ask(site, llm, "What Hebrew level do international students need?")
    assert final["kind"] == "answer" and "רמת עברית" in final["text"]  # better than no answer at all


def test_a_hebrew_question_is_not_asked_twice(site, ingested):
    llm = DriftingLLM()
    _ask(site, llm, "מתי נפתחת ההרשמה לסמסטר א'?")
    assert len(llm.asked) == 1


def test_the_prompt_reminds_the_model_of_the_language():
    req = GenerationRequest(question="When do I register?", language="en", site_name="College",
                            passages=[Passage(1, "הרשמה", "https://x/a", "טקסט")])
    _, msgs = build_messages(req)
    assert "Answer in English, even when the passages are in Hebrew" in msgs[-1]["content"]
    he = GenerationRequest(question="מתי נרשמים?", language="he", site_name="מכללה", passages=[])
    assert "even when the passages" not in build_messages(he)[1][-1]["content"]
