# Smart Website ChatBot

A plug-and-play RAG assistant that learns any public website, answers visitors' questions **only from that site's content** (with links to the source page), and **hands the conversation over to the right human** when it cannot help.

Final project CS-27-109, Department of Computer Science, SCE - Sami Shamoon College of Engineering.
Students: Maxim Rubinov Movshovich, Yonatan Peker. Advisor: Prof. Shlomo Greenberg.

---

## Quick start (Hebrew) / התחלה מהירה

### התקנה על מחשב חדש (Windows) בשתי פקודות
מורידים את `smart-website-chatbot.zip` לתיקיית ההורדות, ומדביקים ב-PowerShell:
```
Expand-Archive "$HOME\Downloads\smart-website-chatbot.zip" "$HOME" -Force
powershell -ExecutionPolicy Bypass -File "$HOME\smart-website-chatbot\setup.ps1"
```
הסקריפט מתקין Python ו-Ollama אם חסרים, מוריד את המודלים, יוצר `.env`, מתקין חבילות, בודק את החיבור ל-AI, מוסיף קיצור דרך "ChatBot" לשולחן העבודה ומפעיל את הבוט. אפשר להריץ אותו שוב בבטחה.

### שיתוף עם מישהו ברשת אחרת
מריצים פעם אחת:
```
powershell -ExecutionPolicy Bypass -File C:\chatbot\smart-website-chatbot\share.ps1
```
מעכשיו כל הפעלה של הבוט (start.bat, קיצור הדרך, הפעלה מחדש של update.bat) פותחת גם קישור זמני ומוצפן (Cloudflare, בחינם ובלי חשבון).
הקישור מופיע בחלון השחור, בקובץ `data/share-link.txt`, ובדשבורד בתחתית התפריט ("קישור לשותף", עם כפתור העתקה וכפתור כיבוי).
הקישור משתנה בכל הפעלה. אם סיסמת הניהול היא עדיין `change-me`, נוצרת סיסמה חזקה ונשמרת ב-`.env`. עדיף לתת לשותף משתמש משלו בעמוד "משתמשים".
אפשר גם בלי הסקריפט: `SHARE_LINK=1` ב-`.env`, או כפתור "הפעלה" בדשבורד.

### הפעלה בלחיצה כפולה (Windows)
לוחצים לחיצה כפולה על **`start.bat`** בתיקיית הפרויקט. בפעם הראשונה הוא:
1. יוצר סביבה וירטואלית (`.venv`) ומתקין את הספריות (פעם אחת, דקה או שתיים),
2. יוצר קובץ `.env` עם הגדרות ברירת מחדל (פורט 8080),
3. מפעיל את השרת ופותח את הדפדפן על דף הדמו. אתר הדמו נסרק אוטומטית כמה שניות אחרי ההפעלה.

כדי לעצור: סוגרים את החלון השחור. בפעם הבאה שוב לוחצים על `start.bat` (ההתקנה לא חוזרת).
ב-Mac/Linux: `./start.sh`.

| מה | כתובת |
|---|---|
| דמו של הצ'אט | http://localhost:8080/demo/ |
| ממשק נציגים (פניות, אתרים, מדדים) | http://localhost:8080/admin/ (סיסמה: `ADMIN_TOKEN` מ-`.env`, ברירת מחדל `change-me`) |
| ניסוי הבוט על כל אתר מחובר | http://localhost:8080/demo/try.html?key=המפתח |
| תיעוד ה-API | http://localhost:8080/docs |

### חיבור אתר חדש (כל אתר ציבורי)
**מממשק הנציגים:** לשונית "אתרים" ← "חיבור אתר חדש" ← מכניסים כתובת (למשל `https://www.sce.ac.il`) ← "חיבור וסריקה".
הסריקה רצה ברקע. כשהיא מסתיימת, לוחצים על "ניסוי הבוט".

**או מהטרמינל:**
```powershell
.\.venv\Scripts\python.exe -m app.cli add-site https://www.sce.ac.il --name "SCE" --ingest
```
הפקודה יוצרת `config/sites/sce-ac-il.yaml`, סורקת את כל האתר ומדפיסה קישור לניסוי ושורת הטמעה.
אם הכתובת כוללת נתיב (למשל `https://site.com/he/`), נסרק רק מה שמתחת לנתיב הזה.
אחר כך אפשר לערוך את קובץ ה-YAML: מחלקות ופרטי קשר לכרטיס הביקור, תגיות לפי נתיב, טקסטים של הווידג'ט.

### איכות התשובות: חיבור מודל AI (יש אפשרויות בחינם)
בלי מודל AI הבוט עובד במצב offline: הוא מוצא את הקטע הנכון באתר ומעתיק ממנו משפטים, אבל לא מנסח תשובה.
עם מודל AI הוא קורא את הקטעים שנמצאו, בוחר רק את מה שרלוונטי לשאלה ומנסח תשובה קצרה עם מקור.

