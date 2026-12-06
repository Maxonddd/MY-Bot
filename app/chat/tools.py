"""Facts the language model cannot know by itself, computed by code: always right, never guessed.

A model has no clock: asked "what time is it?" it invents an answer. These "tools" give the real value,
from the clock of the computer the server runs on, in the visitor's own time zone when the widget sends
it (only the zone name, e.g. "Asia/Jerusalem", which every browser knows). Nothing else is read from the
visitor's computer.

  now(tz)          date, time, weekday
  hebrew_date()    the Hebrew (Jewish) date, with pyluach when installed
  calculate(text)  simple arithmetic and percentages, evaluated safely (no eval of code)
  identity(...)    who the bot is and what it does, from the bot's own settings
"""
from __future__ import annotations

import ast
import operator
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

DEFAULT_TZ = "Asia/Jerusalem"
WEEKDAYS_HE = ["שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת", "ראשון"]
MONTHS_HE = ["ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני", "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר"]


def now(tz: str | None = None) -> datetime:
    try:
        zone = ZoneInfo(tz) if tz else ZoneInfo(DEFAULT_TZ)
    except Exception:  # noqa: BLE001  (unknown zone name: the server's default)
        zone = ZoneInfo(DEFAULT_TZ)
    return datetime.now(zone)


def weekday_he(d: date) -> str:
    return "יום " + WEEKDAYS_HE[d.weekday()] if d.weekday() != 5 else "שבת"


def date_he(d: date) -> str:
    return f"{weekday_he(d)}, {d.day} ב{MONTHS_HE[d.month - 1]} {d.year}"


def hebrew_date(d: date) -> str | None:
    try:
        from pyluach import dates
    except ImportError:
        return None
    return dates.HebrewDate.from_pydate(d).hebrew_date_string()


# ---------------------------------------------------------------- arithmetic
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos, ast.Mod: operator.mod}
_PERCENT_OF = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*(?:מ-?|מתוך|של|of)\s*(\d+(?:\.\d+)?)", re.I)
_EXPR = re.compile(r"[\d\s.+\-*/×÷:^()%]+")


def _eval(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 12:
            raise ValueError("too large")
        return _OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    raise ValueError("not arithmetic")


def _fmt(x: float) -> str:
    if abs(x - round(x)) < 1e-9:
        return f"{int(round(x)):,}"
    return f"{x:,.4f}".rstrip("0").rstrip(".")


def calculate(text: str) -> tuple[str, str] | None:
    """("15% מ-200", "30"), or None when the message is not a calculation."""
    t = text.replace("×", "*").replace("÷", "/").replace("^", "**").replace(",", "")
    t = re.sub(r"(?<=[\d)])\s*[xX]\s*(?=[\d(])", "*", t)  # 1983x1758 means 1983*1758
    m = _PERCENT_OF.search(t)
    if m:
        a, b = float(m.group(1)), float(m.group(2))
        return f"{_fmt(a)}% מ-{_fmt(b)}", _fmt(a * b / 100)
    runs = [r.strip() for r in _EXPR.findall(t) if re.search(r"\d", r) and re.search(r"[+\-*/%]", r.strip(" ."))]
    if not runs:
        return None
    expr = max(runs, key=len).strip(" .:")
    if not re.match(r"^[\d(\-]", expr) or not re.search(r"\d\s*[+\-*/%]+\s*[\d(]", expr):
        return None  # a phone number (03-1234567) or a date is not a sum
    if re.fullmatch(r"0\d{1,2}-\d{6,7}", expr) or re.fullmatch(r"\d{1,2}[/.-]\d{1,2}([/.-]\d{2,4})?", expr):
        return None
    try:
        value = _eval(ast.parse(expr.replace("%", "/100"), mode="eval").body)
    except (SyntaxError, ValueError, ZeroDivisionError, TypeError, OverflowError):
        return None
    return expr, _fmt(float(value))


# ---------------------------------------------------------------- answers
def answer(kind: str, lang: str, *, tz: str | None = None, text: str = "", bot_name: str = "", site_name: str = "",
           topics: list[str] | None = None, handoff: bool = True, examples: list[str] | None = None,
           page_topics: list[str] | None = None) -> str | None:
    """The reply for a tool question, or None when the tool has nothing to say."""
    he = lang != "en"
    n = now(tz)
    if kind == "time":
        return f"השעה עכשיו {n:%H:%M}." if he else f"It's {n:%H:%M} now."
    if kind == "date":
        heb = hebrew_date(n.date())
        if he:
            return f"היום {date_he(n.date())}" + (f", {heb}." if heb else ".")
        return f"Today is {n:%A, %B} {n.day}, {n.year}."
    if kind == "hebrew_date":
        heb = hebrew_date(n.date())
        if heb is None:
            return answer("date", lang, tz=tz)
        return f"היום {heb} ({n.day}.{n.month}.{n.year})." if he else f"Today's Hebrew date is {heb}."
    if kind == "weekday":
        return f"היום {weekday_he(n.date())}." if he else f"Today is {n:%A}."
    if kind == "math":
        got = calculate(text)
        if got is None:
            return None
        expr, value = got
        return f"{expr} = {value}" if he else f"{expr} = {value}"
    topics = topics or page_topics
    if kind == "capabilities" and (examples or topics):
        ex = examples or []
        if he:
            out = f"כמעט כל דבר על {site_name}. "
            if ex:
                out += "למשל, אפשר לשאול אותי:\n" + "\n".join(f"{i}. {q}" for i, q in enumerate(ex[:4], 1))
            else:
                out += "למשל על " + ", ".join(topics[:5]) + "."
            out += "\n\nאני גם יודע מה השעה והתאריך ולעשות חשבון פשוט."
            if handoff:
                out += " ומה שאני לא יודע, אני מעביר לנציג אנושי."
            return out
        out = f"Almost anything about {site_name}. "
        out += ("For example:\n" + "\n".join(f"{i}. {q}" for i, q in enumerate(ex[:4], 1))) if ex else \
            "For example about " + ", ".join(topics[:5]) + "."
        return out
    if kind in ("identity", "capabilities"):
        bot = bot_name or (f"העוזר הדיגיטלי של {site_name}" if he else f"the digital assistant of {site_name}")
        about = ", ".join((topics or [])[:4])
        if he:
            out = (f"אני {bot}." if site_name and site_name in bot else f"אני {bot}, העוזר הדיגיטלי של {site_name}.")
            out += f" התפקיד שלי הוא לענות על שאלות על {site_name} מתוך המידע שבאתר"
            out += f", למשל על {about}." if about else "."
            out += " אני גם יודע מה השעה והתאריך ולעשות חשבון פשוט."
            if handoff:
                out += " ואם אני לא יודע, אני מעביר את הפנייה לנציג אנושי."
            return out
        out = f"I'm {bot}, the digital assistant of {site_name}. I answer questions about {site_name} from its website"
        out += f", for example about {about}." if about else "."
        if handoff:
            out += " If I don't know, I pass you to a person."
        return out
    return None
