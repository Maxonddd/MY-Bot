"""Main-content extraction from HTML pages and PDF documents.

HTML: Trafilatura (Barbaresi, 2021) removes menus, ads and footers and keeps headings.
If it returns nothing (very short pages), a BeautifulSoup fallback is used.
"""
from __future__ import annotations

import io
import logging
import re
from dataclasses import dataclass

from bs4 import BeautifulSoup

from app.nlp.text import clean_whitespace, detect_language

log = logging.getLogger(__name__)

try:  # trafilatura is a hard dependency, but keep the fallback path testable
    import trafilatura
except ImportError:  # pragma: no cover
    trafilatura = None


@dataclass
class ExtractedDocument:
    title: str
    text: str  # Markdown-like: headings start with '#'
    language: str
    last_updated: str | None = None


def _meta_date(soup: BeautifulSoup) -> str | None:
    for attr, name in (
        ("property", "article:modified_time"),
        ("name", "last-modified"),
        ("property", "article:published_time"),
        ("name", "date"),
    ):
        tag = soup.find("meta", attrs={attr: name})
        if tag and tag.get("content"):
            return tag["content"][:32]
    t = soup.find("time", attrs={"datetime": True})
    return t["datetime"][:32] if t else None


# Accessibility toolbars, cookie banners and chat bubbles that scripts add to every page. A browser reading
# sees them; they are not the page. Matched on id / class / aria-label.
_WIDGET_HINT = re.compile(
    r"(nagish|userway|equalweb|accessibe|acsb|a11y|pojo-accessibility|accessibility|access-?widget|"
    r"enable-?toolbar|sogo|wah-|cookie|consent|gdpr|cmplz|onetrust|cookieyes|cky-|moove|borlabs|"
    r"tawk|intercom|crisp-client|fb-root|whatsapp-?(chat|button|widget)|joinchat|skip-?link)",
    re.I)


_PAGE_ITSELF = re.compile(r"(statement|declaration|policy|privacy|terms|הצהרת|מדיניות)", re.I)  # the page about it


def _is_widget(el) -> bool:
    attrs = getattr(el, "attrs", None)
    if not attrs:
        return False
    hint = " ".join([attrs.get("id") or ""] + list(attrs.get("class") or []) + [attrs.get("aria-label") or ""])
    return (bool(hint.strip()) and bool(_WIDGET_HINT.search(hint)) and not _PAGE_ITSELF.search(hint)
            and el.name not in ("html", "body", "main", "article"))


def strip_widgets(soup: BeautifulSoup) -> BeautifulSoup:
    """Removes accessibility, cookie and chat widgets from the page (in place)."""
    for el in list(soup.find_all(True)):
        if el.parent is not None and _is_widget(el):
            el.decompose()
    return soup


def _site_header(el) -> bool:
    """The site's top bar (logo, menu), not an article's own header (title, date, opening paragraph)."""
    if el.find_parent(["article", "main"]) or el.find_parent(attrs={"role": "main"}):
        return False
    return bool(el.find("nav") or len(el.find_all("a")) >= 5 or _MENU_HINT.search(
        " ".join([el.get("id") or ""] + list(el.get("class") or []))))


def _fallback_html(soup: BeautifulSoup) -> str:
    for tag in soup(["script", "style", "noscript", "nav", "footer", "aside", "form", "svg"]):
        tag.decompose()
    for tag in soup.find_all("header"):
        if tag.parent is not None and _site_header(tag):
            tag.decompose()
    root = soup.find("main") or soup.find("article") or soup.body or soup
    lines: list[str] = []
    for el in root.find_all(["h1", "h2", "h3", "h4", "p", "li", "td", "dd", "dt"]):
        txt = el.get_text(" ", strip=True)
        if not txt:
            continue
        if el.name in ("h1", "h2", "h3", "h4"):
            lines.append("#" * int(el.name[1]) + " " + txt)
        elif el.name == "li":
            lines.append("- " + txt)
        else:
            lines.append(txt)
    return "\n\n".join(lines)


