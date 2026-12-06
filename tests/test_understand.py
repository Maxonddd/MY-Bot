"""The understanding step decides what a message needs (site, general, other, person, chat)."""
import asyncio

from app.chat import understand
from app.chat.service import ChatService
from app.db.session import get_session
from app.llm.prompts import GenerationRequest


class SortingLLM:
    """Sorts like a real model would, and answers general questions."""
    name = "fake"

    def __init__(self, kind, general="תואר ראשון הוא התואר האקדמי הראשון, ובדרך כלל לומדים אותו כמה שנים. "
                                     "על התוכניות שלנו אפשר לשאול אותי כאן."):
        self.kind, self.general, self.calls = kind, general, []

    async def complete(self, system, user):
        if "INTENT:" in system:
            self.calls.append("understand")
            q = user.split("New message:")[-1].strip()
            return f"INTENT: {self.kind}\nQUESTION: {q}"
        if "general question" in system:
            self.calls.append("general")
            return self.general
        self.calls.append("other")
        return "שלום! במה אפשר לעזור?"

    async def stream(self, req: GenerationRequest):
        yield "תשובה מהאתר [1]"


def _ask(site, llm, text):
    with get_session() as s:
        svc = ChatService(s, site, llm=llm)

        async def run():
            return [e async for e in svc.handle(text)]

        return asyncio.run(run())


def _final(events):
    return [e for e in events if e["type"] == "final"][-1]


def test_general_question_is_never_answered_from_the_models_own_knowledge(site, ingested):
    """Seen on Mey Yavne ("מה זה מילגם", re-ranker 0.017) and One Zero ("מה המשמעות של המילה יזלמה?", 0.001):
    the model answered from its own knowledge. A question the site does not answer gets "not found"."""
    llm = SortingLLM("general")
    ev = _final(_ask(site, llm, "מה המשמעות של המילה יזלמה?"))
    assert ev["kind"] in ("abstain", "clarify", "handoff") and llm.calls == ["understand"]


def test_asking_for_a_person_in_any_wording(site, ingested):
    llm = SortingLLM("person")
    events = _ask(site, llm, "אפשר שמישהו מהמשרד יסתכל על המקרה שלי?")
    assert any(e.get("type") in ("handoff_form", "handoff_choice") for e in events)


def test_understanding_reply_is_parsed():
    u = understand.parse("intent: General.\nQUESTION: מה זה תואר?", "x")
    assert u.ok and u.intent == "general" and u.question == "מה זה תואר?"
    assert understand.parse("INTENT: person", "x").intent == "person"
    assert not understand.parse("לא יודע", "x").ok  # unreadable: the message is searched as written