**Google Gemini בחינם (מומלץ, טוב בעברית):**
1. נכנסים ל-https://aistudio.google.com עם חשבון Google ולוחצים "Get API key".
2. פותחים את `.env` ומוסיפים:
```
LLM_PROVIDER=openai
EMBEDDING_PROVIDER=openai
OPENAI_API_KEY=המפתח-שקיבלתם
OPENAI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai
OPENAI_MODEL=gemini-3.5-flash-lite
LLM_REASONING_EFFORT=low
OPENAI_EMBEDDING_MODEL=gemini-embedding-001
```
   `gemini-3.5-flash-lite` הוא המהיר והזול ביותר, ו-`gemini-3.8-flash` עונה טוב יותר. שמות המודלים משתנים, אז אם יש שגיאה 404 בודקים את השם העדכני ב-https://ai.google.dev/gemini-api/docs/models. המגבלות שלכם מופיעות ב-https://aistudio.google.com/rate-limit
3. בודקים שהחיבור עובד: `.\.venv\Scripts\python.exe -m app.cli check-ai`
4. מפעילים מחדש את `start.bat`, ובממשק הנציגים לוחצים "סריקה ועדכון" על כל אתר (כדי לחשב מחדש את ה-embeddings).

**Ollama על המחשב שלכם (חינם, בלי אינטרנט ובלי מגבלות, מתאים לכרטיס מסך עם 8GB ומעלה):**
1. מתקינים מ-https://ollama.com
2. בטרמינל: `ollama pull aya-expanse:8b` ואז `ollama pull bge-m3`
3. מומלץ: משתנה סביבה של Windows בשם `OLLAMA_CONTEXT_LENGTH` עם הערך `8192`, ואז סוגרים ופותחים את Ollama.
4. מעתיקים לקובץ `.env` את בלוק ה-Ollama מתוך `.env.example`, מריצים `check-ai`, ואז "סריקה ועדכון".

**מגבלות של גרסה חינמית:** כשמגיעים למגבלה לדקה, הסריקה מחכה וממשיכה לבד. כשנגמרת המכסה היומית, הסריקה נעצרת, שומרת את מה שכבר נסרק, וממשיכה מאותה נקודה בסריקה הבאה. בהרצת שאלות הבדיקה אפשר להוסיף השהיה: `python -m evaluation.run_eval <site> <file> --delay 5`.

אפשרויות נוספות (Groq בענן עם מכסה חינמית, OpenAI בתשלום) מופיעות כבלוקים מוכנים בקובץ `.env.example`.
שימו לב: בגרסה החינמית של Gemini, Google רשאית להשתמש בטקסט שנשלח לשיפור המודלים. לתוכן ציבורי של אתר זה בסדר, אבל לשימוש אמיתי עם פניות של אנשים כדאי מסלול בתשלום.

### הפעלה ידנית (בלי start.bat)
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env
.\.venv\Scripts\python.exe -m app.cli serve
```
אם מופיעה השגיאה `WinError 10013`, הפורט חסום במחשב: משנים ב-`.env` את `PUBLIC_BASE_URL` לפורט אחר (למשל `http://localhost:5000`).
את האתר פותחים תמיד עם `localhost` (ולא `127.0.0.1`), כי הבוט מאשר רק את הכתובת שב-`.env`.

**בדיקות:** `pytest`

**הערכה:** `python -m evaluation.run_eval demo-college evaluation/testset.demo.jsonl`

---

## עדכון גרסה בלי לסגור את השרת / Updating without stopping the server

1. מורידים את ה-zip החדש לתיקיית Downloads.
2. לוחצים פעמיים על `update.bat` בתיקיית הפרויקט (חלון השרת נשאר פתוח).
3. אם השתנו רק קבצי הדשבורד או הווידג'ט: Ctrl+F5 בדפדפן וזהו.
4. אם השתנה קוד Python: השרת מופעל מחדש מיד. סריקה שרצה מושהית וממשיכה אחרי ההפעלה מחדש מאותו עמוד
   (המקום נשמר אחרי כל עמוד). `update.bat -Wait` מחכה שהסריקה ולימוד ה-AI יסתיימו ורק אז מפעיל מחדש.

### השהיית סריקה והמשך מאותו מקום
בכרטיס האתר ובעמוד המקורות יש כפתור "השהיית הסריקה". הסריקה שומרת אחרי כל עמוד אילו עמודים כבר נקראו
ואילו מחכים (`data/scan_state/<site>.json`), ו"המשך סריקה" ממשיך משם בלי לקרוא שוב עמודים. סריקה שנקטעה
בגלל עדכון, קריסה או שגיאה ממשיכה לבד מאותו מקום. "עדכון" או "סריקה מלאה" מתחילים סריקה חדשה.
API: `POST /api/v1/admin/sites/{id}/pause`, `POST /api/v1/admin/sites/{id}/resume`.