def _description(soup: BeautifulSoup) -> str:
    for attr, name in (("property", "og:description"), ("name", "description"), ("name", "twitter:description")):
        tag = soup.find("meta", attrs={attr: name})
        if tag and (tag.get("content") or "").strip():
            return re.sub(r"\s+", " ", tag["content"]).strip()
    return ""


THIN_TEXT = 400  # a page with less text than this gets its own description (often the article's opening)


def extract_html(html: str, url: str = "") -> ExtractedDocument:
    soup = strip_widgets(BeautifulSoup(html, "lxml"))
    html = str(soup)
    title = (soup.title.get_text(strip=True) if soup.title else "") or (
        soup.find("h1").get_text(strip=True) if soup.find("h1") else url
    )
    lang_attr = (soup.html.get("lang") if soup.html else None) or ""
    text = ""
    if trafilatura is not None:
        try:
            text = trafilatura.extract(
                html,
                url=url or None,
                output_format="markdown",
                include_tables=True,
                include_links=False,
                include_comments=False,
                favor_recall=True,
            ) or ""
        except Exception as exc:  # noqa: BLE001
            log.debug("trafilatura failed on %s: %s", url, exc)
    if len(text) < 80:
        text = _fallback_html(BeautifulSoup(html, "lxml"))
    text = clean_whitespace(text)
    try:
        extra = missing_visible_lines(html, text)
    except Exception as exc:  # noqa: BLE001
        log.debug("visible-text check failed on %s: %s", url, exc)
        extra = []
    if extra:  # contact boxes, hours, short facts the extractor dropped
        text = clean_whitespace(text + "\n\n" + "\n".join(extra))
    try:
        slides = slide_blocks(html, text)
    except Exception as exc:  # noqa: BLE001
        log.debug("slide check failed on %s: %s", url, exc)
        slides = []
    if slides:  # timelines, carousels, tabs: one block per slide, so a year stays with its text
        text = clean_whitespace(text + "\n\n" + "\n\n".join(slides))
    from app.ingestion.boilerplate import widget_lines

    text = clean_whitespace(widget_lines(text))
    desc = _description(soup)
    if len(text) < THIN_TEXT and len(desc) >= 40 and desc[:40] not in re.sub(r"\s+", " ", text):
        # A short post (a few lines and a gallery): its text is often in the page header, which the extractors
        # treat as the site's frame. The page's own description has it. (A description shared by every page is
        # taken out later with the site's other repeated lines.)
        text = clean_whitespace(desc + "\n\n" + text)
    language = lang_attr[:2].lower() if lang_attr[:2].lower() in ("he", "en") else detect_language(text)
    return ExtractedDocument(title=title[:500], text=text, language=language, last_updated=_meta_date(soup))


FINAL_LETTERS = "ךםןףץ"
_HEB_WORD = re.compile(r"[\u05d0-\u05ea]{2,}")
_LTR_RUN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.:,/\-_%@+']*[A-Za-z0-9%])?")
_MIRROR = str.maketrans("()[]{}<>", ")(][}{><")


def is_visual_order(text: str) -> bool:
    """Some PDFs store Hebrew in visual order, so extraction returns each line reversed
    ("םולש" instead of "שלום"). Final letters (ך ם ן ף ץ) only end words in real Hebrew; when many
    words *start* with one, the text is reversed."""
    words = _HEB_WORD.findall(text)
    starts = sum(1 for w in words if w[0] in FINAL_LETTERS)
    ends = sum(1 for w in words if w[-1] in FINAL_LETTERS)
    return starts >= 3 and starts > 2 * ends


def fix_visual_order(text: str) -> str:
    """Reverses each line back to logical order, keeping numbers and Latin words readable."""
    out = []
    for line in text.splitlines():
        rev = line[::-1].translate(_MIRROR)
        out.append(_LTR_RUN.sub(lambda m: m.group(0)[::-1], rev))
    return "\n".join(out)


