"""The scan keeps a page's own content: no accessibility widget, no cookie banner, no site-wide frame."""
from app.ingestion import boilerplate
from app.ingestion.extractor import extract_html

WIDGET = """
<div id="nagishli-toolbar" class="nagish-panel"><ul>
<li><b>הבא :</b> עבור לרכיב הבא</li><li><b>הקודם :</b> עבר לרכיב הקודם</li>
<li><b>לחץ :</b> בחר את האלמנט הנוכחי</li><li><b>הקלד :</b> התחל הקלדה בשדה הנוכחי</li>
<li><b>מחק :</b> מחיקת הטקסט הקיים מהשדה הנוכחי</li><li>ניגודיות כהה</li><li>גופן קריא</li>
<li>הגדלת טקסטים</li><li>עצירת אנימציות</li><li>מונוכרום</li></ul></div>
<div class="cookie-notice">אנו משתמשים בעוגיות כדי לשפר את חוויית השימוש באתר. <button>אישור</button></div>
"""

# Kannot: a short post whose text sits in the post's own header, then a gallery; the widget is bigger.
POST = f"""<html lang="he"><head><title>קבלת שבת בכפר - כנות</title>
<meta property="og:description" content="ביום שישי 4/12/16 ארגנו תלמידי שכבה ח' קבלת שבת בהובלת רכז השכבה והמחנכות. התלמידים נהנו מפיוטים, מלימוד ומסעודת שבת."></head>
<body><header class="site-header"><nav><a href="/">ראשי</a><a href="/a">אודות</a><a href="/b">בית ספר</a>
<a href="/c">פנימייה</a><a href="/d">משק</a></nav></header>
<main><article><header class="entry-header"><h1>קבלת שבת בכפר</h1>
<p>ביום שישי 4/12/16 ארגנו תלמידי שכבה ח' קבלת שבת בהובלת רכז השכבה והמחנכות.</p></header>
<div class="gallery"><img src="1.jpg"><img src="2.jpg"></div></article></main>
{WIDGET}
<footer>עיצוב: סטודיו הקמת האתר: חברה</footer></body></html>"""


def test_widget_and_cookie_banner_are_not_the_page():
    text = extract_html(POST, "https://example.org/shabbat/").text
    assert "4/12/16" in text, text
    assert "עבור לרכיב הבא" not in text
    assert "ניגודיות כהה" not in text
    assert "עוגיות" not in text


def test_widget_lines_are_dropped_from_text_without_markup():
    md = "\n".join(["תוכן העמוד: שעות הפתיחה של הספרייה הן 8:00-16:00",
                    "- **הבא :** עבור לרכיב הבא", "- **הקודם :** עבר לרכיב הקודם",
                    "- **לחץ :** בחר את האלמנט הנוכחי", "- **ניגודיות כהה**", "- **גופן קריא**"])
    out = boilerplate.widget_lines(md)
    assert "שעות הפתיחה" in out and "עבור לרכיב" not in out and "ניגודיות" not in out


def test_one_widget_word_in_a_real_page_is_kept():
    text = "הבא: טופס ההרשמה לשנה הבאה\nהמשך המידע על ההרשמה"
    assert boilerplate.widget_lines(text) == text


def test_accessibility_statement_page_is_kept():
    html = ("<html><body><main><div class='accessibility-statement'><h1>הצהרת נגישות</h1>"
            "<p>האתר הונגש לפי תקן ישראלי 5568 ברמה AA. רכזת הנגישות: דנה, טלפון 08-1234567.</p>"
            "</div></main></body></html>")
    assert "5568" in extract_html(html).text


def test_lines_on_most_pages_are_the_sites_frame():
    lines = boilerplate.SiteLines()
    frame_line = "- כל הזכויות שמורות לכפר הנוער"
    for i in range(10):
        lines.add(f"# עמוד {i}\nתוכן מיוחד לעמוד מספר {i}\n{frame_line}\n* **תפריט:** אודות")
    frame = lines.frame()
    assert boilerplate.key(frame_line) in frame and boilerplate.key("תפריט: אודות") in frame
    clean = boilerplate.strip(f"# עמוד 3\nתוכן מיוחד לעמוד מספר 3\n{frame_line}", frame)
    assert "כל הזכויות" not in clean and "תוכן מיוחד" in clean


def test_small_sites_keep_everything():
    lines = boilerplate.SiteLines()
    for i in range(5):
        lines.add("שורה שחוזרת\nתוכן " + str(i))
    assert lines.frame() == set()


def test_earlier_frame_is_used_by_a_short_update():
    lines = boilerplate.SiteLines({"כל הזכויות שמורות"})
    lines.add("תוכן חדש\nכל הזכויות שמורות")
    assert "כל הזכויות שמורות" in lines.frame()