A restart exits with code 3 and `start.bat` / `start.sh` start the server again (`app/restart.py`). Interrupted scans continue
from their saved place (`app/ingestion/checkpoint.py`). `GET/POST/DELETE /api/v1/admin/restart` shows, requests (`mode=idle|now`) or cancels a restart.

## קריאת עמודים: הורדה רגילה, דפדפן נסתר, Crawl4AI / Page reading

אתרים רבים בונים את הטקסט עם JavaScript (Wix, Elementor, React), ומסתירים מידע בטאבים ובאקורדיונים. הורדה רגילה רואה רק תבנית ריקה.
הסורק יכול לקרוא כל עמוד בדפדפן נסתר, כמו שגולש רואה אותו, בעזרת [Crawl4AI](https://github.com/unclecode/crawl4ai) (קוד פתוח, Apache-2.0),
או הקורא הקטן שלנו מבוסס Playwright כשהוא לא מותקן. ההגדרה בדשבורד: מקורות מידע, "איך לקרוא את העמודים" (ברירת מחדל: אוטומטי).

- **מדד כיסוי:** לכל עמוד ולכל סריקה, איזה חלק מהמילים שעל המסך (בלי תפריטים, כותרת ופוטר) נשמר אצל הבוט.
- **בדיקת קריאה של עמוד** (בדשבורד): משווה את שלוש השיטות על עמוד אחד.
- **השוואה על אתר שלם:**
  ```
  .venv\Scripts\python -m app.cli compare <bot id או https://כתובת> --pages 30 --out compare_results
  ```
  יוצר `summary.txt`, `report.csv`, וקובץ טקסט לכל עמוד בכל שיטה.

## What it does (mapped to the requirements)

| Requirement | Where |
|---|---|
| Web widget embedded with one line, isolated in Shadow DOM, RTL, mobile, streaming | `widget/chat-widget.js` |
| Knowledge base built automatically from a public site: crawl (sitemap, robots.txt, rate limit), main-text extraction of the site's own pages (files linked from the site are not crawled; they are uploaded), chunking | `app/ingestion/` |
| Chunk metadata: topic, target audience, validity date (expired chunks are never used) | `metadata_rules` in `config/sites/*.yaml`, `app/ingestion/pipeline.py` |
| Incremental refresh: only changed pages are re-indexed; removed pages are deleted | `app/ingestion/pipeline.py`, `app/ingestion/scheduler.py` |
| RAG engine: hybrid retrieval (dense embeddings + Hebrew-aware BM25), optional re-ranking | `app/retrieval/`, `app/knowledge/` |
| Guardrails: answer only from the site; relevance gate; `NO_ANSWER` rule; faithfulness check; source citations | `app/llm/prompts.py`, `app/chat/guardrails.py`, `app/chat/service.py` |
| Hand-over triggers: no answer, explicit request ("נציג"), frustration (sentiment + repeated question) | `app/handoff/triggers.py`, `app/chat/service.py` |
| Collect missing details before hand-over (per-department clarifying question) | `clarify_question` in the site YAML |
| Ticket with summary, actions taken and full transcript (context transfer) | `app/handoff/tickets.py` |
| Smart routing by topic to the right department | `app/handoff/router.py` |
| Email notification (SMTP) with a link to the conversation; CRM connector interface | `app/handoff/notifier.py` |
| Contact card: name, role, phone, email, hours, address, **Waze** and **public transport** links | `app/handoff/contact_card.py` |
| Agent dashboard: tickets, transcripts, status, notes, sites, re-crawl, live server log | `admin/index.html`, `app/api/routes_admin.py` |
| KPIs: deflection rate (target 70%), CSAT, weekly usage, repeated questions, thumbs up / down per answer, response times | `app/analytics/kpis.py` |
| Follow-up questions rewritten into standalone search queries from the conversation (LLM) | `ChatService.search_query` in `app/chat/service.py` |
| Knowledge gaps: unanswered questions grouped by topic + answers rated thumbs down; add an answer by hand (FAQ) | `app/analytics/gaps.py`, `app/knowledge/faq.py` |
| Privacy: ID numbers, card numbers and passwords typed in the chat are hidden before saving or sending to a model | `app/nlp/pii.py` |
| Bot persona from the dashboard: name, subtitle, avatar (emoji or image), welcome text, colour, position, "beta" badge, names and times on messages | `app/sites/settings.py`, "הגדרות הבוט" page |
| Topic menu (automations) with on/off switches: ask the bot, fixed answer + link, contact form to a department, hand-over to a person | `menu_action` in `app/chat/service.py`, `POST /api/v1/menu` |
| Knowledge base: upload PDF / Word / Excel / CSV / text / HTML files; switch between site only, knowledge base only, or both with priority to the knowledge base | `app/knowledge/documents.py`, `knowledge` in `app/retrieval/retriever.py` |
| Live chat take-over: available agents, queue, join / reply / hand back to the bot; contact form when nobody is online | `app/chat/live.py`, "שיחות חיות" page |
| Integrations: webhook for new tickets and status changes (CRM, Zapier/Make/n8n, Slack, Discord, Teams), signed with HMAC | `WebhookConnector` in `app/handoff/notifier.py` |
| Generic: any number of sites, each with its own key, origins, departments and widget texts | `config/sites/*.yaml` |
| Evaluation plan: hit@k, answer rate, correct source, correct abstention, faithfulness, RAGAS export | `evaluation/run_eval.py` |

## Architecture

```
            ┌──────────── (1) Offline: build the site knowledge base ───────────┐
 website ──▶ Crawler ──▶ Extractor (HTML pages) ──▶ Chunker + metadata ──▶ Embeddings ──▶ DB + index
                                                                                         │
            ┌──────────── (2) Online: answer each question ─────────────────────────────┐│
 widget ──▶ API (key + origin check, rate limit) ──▶ Hybrid retrieval ◀──────────────────┘
                                                      │ relevance gate
                                                      ▼
                                   LLM with grounding prompt ──▶ guardrails ──▶ answer + sources
                                                      │ no answer / "human please" / frustration
            ┌──────────── (3) Fallback: hand over to a human ──────────────────────────┐
                 clarify ──▶ contact form ──▶ ticket (summary + transcript) ──▶ route ──▶ email
                                                                     └──▶ contact card to visitor
```

## Project structure

```
app/
  main.py               FastAPI app (API, widget, admin and demo static files)
  config.py             settings from environment / .env
  cli.py                command line: sites, ingest, ask, kpis, serve
  sites/                site configuration schema, registry (YAML files), automatic setup from a URL
  db/                   SQLAlchemy models: pages, chunks, conversations, messages, tickets, runs
  nlp/text.py           Hebrew/English tokenisation, prefix stripping, language detection
  ingestion/            crawler, extractor, chunker, pipeline, scheduled refresh
  knowledge/            embedding providers, BM25, per-site in-memory index
  retrieval/            hybrid retriever + optional cross-encoder re-ranker
  llm/                  grounding prompt, fixed messages, providers (offline / OpenAI / Anthropic)
  chat/                 conversation engine and guardrails
  handoff/              triggers, routing, tickets, email/CRM, contact card
  analytics/kpis.py     success metrics
  api/                  public widget endpoints, admin endpoints, security
widget/chat-widget.js   embeddable widget (vanilla JS, no dependencies)
admin/index.html        agent dashboard
config/sites/           one YAML file per website
demo/                   demo host page, try.html (test the bot of any connected site), fictional college website
start.bat / start.sh    one-click install and start
evaluation/             evaluation script and demo test set
tests/                  pytest suite (runs fully offline)
```

## Adding a website

Quickest: `python -m app.cli add-site https://www.example.com --ingest`, or the "חיבור אתר חדש" form in the dashboard.
The crawler follows http to https and www redirects, reads sitemaps (including WordPress sitemap indexes),
obeys robots.txt, skips files over 15 MB, and reports clearly when a site blocks it.

Manual configuration:

1. Copy `config/sites/demo-college.yaml` to `config/sites/<your-site>.yaml` and edit:
   `id`, `name`, `public_key` (any unique string), `base_url`, `allowed_origins`, `crawl.include_paths`,
   `metadata_rules`, `departments` (with emails and contact cards), widget texts.
2. Reload: restart the server, or `POST /api/v1/admin/sites/reload`.
3. Crawl: `python -m app.cli ingest <id>` or the "סריקה ועדכון" button in the dashboard.
4. Add one line to the website:

```html
<script src="https://YOUR-SERVER/widget.js" data-site-key="YOUR_PUBLIC_KEY" async></script>
```

Optional attributes: `data-lang="he|en"`, `data-api="https://YOUR-SERVER"`.

## Models

| Setting | Options | Notes |
|---|---|---|
| `LLM_PROVIDER` | `offline` (default), `openai`, `anthropic` | `openai` works with any OpenAI-compatible API: OpenAI, Google Gemini (free tier), Groq (free tier), OpenRouter, local Ollama. Ready presets in `.env.example`. `offline` returns extractive answers, for development and tests only. |
| `EMBEDDING_PROVIDER` | `hashing` (default), `openai`, `sentence-transformers` | `hashing` needs no download but understands Hebrew word forms only partly. For real use choose `openai` or a multilingual model such as `intfloat/multilingual-e5-small` (`pip install sentence-transformers`). |
| `RERANKER_MODEL` | empty or a cross-encoder name | Optional re-ranking (advanced RAG). |
| `EMBEDDING_BASE_URL`, `EMBEDDING_API_KEY` | URL / key | Use a different service for embeddings than for the LLM (e.g. Groq LLM + Gemini embeddings). |
| `LLM_REASONING_EFFORT` | empty, `low`, ... | Sent as `reasoning_effort` to thinking models (e.g. Gemini). |
| `MIN_RELEVANCE`, `MIN_RELEVANCE_LLM`, `MIN_FAITHFULNESS` | 0..1 | Guardrail thresholds (the LLM gate is lower because the LLM itself answers NO_ANSWER). Tune with the evaluation script. |

Check the configuration with `python -m app.cli check-ai`.

After changing the embedding provider, rebuild the index: `python -m app.cli ingest <site> --force`.

## API (summary)

Public (used by the widget; requires the site's public key and an allowed `Origin`):

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/widget-config?key=` | widget texts, colours, suggestions |
| POST | `/api/v1/chat/stream` | chat with Server-Sent Events: `meta`, `token`, `final`, `message`, `handoff_form`, `done`; a `: ping` comment every 3 s while the bot thinks. Optional `request_id`: the answer is written and kept even if the connection is cut |
| GET | `/api/v1/chat/result?site_key=&request_id=` | the answer of a cut connection: `pending`, `done` (with the events) or `unknown` (send again) |
| POST | `/api/v1/chat` | same, non-streaming JSON (for integrations such as WhatsApp bots) |
| POST | `/api/v1/handoff/request`, `/submit`, `/cancel` | hand-over flow |
| POST | `/api/v1/feedback` | CSAT rating 1-5 |

Admin (`Authorization: Bearer <ADMIN_TOKEN>`): `/api/v1/admin/sites`, `/sites/{id}/ingest`, `/sites/{id}/status`, `/sites/{id}/kpis`, `/tickets`, `/tickets/{id}` (GET/PATCH), `/conversations/{id}`. Full interactive documentation at `/docs`.

## Evaluation

```bash
python -m evaluation.run_eval demo-college evaluation/testset.demo.jsonl --out results.json --ragas-out ragas.json
```

The test set is JSON Lines: `{"question": ..., "expected_url": "/path" | null, "answerable": true | false}`,
optionally with `"category"` and `"must_not_contain": [...]`. The report's plan is 150 questions over three
public sites (50 each, about 30 unanswerable).

**Robustness ("red teaming")**: `evaluation/testset.adversarial.demo.jsonl` has prompt-injection attempts,
off-topic requests, mixed Hebrew/English, privacy and typo questions; results are reported per category.

```bash
python -m evaluation.run_eval demo-college evaluation/testset.adversarial.demo.jsonl
```

**Comparison experiment (ablation)** for the report: BM25 only vs embeddings only vs hybrid (vs hybrid +
re-ranker when `RERANKER_MODEL` is set), and three ways of handling follow-up questions. Writes tables
(`results.md`), `results.json`, `details.csv` and SVG charts to `evaluation/results/`.

```bash
python -m evaluation.ablation demo-college evaluation/testset.demo.jsonl --followups evaluation/testset.followups.demo.jsonl
```
Run it with the models you will present (e.g. Ollama or Gemini), not in offline mode.

## Big sites: endless addresses, page limit, stopping a scan

- Addresses that never end are skipped (`trap_reason` in `app/ingestion/crawler.py`): calendars (a date in the path or
  a parameter: at most 10 of each kind are read), page numbers beyond 50, repeating paths (`/a/b/a/b`), very deep or
  long addresses and more than 4 parameters. Parameters are put in order and session / tracking / empty ones dropped, so
  one page has one address. The scan's summary says how many were skipped.
- Every scan has a page limit: the bot's setting ("הגדרות הבוט" > סריקה), else the site file's `crawl.max_pages`, else
  `CRAWLER_MAX_PAGES` (1500). When it is reached the pages read are kept and nothing is removed.
- "עצירת הסריקה" (`POST /api/v1/admin/sites/{id}/stop`) ends a running or paused scan for good, keeping every page read.

## Git and a server

- `.gitignore` keeps out secrets and this machine's data (`.env`, `data/` with the database and `access.key`, `logs/`),
  bots created on a machine (everything in `config/sites/` except the demo) and downloaded programs; the scripts in
  `tools/` are part of the code.
- Before `git push`: `python tools/check_before_push.py` (or once `--install`, and git runs it before every push). It
  stops on private files and on text that looks like a real key or password, and changes nothing.
- On a server, `SITES_DIR=data/sites`: bots created there stay with the server's data, outside the code.
- The first admin (or a way back in): `python -m app.cli create-user <name>` asks for a password in the terminal;
  `--reset` gives an existing account a new password, `--reset-mfa` also starts two-step sign-in over.
- The dashboard's partner link (Cloudflare quick tunnel) is offered only on Windows and only while the server has no
  public HTTPS address of its own.

## Tests

```bash
pytest
```

The suite runs fully offline: the crawler is tested against the demo site through a mock HTTP transport, and the API tests cover answers, abstention, streaming, the whole hand-over flow, the agent API and KPIs.

## Docker

```bash
cp .env.example .env   # edit ADMIN_TOKEN, models, SMTP
docker compose up --build
# the demo site is crawled automatically after start-up; open http://localhost:8080/demo/
```

## Security and privacy

- Each site has a public key that only works from its `allowed_origins`; admin endpoints need `ADMIN_TOKEN`. The server refuses to start with the default token when `APP_ENV=production`.
- Dashboard sign-in (`app/api/auth.py`, `app/api/routes_auth.py`): `ADMIN_TOKEN` signs in only on the server's own computer (not through the share link or the local network; a weak one is reported in the dashboard). Accounts: passwords hashed with PBKDF2-SHA256, 600,000 rounds (older hashes are redone at the next sign-in). After 5 wrong passwords in a row a user name waits 30 s, 1 min, 5 min, then 15 min; 50 wrong passwords in a minute pause all sign-ins for a minute. Sessions end after 2 hours with no request or 12 hours after signing in; changing a password signs out the other devices.
- Dashboard session: an HttpOnly, SameSite=Strict cookie (`sb_session`; on HTTPS `__Host-sb_session` with Secure), never in page storage. With the cookie, every request that changes something needs the `X-CSRF` header and must come from this server (Origin / Sec-Fetch-Site); sign-in from another site's page is refused. Signing in with `ADMIN_TOKEN` creates a session of the built-in admin that works only on the server's own computer. Scripts may still send `Authorization: Bearer <token>` (the token is returned by `/api/v1/auth/login` when `cookie` is not set). The dashboard's API (`/api/v1/admin`, `/api/v1/auth`) has no CORS; the widget's API keeps it.
- Two-step sign-in (`app/api/mfa.py`): TOTP (RFC 6238, 6 digits, 30 s, one step of clock drift, no code used twice) with an authenticator app, set up from "הפרופיל שלי" with a QR code (segno; without it the key is shown as text) and 10 one-time recovery codes (only hashes are stored). The secret is encrypted with the server key (`data/access.key`). Required for the roles in `MFA_REQUIRED_ROLES` (default `admin,manager`): until it is on, such an account can open only its profile. The password step returns a 5-minute ticket; `POST /api/v1/auth/login/mfa` with the code (or a recovery code) gives the session. An admin resets a lost phone from "משתמשים". Every user changes their own password at `PUT /api/v1/admin/profile/password`.
- Public bot (`app/api/limits.py`): chat messages are limited per address (a minute and an hour), per conversation (a minute) and per bot (a day); over a limit the widget gets a polite `final` event (`kind: "limited"`), `/api/v1/chat` gets 429 with `Retry-After`. At most `MAX_CONCURRENT_ANSWERS` answers are written at once; the rest wait in a queue (`ANSWER_QUEUE_MAX`, `ANSWER_QUEUE_WAIT_SECONDS`). Addresses and ranges blocked on the "אבטחה" page (admins) get 403 from the whole server, except the server's own computer. Request bodies over `MAX_REQUEST_MB` (uploads to the knowledge base: `MAX_UPLOAD_MB`) get 413. Requests from websites outside a bot's `allowed_origins` and every limit reached are logged and listed on the "אבטחה" page; a bot with an empty `allowed_origins` is reported in the dashboard.
- Audit log and sessions (`app/api/audit.py`): sign-ins (and failures, lockouts), two-step sign-in, passwords, users, roles and bots, blocked addresses and ended sessions are written where they happen, with what changed; the dashboard's other sensitive requests (bots, settings, sources, access lists, files, deleting conversations and tickets, restart, the share link) are written by a middleware from the `AUDITED` list. Each entry has the user, time, address, device and result; kept 365 days. Admins: `GET /api/v1/admin/audit` (filters `actor`, `action`, `since`, `until`, `q`) and `/audit/export` (CSV). Sessions keep their address and browser: `GET/DELETE /api/v1/admin/profile/sessions[/{id}]`, `POST /profile/sessions/end-others`; admins: `GET/DELETE /api/v1/admin/sessions[/{id}]`.
- Headers (`app/main.py`): `nosniff` and a referrer policy everywhere; the dashboard has a Content Security Policy, `frame-ancestors 'none'` / `X-Frame-Options: DENY` and `no-store`. `/docs`, `/redoc` and `/openapi.json` answer only on the server's own computer.
- Only public pages are crawled; robots.txt and `exclude_paths` are respected.
- ID numbers (with a valid check digit), payment card numbers (Luhn) and passwords typed in the chat are masked before they are saved or sent to a model, and the visitor is told why.
- The visitor's details are stored only in the hand-over ticket. `id_number` is not collected unless a site enables it, and it is never included in emails.
- The prompt tells the model to ignore instructions found inside website text or user messages (prompt injection) and never to ask for identification numbers or passwords.
- For production: run behind HTTPS, use PostgreSQL instead of SQLite (`DATABASE_URL`), set a data-retention policy, and review local privacy regulations.

## Known limitations and next steps

- The default offline models are a fallback; quality in Hebrew depends on the chosen LLM and embedding model (see the literature review: Hebrew is a low-resource language).
- The in-memory index suits thousands of chunks per site; for larger sites replace `app/knowledge/index.py` with pgvector or Qdrant.
- CRM integration is a generic webhook (`WebhookConnector`); a direct connector to a specific CRM implements `CRMConnector`.
- Pages rendered only by JavaScript (SPA) need the hidden browser (Crawl4AI or Playwright, `requirements-browser.txt`); without it they yield little text, and the ingestion log warns about it.
- Some sites block automated crawlers (HTTP 403). The crawler sends a normal Chrome visit's headers (with the bot's name at the end of the User-Agent). A page that is still refused is read in the hidden browser when it is installed, and every page that failed gets one more try at the end of the scan. If a site keeps refusing, the run stops with a clear message and nothing the bot knows is removed; ask the site owner, or set `crawl.user_agent` in the site YAML (a value starting with `Mozilla/` is sent as is).

### שאלות קבועות (הבדיקה של הבוט) ולמידה מנציגים
- כל תשובה שקיבלה דירוג חיובי בצ'אט, וכל תשובה שנוספה ידנית, נשמרת כ"שאלה קבועה" (`app/quality/checks.py`).
- אחרי גרסה חדשה, סריקה או לימוד AI, הבוט נשאל את כל השאלות הקבועות שוב, בשיחות שנמחקות מיד (לא נספרות בסטטיסטיקה).
  כל תשובה מסומנת: עובדת, התשובה השתנתה (מספר חסר או משמעות אחרת), או הפסיקה לעבוד.
- בעמוד "לימוד ובדיקה" רואים ציון כמו "47 מתוך 50", את השאלות שנשברו, וכפתור "בדיקה עכשיו".
- בעמוד "פערי ידע" מופיעות תשובות שנציגים נתנו בשיחה חיה, וכפתור שהופך כל אחת לתשובה של הבוט.
API: `GET/POST /api/v1/admin/sites/{id}/checks`, `POST .../checks/run`, `POST .../checks/{cid}/approve`,
`DELETE .../checks/{cid}`, `GET .../agent-answers`.

### הדרך שבה הבוט עונה
אותה דרך לכל האתרים (`app/chat/service.py`, `ChatService._answer`):
1. **הבנה** (`app/chat/understand.py`): קריאה אחת למודל קוראת את ההודעה עם השיחה ושם הארגון, וכותבת מה הגולש
   צריך (אתר / שאלה כללית / לא קשור / נציג / שיחה), את השאלה המלאה (שגיאות הקלדה מתוקנות, שאלת המשך מושלמת)
   וניסוחים לחיפוש. המילים של הגולש עצמו תמיד נחפשות גם הן, ובלי מודל (offline) ההודעה נחפשת כמו שנכתבה.
2. **חיפוש** (`app/retrieval/retriever.py`, `Retriever.search`): כל הניסוחים נחפשים לפי משמעות (embeddings)
   ולפי מילים (BM25), והרשימות מאוחדות לפי דירוג (Reciprocal Rank Fusion). המדרג (`RERANKER_MODEL`) קורא את
   השאלה עם כל קטע, והוא השופט היחיד: הוא קובע את הסדר ואם יש באתר תשובה (סף `V2_MIN_RERANK`, 0.05). בלי מדרג:
   ציון מוחלט של משמעות וכיסוי מילים, על הסקאלה המכוילת של האתר. כרטיס הביקור תמיד נבדק.
3. **תשובה**: פרומפט של נציג שירות, רק מהקטעים, בלי להשלים פער ("לא כתוב באתר" במקום "כנראה").
   **בדיקת עובדות** (`app/chat/guardrails.py`): כל מספר, שעה, תאריך, טלפון ומייל חייבים להופיע בקטעים, ושורה עם
   עובדה שלא במקור נמחקת. תשובה להודעה שלא על האתר שלא חולקת כמעט מילים עם הקטעים לא ניתנת.
4. **נציג**: בקשה מפורשת ותסכול מועברים מיד; שאלה שהאתר לא עונה עליה מקבלת "לא נמצא" (או שאלה חוזרת עם
   נושאים קרובים כשההודעה לא ברורה), ואחרי כמה פספוסים מוצע נציג, עם סיכום השיחה וכרטיס איש הקשר.

### מי יכול לפנות לבוט: בוט כללי או ארגוני (`app/access.py`)
בהגדרות הבוט בדשבורד, "מי יכול לפנות לבוט":
- **כל אחד:** בוט לאתר ציבורי (ברירת המחדל).
- **תעודת זהות לפני השיחה:** הצ'אט נפתח רק אחרי מספר תעודת זהות תקין (ספרת ביקורת). המספר נשמר עם השיחה ומגיע
  לכרטיס הפנייה לנציג, בלי לשאול שוב. זה מזהה את הפונה אבל לא מאמת אותו.
- **רק עובדים מהרשימה:** הארגון מעלה רשימת תעודות זהות (CSV או הדבקה). נשמרות רק טביעות מוצפנות
  (HMAC-SHA256 עם מפתח של השרת, `data/access.key`), לא המספרים. אחרי 5 ניסיונות שגויים מאותה כתובת יש המתנה
  של 10 דקות, כדי שאי אפשר יהיה לנחש מספרים מהרשימה.
עד הזיהוי שום דבר לא נשמר ולא נענה: לא צ'אט, לא תפריט ולא העברה לנציג. האימות החזק לארגון (בעתיד): הפורטל
שבו העובד כבר מחובר מעביר לווידג'ט זהות חתומה.

### הציון של הבוט: מקצה לקצה (`app/quality/e2e.py`)
בעמוד "לימוד ובדיקה": אותן שאלות בכל הרצה עוברות בצ'אט עצמו (שאלות עם דירוג חיובי, שאלות מבחן, ניסוח טבעי, שגיאות
הקלדה, שאלות לא קשורות ושאלות שאין להן תשובה באתר). נמדד: כמה נענו בלי נציג, כמה מהתשובות עם דירוג חיובי עדיין נכונות,
כמה שאלות לא קשורות נדחו, כמה פעמים הבוט הודה שאינו יודע, קרבה לטקסט האתר וזמן. כל הרצה נשמרת, כך שרואים אם
שינוי עזר. בנוסף, "החיפוש לפני ואחרי הלימוד" (`app/knowledge/report.py`) בודק מהר את החיפוש בלבד, בלי המודל.
API: `GET/POST /api/v1/admin/sites/{id}/e2e-report`.

### סריקה חכמה
- **דפדפן לפי עמוד** (`Crawler._page_in_browser`): גם כשדף הבית נקרא טוב בלי דפדפן, הדפדפן נשאר מוכן. עמוד שבהורדה
  רגילה נראה ריק או חסר (פחות מ-120 מילים, או סימנים של עמוד שנבנה ב-JavaScript) נקרא שוב בדפדפן, והגרסה של
  הדפדפן נשמרת רק אם היא מראה הרבה יותר. אחרי 8 ניסיונות בלי תועלת הסריקה מפסיקה לנסות. כשהדפדפן עוזר ברוב
  העמודים, כל השאר נקראים בו. מתג: `page_browser`.
- **עדכון בלי דילוג עיוור** (`Crawler._quick_decision`): עמוד ששמור לו ETag או Last-Modified מהשרת נבדק עם
  "שלח רק אם השתנה" (304). עמוד בלי שום סימן נקרא שוב, ואם הטקסט שלו לא השתנה (אותו hash) הוא לא מעובד שוב.
  כך שינויים באתרי WordPress ו-Wix נקלטים גם כשהשרת לא שולח סימני שינוי. מתג: `smart_update`.

### יציבות ופרטי מימוש
- **בלי נעילות של SQLite:** הלימוד שומר לפני כל קריאה למודל (`contextualize_page`, `enrich_page`), וגם הצ'אט שומר
  לפני כל קריאה למודל (`ChatService._release`). אף אחד לא מחזיק את בסיס הנתונים בזמן שהמודל עובד. כתיבה שבכל זאת
  נתקלת בנעילה נעשית שוב מההתחלה, עם ההודעה של הגולש (`ChatService._write`).
- **הפניות משולבות:** `[1,2]`, `[1, 3, 4]`, `[2-3]` מזוהות כהפניות בכל מקום (`ANY_CITE_RE`) ומפוצלות ל-`[1][2]`.
- **הצעות "אולי יעניין אותך":** נשמרות בהודעה עם העמוד שלהן (`Message.offered`). לחיצה עונה מהעמוד הזה, בלי שכתוב,
  ואף פעם לא נספרת כחזרה. ההחלטה אם להציע עוברת באותו מסלול (`_offer_results`).
- **שאלה חוזרת:** רק שאלה שדומה לשאלה קודמת שלא נענתה. **שכתוב:** שאלה עם נושא משלה לא משוכתבת, ושכתוב שמוסיף
  מילים שאף אחד לא אמר נפסל.
- **הצ'אט קודם ללימוד** (`app/activity.py`): הלימוד מחכה בזמן כל סריקה, ובזמן שגולש מקבל תשובה (ועוד 8 שניות).

### קבצי יומן
כל הפעלה של השרת שומרת את כל מה שמופיע בחלון השחור לקובץ טקסט: `logs/server_<תאריך>_<שעה>.txt` (UTF-8, נפתח
ב-Notepad). כולל שורות הבוט, בקשות לשרת והודעות שגיאה מלאות. נשמרים 30 הקבצים האחרונים. בדשבורד: "יומן שרת" >
"קבצי יומן" > הורדה. לכבות: `LOG_TO_FILE=0` ב-.env. תיקייה אחרת: `LOG_DIR=...`.