def extract_pdf(data: bytes, url: str = "") -> ExtractedDocument:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001
        log.warning("cannot read PDF %s: %s", url, exc)
        return ExtractedDocument(title=url, text="", language="he")
    parts = []
    for i, page in enumerate(reader.pages):
        try:
            t = page.extract_text() or ""
        except Exception:  # noqa: BLE001
            t = ""
        if t.strip():
            if is_visual_order(t):
                t = fix_visual_order(t)
                log.info("%s page %d: Hebrew was stored in reverse order, fixed", url or "PDF", i + 1)
            parts.append(f"## Page {i + 1}\n\n{t}")
    text = clean_whitespace("\n\n".join(parts))
    meta_title = ""
    try:
        meta_title = (reader.metadata.title or "") if reader.metadata else ""
    except Exception:  # noqa: BLE001
        pass
    title = meta_title or re.sub(r"[-_]+", " ", url.rsplit("/", 1)[-1].rsplit(".", 1)[0]) or url
    if not re.search(r"[A-Za-z\u0590-\u05ff]{3,}", title):  # e.g. "1497431810838": use the first real line
        first = next((ln.strip() for ln in text.splitlines()
                      if len(re.findall(r"[A-Za-z\u0590-\u05ff]", ln)) >= 4 and not ln.startswith("## Page")), "")
        title = first[:90] or title
    return ExtractedDocument(title=title, text=text, language=detect_language(text))


# --- Site navigation menu -------------------------------------------------------------------------
# Trafilatura drops menus on purpose (they repeat on every page), but on many sites the menu is the only
# place that lists the faculties, departments or services ("which engineering programmes do you have?").
# The menu is therefore extracted once per scan as a page of its own.

_MENU_HINT = re.compile(r"(^|[-_ ])(nav|menu|mega)", re.I)
_SKIP_LINK = re.compile(r"^(דלג|חיפוש|search|skip|menu|תפריט|סגור|close|english|עברית|العربية|русский)\b", re.I)


def _own_text(el) -> str:
    """Text of a list item without the text of the lists nested inside it."""
    parts = []
    for s in el.find_all(string=True):
        if any(p.name in ("ul", "ol") for p in s.parents if p is not el and el in p.parents):
            continue
        parts.append(s.strip())
    return re.sub(r"\s+", " ", " ".join(p for p in parts if p)).strip()


def _li_label(li) -> str:
    """The item's own label: its direct text or its first link/label child, not the sub-menu under it."""
    direct = " ".join(t.strip() for t in li.find_all(string=True, recursive=False) if t.strip())
    if direct:
        return re.sub(r"\s+", " ", direct)
    for c in li.find_all(recursive=False):
        if c.name in ("ul", "ol", "div", "section"):
            if c.name == "div" and not c.find(["ul", "ol", "div"]):
                return re.sub(r"\s+", " ", c.get_text(" ", strip=True))
            continue
        return re.sub(r"\s+", " ", c.get_text(" ", strip=True))
    return _own_text(li)


def _short_label(el) -> str:
    if el is None or getattr(el, "name", None) in (None, "ul", "ol", "script", "style"):
        return ""
    if el.find(["ul", "ol"]):
        return ""
    txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
    return txt if 2 <= len(txt) <= 60 else ""


def _list_path(ul, root) -> list[str]:
    path: list[str] = []
    prev = ul.find_previous_sibling()
    label = _short_label(prev)
    parent = ul.parent
    # The heading of the column (e.g. "הפקולטה להנדסה") is usually the parent's first child.
    if parent is not None and parent is not root:
        first = next((c for c in parent.find_all(recursive=False)), None)
        head = _short_label(first) if first is not prev else ""
        if head:
            path.append(head)
    if label:
        path.append(label)
    for anc in ul.parents:
        if anc is root:
            break
        if anc.name == "li":
            own = _li_label(anc)
            if own and len(own) <= 60:
                path.insert(0, own)
    out: list[str] = []
    for p in path:
        if p not in out:
            out.append(p)
    return out


