"""How an answer reads: no empty "(מקור:)" left in the text (the sources are listed under the answer), and the
key facts in bold."""
import subprocess
from pathlib import Path

import pytest

from app.chat.guardrails import drop_source_labels, remove_invalid_citations, trim_bold
from app.llm.prompts import GenerationRequest, Passage, build_messages
from tests.test_multi_questions import SplittingLLM, _ask, _final

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("text, expected", [
    ("SCE החלה לפעול בשנת 1995 (מקור: [1]).", "SCE החלה לפעול בשנת 1995 [1]."),
    ("ראש המחלקה הוא פרופ' שלמה (מקורות: [1], [2]).", "ראש המחלקה הוא פרופ' שלמה [1][2]."),
    ("- נוסד ב-1995 (מקורות: [1][2])", "- נוסד ב-1995 [1][2]"),
    ("Founded in 1995 (Source: [1]).", "Founded in 1995 [1]."),
    ("Founded in 1995 (sources: [1, 2]).", "Founded in 1995 [1][2]."),
    ("שנה 1995 מקור: [2].", "שנה 1995 [2]."),
    ("טקסט (מקור:).", "טקסט."),
    ("טקסט (מקורות: ).", "טקסט."),
])
def test_the_models_source_label_goes_and_the_numbers_stay(text, expected):
    assert remove_invalid_citations(text, 2) == expected


def test_a_label_with_real_words_is_not_touched():
    assert drop_source_labels("לפי הנוהל (מקור: אתר המשרד).") == "לפי הנוהל (מקור: אתר המשרד)."
    assert drop_source_labels("המקור של המים הוא מעיין [1].") == "המקור של המים הוא מעיין [1]."


class LabellingLLM(SplittingLLM):
    async def stream(self, req):
        self.calls.append("answer")
        self.requests.append(req)
        yield "הספרייה פתוחה **8:00 עד 20:00** (מקור: [1]).\n- שכר הלימוד **10,900 ש\"ח** (מקורות: [2])."


def test_the_answer_the_visitor_gets_has_no_label(site, ingested):
    events, _ = _ask(site, LabellingLLM(), "מה שעות הספרייה?")
    final = _final(events)
    assert final["kind"] == "answer", final
    assert "מקור" not in final["text"] and "**8:00 עד 20:00**" in final["text"]


def _widget_format(text: str) -> str:
    script = (
        "const fs=require('fs');const src=fs.readFileSync(process.argv[1],'utf8');"
        "const a=src.indexOf('  function esc(s)'), b=src.indexOf('  // ---------- styles');"
        "eval(src.slice(a,b).replace(/function format\\(text\\)/,'format=function(text)')"
        ".replace(/function ltrRuns/,'ltrRuns=function'));"
        "process.stdout.write(format(process.argv[2]));")
    return subprocess.run(["node", "-e", script, str(ROOT / "widget" / "chat-widget.js"), text],
                          capture_output=True, text=True, check=True).stdout


def test_the_widget_hides_an_empty_label_left_in_an_old_answer():
    html = _widget_format("SCE החלה לפעול בשנת **1995** (מקור:).\n- הראש הוא פרופ' שלמה (מקורות: [1], [2]).")
    assert "מקור" not in html and "()" not in html
    assert "<b>1995</b>." in html and "שלמה.</li>" in html


def test_the_admin_hides_it_too():
    html = (ROOT / "admin" / "index.html").read_text(encoding="utf-8")
    assert "function noCites" in html and "\\u05DE\\u05E7\\u05D5\\u05E8" in html


@pytest.mark.parametrize("style", ["", "multi", "fact", "overview"])
def test_the_prompt_asks_for_bare_numbers_and_bold_key_facts(style):
    req = GenerationRequest(question="מתי נוסד?", language="he", site_name="SCE", style=style,
                            passages=[Passage(1, "t", "https://x/a", "טקסט")])
    system, _ = build_messages(req)
    assert "Never wrap" in system and "(מקור: [1])" in system
    assert "**bold**" in system and "never a whole sentence" in system
    assert "a year or date" in system and "opening hours" in system


# ---------- bold only on the key facts ----------

@pytest.mark.parametrize("line, expected", [
    ("- **SCE נוסדה בשנת 1995.**", "- SCE נוסדה בשנת 1995."),
    ("- **מייסד SCE הוא פרופ' יהודה חדד.** [1]", "- מייסד SCE הוא פרופ' יהודה חדד. [1]"),
    ("**מנהל המחלקה הוא פרופ' שלמה גרינברג**", "מנהל המחלקה הוא פרופ' שלמה גרינברג"),
    ("- **נוסדה ב-1995.** [1]", "- נוסדה ב-1995. [1]"),
    ("**The library is open** from **8:00** to 20:00.", "The library is open from 8:00 to 20:00."),
])
def test_a_sentence_in_bold_loses_its_bold(line, expected):
    assert trim_bold(line) == expected


@pytest.mark.parametrize("line", [
    "- SCE נוסדה בשנת **1995** [1].",
    "- המייסד הוא **פרופ' יהודה חדד** [1].",
    "- **8:00 עד 20:00** [1]",
    "- **10,900 ש\"ח** [2]",
    "- **מתי נוסדה SCE?**",
    "**שעות פתיחה:**",
    "**SCE** היא מכללה להנדסה בבאר שבע.",
])
def test_bold_on_a_key_fact_or_a_short_title_stays(line):
    assert trim_bold(line) == line


class AllBoldLLM(SplittingLLM):
    async def stream(self, req):
        self.calls.append("answer")
        self.requests.append(req)
        yield "- **הספרייה פתוחה בין 8:00 ל-20:00.** [1]\n- בימי ו' היא פתוחה עד **20:00** [1]."


def test_the_visitor_gets_bold_only_on_the_key_facts(site, ingested):
    final = _final(_ask(site, AllBoldLLM(), "מה שעות הספרייה?")[0])
    assert final["kind"] == "answer", final
    assert "**הספרייה" not in final["text"] and "הספרייה פתוחה בין 8:00 ל-20:00." in final["text"]
    assert "עד **20:00**" in final["text"]


def test_the_prompt_shows_right_and_wrong_bold():
    req = GenerationRequest(question="מתי נוסד?", language="he", site_name="SCE",
                            passages=[Passage(1, "t", "https://x/a", "טקסט")])
    system, _ = build_messages(req)
    assert "Right: SCE נוסדה בשנת **1995**. Wrong: **SCE נוסדה בשנת 1995.**" in system