# ---------------------------------------------------------------- a whole scan
def _frame_site(request):
    import httpx

    path = request.url.path
    n = 10
    if path == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\n")
    if path in ("/", "") or path.startswith("/p"):
        i = 0 if path in ("/", "") else int(path.strip("/p") or 0)
        links = "".join(f'<a href="/p{k}/">עמוד {k}</a>' for k in range(1, n))
        body = (f"<html lang='he'><head><title>עמוד {i}</title></head><body><nav>{links}</nav><main>"
                f"<h1>נושא מספר {i}</h1><p>זה התוכן המיוחד של עמוד מספר {i}, עם פרטים שאין בשום עמוד אחר באתר.</p>"
                f"<p>מוקד הקליטה של כפר הנוער זמין לכל שאלה בימים א-ה במשך כל השנה כולה.</p><p>טלפון המוקד</p><p>08-8548111</p></main>"
                f"{WIDGET}</body></html>")
        return httpx.Response(200, text=body, headers={"content-type": "text/html; charset=utf-8"})
    return httpx.Response(404)


def test_scan_leaves_the_sites_frame_out_of_the_passages():
    import asyncio

    import httpx
    from sqlalchemy import select

    from app.db.models import Chunk, Page, SiteFrame
    from app.db.session import get_session
    from app.ingestion.pipeline import ingest_site
    from app.sites.autoconfig import make_site_config

    site, _ = make_site_config("https://frame.example/", name="כפר", site_id="frame-test", check=False, max_pages=30)
    with get_session() as s:
        run = asyncio.run(ingest_site(s, site, client=httpx.AsyncClient(transport=httpx.MockTransport(_frame_site))))
        assert run.status == "done", run.error
        texts = [t for t in s.scalars(select(Chunk.text).join(Page, Page.id == Chunk.page_id).where(
            Chunk.site_id == "frame-test", Page.url.not_like("%#%")))]
        assert len(texts) >= 8
        assert not any("מוקד הקליטה" in t for t in texts), "the line on every page stays in the passages"
        assert not any("עבור לרכיב הבא" in t or "עוגיות" in t for t in texts)
        assert sum("התוכן המיוחד" in t for t in texts) >= 8
        assert s.get(SiteFrame, "frame-test").lines
        common = [t for t in s.scalars(select(Chunk.text).where(Chunk.site_id == "frame-test", Chunk.url.like("%#site-common")))]
        assert common and "08-8548111" in common[0], "the phone on every page is kept once"
        # a second scan of the same site changes nothing
        again = asyncio.run(ingest_site(s, site, client=httpx.AsyncClient(transport=httpx.MockTransport(_frame_site))))
        assert again.status == "done" and again.pages_changed == 0


def test_page_keeps_its_own_title_line_and_frame_facts_are_kept_once():
    frame = {boilerplate.key(x) for x in ("שעות פעילות התאגיד- קבלת קהל", "דיווח על תקלה", "1800-50-41-42", "אודותינו")}
    page = "שעות פעילות התאגיד- קבלת קהל\nיבנה\nא', ב' : 8:30-13:30\nאודותינו"
    clean = boilerplate.strip(page, frame, "שעות פעילות התאגיד- קבלת קהל")
    assert clean.startswith("שעות פעילות התאגיד") and "אודותינו" not in clean
    texts = ["אודותינו\nדיווח על תקלה\n1800-50-41-42\nתוכן 1", "אודותינו\nדיווח על תקלה\n1800-50-41-42\nתוכן 2"]
    assert boilerplate.frame_facts(texts, frame) == "דיווח על תקלה\n1800-50-41-42"


def test_card_never_takes_a_notice_date_for_the_founding():
    from app.knowledge.profile import recent_date

    assert recent_date("החברה פעילה מאז 02/11/2026")  or recent_date("פעילה מאז 2099")
    assert not recent_date("מי יבנה נוסדה ביולי 2009")


def test_creative_requests_are_declined_without_searching():
    from app.nlp.commands import is_creative_request

    assert is_creative_request("תכתוב לי שיר על הים") and is_creative_request("write me a poem")
    assert not is_creative_request("ספר לי על מי יבנה") and not is_creative_request("איך כותבים מכתב לתאגיד?")


def test_check_grading_ignores_source_marks_and_wording():
    from app.quality.checks import grade

    class E:
        name = "x"

        def embed_documents(self, texts):
            return [[1.0, 0.0], [0.0, 1.0]]  # "different meaning": the facts decide

    assert grade('**יו"ר הדירקטוריון של תאגיד מי יבנה הוא:** יצחק רבין [1]',
                 'יו"ר דירקטוריון תאגיד המים והביוב "מי יבנה" הוא יצחק רבין. [2]', "answer", E()) == "ok"
    assert grade("**מי יבנה** נוסדה ביולי **2009**. [2]", "מי יבנה הוקמה בשנת **2009**. [1][3]", "answer", E()) == "ok"
    assert grade("כן, ניתן לשלם דרך על המים. [1]", "לא, אין אפשרות לשלם דרך על המים.", "answer", E()) == "changed"
    assert grade("הטלפון 1-800-50-41-42 [1]", "הטלפון הוא 1800-504-142", "answer", E()) == "ok"