def extract_menu(html: str) -> str:
    """Navigation menus as Markdown: '## Faculty > Degree' followed by '- item' lines."""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg", "form"]):
        tag.decompose()
    roots = []
    for el in soup.find_all(True):
        hint = " ".join([el.get("id") or ""] + list(el.get("class") or []))
        if el.name in ("nav", "header") or el.get("role") == "navigation" or _MENU_HINT.search(hint):
            if not any(r in el.parents for r in roots):
                roots = [r for r in roots if el not in r.parents]
                roots.append(el)
    sections: list[str] = []
    seen_items: set[str] = set()
    for root in roots:
        for ul in root.find_all(["ul", "ol"]):
            items = []
            for li in ul.find_all("li", recursive=False):
                t = _li_label(li)
                if t and len(t) <= 80 and not _SKIP_LINK.match(t):
                    items.append(t)
            if len(items) < 2:
                continue
            path = _list_path(ul, root)
            key = " > ".join(path) + "|" + "|".join(items)
            if key in seen_items:  # menus are often repeated (desktop + mobile)
                continue
            seen_items.add(key)
            heading = " > ".join(path) or "תפריט האתר"
            sections.append(f"## {heading}\n\n" + "\n".join(f"- {i}" for i in items))
    if not sections:  # menus built from <div>s and links only
        links = []
        for root in roots:
            for a in root.find_all("a"):
                t = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
                if 2 <= len(t) <= 80 and t not in links and not _SKIP_LINK.match(t):
                    links.append(t)
        if len(links) >= 5:
            sections.append("## תפריט האתר\n\n" + "\n".join(f"- {t}" for t in links))
    return clean_whitespace("\n\n".join(sections))[:20000]


# --- What the site says about itself --------------------------------------------------------------
# "What is <name>?" is rarely answered by any one page: the description is in the home page's <title> and
# <meta name="description">, which the page text leaves out. They are kept as an "About" page.

def extract_about(html: str) -> dict:
    soup = BeautifulSoup(html, "lxml")

    def meta(*names: str) -> str:
        for n in names:
            tag = soup.find("meta", attrs={"name": n}) or soup.find("meta", attrs={"property": n})
            if tag and tag.get("content", "").strip():
                return re.sub(r"\s+", " ", tag["content"]).strip()
        return ""

    return {"title": re.sub(r"\s+", " ", soup.title.get_text(" ", strip=True)) if soup.title else "",
            "site_name": meta("og:site_name", "application-name"),
            "description": meta("description", "og:description", "twitter:description"),
            "keywords": meta("keywords")}


# --- Site footer: address, phone, e-mail, hours ----------------------------------------------------
# Like the menu, the footer repeats on every page and is dropped from the page text, but it is where most
# sites write their address and contact details ("where are you?").
_FOOTER_HINT = re.compile(r"(^|[-_ ])(footer|foot|contact|address|bottom)", re.I)


def extract_footer(html: str) -> str:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg", "form", "iframe"]):
        tag.decompose()
    roots = []
    for el in soup.find_all(True):
        hint = " ".join([el.get("id") or ""] + list(el.get("class") or []))
        if el.name in ("footer", "address") or el.get("role") == "contentinfo" or _FOOTER_HINT.search(hint):
            if el.name in ("html", "body") or any(r in el.parents for r in roots):
                continue
            roots = [r for r in roots if el not in r.parents]
            roots.append(el)
    lines: list[str] = []
    for root in roots:
        for raw in root.get_text("\n").splitlines():
            line = re.sub(r"\s+", " ", raw).strip()
            if 2 <= len(line) <= 200 and line not in lines and not _SKIP_LINK.match(line):
                lines.append(line)
    text = "\n".join(lines)
    return text[:4000] if len(text) >= 30 else ""


# --- Visible text of a page, straight from the HTML ------------------------------------------------
# Banners, hero sections and sliders are dropped by the main-text extractor (they look like layout), but
# on many home pages they hold the one sentence that says what the organisation does.
_LAYOUT_HINT = re.compile(r"(^|[-_ ])(hero|banner|slider|slide|intro|headline|tagline|subtitle|lead|jumbotron|cover)", re.I)


def extract_intro(html: str, limit: int = 2500) -> str:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "form", "iframe", "template", "select", "button"]):
        tag.decompose()
    for el in soup.find_all(True):
        if el.get("aria-hidden") == "true" or "display:none" in (el.get("style") or "").replace(" ", ""):
            el.decompose()
    body = soup.body or soup
    lines: list[str] = []
    for el in body.find_all(["h1", "h2", "h3", "p", "div", "span", "li", "a"]):
        hint = " ".join([el.get("id") or ""] + list(el.get("class") or []))
        whole = el.name in ("h1", "h2", "h3", "p") or bool(_LAYOUT_HINT.search(hint))
        if whole:  # read as one text: animated banners split sentences into many small <span>s
            own = el.get_text(" ", strip=True)
            own = re.sub(r"(?<=\S) (?=[^\s\w])|(?<=[^\s\w]) (?=\S)", "", own) if len(own.split()) > 25 and \
                sum(len(w) == 1 for w in own.split()) > len(own.split()) / 2 else own  # letter-by-letter
        else:
            own = " ".join(t.strip() for t in el.find_all(string=True, recursive=False) if t.strip())
        own = re.sub(r"\s+", " ", own).strip()
        if not own or own in lines or any(own in x for x in lines):
            continue
        words = len(own.split())
        # headings and banner text always; elsewhere sentences only (menus and buttons are single words)
        if el.name in ("h1", "h2") or _LAYOUT_HINT.search(hint) or words >= 6:
            if len(own) <= 400:
                lines.append(own)
        if sum(len(x) for x in lines) >= limit:
            break
    return "\n".join(lines)[:limit]


# --- Short visible lines the main-text extractor leaves out ---------------------------------------
# Page builders (Elementor, Wix...) put contact details and hours in small boxes: "שעות הפעילות:",
# "ימים א'-ה' | 08:00-17:00". The extractor sees them as layout. They are added back to the page text.
_PAGE_FOOTER = re.compile(r"(^|[-_ ])(footer|bottom)", re.I)
_BUTTON_WORDS = {"קרא עוד", "לקריאה נוספת", "עוד", "לחצו כאן", "לפרטים", "שלח", "שליחה", "המשך", "הרשמה", "חזרה",
                 "read more", "more", "click here", "send", "submit", "next", "back", "menu", "תפריט", "חיפוש", "search"}


def missing_visible_lines(html: str, have: str, limit: int = 3000) -> list[str]:
    soup = strip_widgets(BeautifulSoup(html, "lxml"))
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "form", "iframe", "template",
                     "select", "button"]):
        tag.decompose()
    for tag in soup.find_all("header"):  # an article's own header (title, date, first lines) is kept
        if tag.parent is not None and _site_header(tag):
            tag.decompose()
    for el in soup.find_all(True):
        hint = " ".join([el.get("id") or ""] + list(el.get("class") or []))
        if el.get("aria-hidden") == "true" or _MENU_HINT.search(hint) or _PAGE_FOOTER.search(hint):
            el.decompose()  # (contact and address boxes are kept: they are the point)
    have_norm = re.sub(r"\s+", " ", have)
    out, total = [], 0
    for raw in (soup.body or soup).get_text("\n").splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        if len(line) < 3 or line.lower() in _BUTTON_WORDS or line in have_norm or line in out:
            continue
        words = len(line.split())
        useful = words >= 4 or bool(re.search(r"\d", line)) or line.endswith(":") or "@" in line
        if useful and len(line) <= 300:
            out.append(line)
            total += len(line)
            if total >= limit:
                break
    return out


# ---------------------------------------------------------------- sliders, timelines, carousels, tabs
# Only one slide is shown at a time; the others are hidden (often aria-hidden="true"), so the extractors
# skip them, and a timeline's "1983-2003" ends up far from its text. Each slide is read as one block.
_SLIDE_HINT = re.compile(r"(^|[-_ ])(swiper-slide|slick-slide|carousel-item|splide__slide|glide__slide|owl-item|"
                         r"timeline|tab-content|tab-pane|elementor-tab-content|e-n-tab|accordion-body|"
                         r"elementor-accordion-item|jet-timeline|slide)([-_ ]|$)", re.I)
_CLONE_HINT = re.compile(r"(duplicate|cloned|clone)", re.I)


def slide_blocks(html: str, have: str, limit: int = 6000) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "header", "footer", "form", "template"]):
        tag.decompose()
    have_norm = re.sub(r"\s+", " ", have)
    out, seen, total = [], set(), 0
    for el in soup.find_all(True):
        cls = " ".join(el.get("class") or [])
        if not _SLIDE_HINT.search(cls) or _CLONE_HINT.search(cls):
            continue
        if el.find_parent(class_=_SLIDE_HINT):  # the outermost slide only
            continue
        parts = [re.sub(r"\s+", " ", t).strip() for t in el.stripped_strings]
        parts = [p for p in parts if p]
        block = " ".join(parts)
        if len(block) < 25 or len(block) > 1500 or block in seen:
            continue
        seen.add(block)
        if block in have_norm:
            continue
        # keep the slide when a real part of it is missing from the text, or when its parts are split apart
        missing = [p for p in parts if len(p) > 3 and p not in have_norm]
        if not missing:
            pos = [have_norm.find(p) for p in parts if len(p) > 3]
            if len(pos) < 2 or max(pos) - min(pos) < 400:
                continue  # already in the text, and close together
        lines = [parts[0]] + ([" ".join(parts[1:])] if len(parts) > 1 else [])
        out.append("\n".join(lines))
        total += len(block)
        if total >= limit:
            break
    return out


# ---------------------------------------------------------------- protected e-mail addresses
# Many sites (Cloudflare "email protection", WordPress plugins) hide addresses from bots: the page has
# "[email protected]" or just "@", and the real address is encoded in data-cfemail or in a mailto: link.
# A visitor's browser decodes it; a plain download does not. They are decoded here, so the bot knows them.
_CF_HREF = re.compile(r"/cdn-cgi/l/email-protection#([0-9a-fA-F]+)")


def _cf_decode(hexstr: str) -> str:
    try:
        data = bytes.fromhex(hexstr)
        key = data[0]
        return bytes(b ^ key for b in data[1:]).decode("utf-8")
    except (ValueError, IndexError, UnicodeDecodeError):
        return ""


def decode_protected_emails(html: str) -> str:
    if "cfemail" not in html and "email-protection" not in html and "mailto:" not in html:
        return html
    soup = BeautifulSoup(html, "lxml")
    changed = False
    for el in soup.select("[data-cfemail]"):
        email = _cf_decode(el.get("data-cfemail", ""))
        if "@" in email:
            el.replace_with(email)
            changed = True
    for a in soup.find_all("a", href=True):
        href = a["href"]
        m = _CF_HREF.search(href)
        email = _cf_decode(m.group(1)) if m else (href[7:].split("?")[0].strip() if href.lower().startswith("mailto:") else "")
        if "@" in email and email not in a.get_text():
            text = a.get_text(" ", strip=True)
            # "[email protected]", "@", "דוא\"ל" or an icon: the address itself is shown instead / next to it
            if not text or "protected" in text or text in ("@", "email", "מייל", "דוא\"ל", "דואר אלקטרוני") or "@" in text:
                a.string = email
            else:
                a.append(f" ({email})")
            changed = True
    return str(soup) if changed else html
