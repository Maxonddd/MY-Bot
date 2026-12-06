"""Command line tools.

  python -m app.cli serve                      run the web server (port taken from PUBLIC_BASE_URL)
  python -m app.cli add-site <url> [--name N]  connect a new website (creates <SITES_DIR>/<id>.yaml)
  python -m app.cli sites                      list configured sites
  python -m app.cli ingest <site_id>           crawl and index a site (add --force to rebuild everything)
  python -m app.cli ask <site_id> "..."        ask a question from the terminal
  python -m app.cli kpis <site_id>             print KPIs
  python -m app.cli check-ai                   test the AI configuration in .env (LLM + embeddings)
  python -m app.cli create-user <name>         a dashboard account from the server's own terminal (default: an
                                               admin); asks for the password. --reset: a new password (and with
                                               --reset-mfa a new two-step setup) for an account that exists
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from urllib.parse import urlparse

from app.db.session import get_session, init_db
from app.sites.registry import get_registry


def _site(site_id: str):
    site = get_registry().get(site_id)
    if site is None:
        sys.exit(f"unknown site '{site_id}'. Known: {', '.join(s.id for s in get_registry().all())}")
    return site


def check_ai() -> None:
    """Sends one tiny request to the configured LLM and embedding services and reports the result."""
    from app.config import get_settings
    from app.knowledge.embeddings import get_embedder
    from app.llm.prompts import GenerationRequest, Passage
    from app.llm.providers import get_llm

    s = get_settings()
    print(f"LLM_PROVIDER={s.llm_provider}  EMBEDDING_PROVIDER={s.embedding_provider}")
    ok = True
    from app.llm.providers import FallbackProvider, get_backup_llm

    req = GenerationRequest(question="כמה שנים לומדים?", language="he", site_name="בדיקה",
                            passages=[Passage(1, "תואר", "https://example.com", "התואר נמשך ארבע שנים.")])
    try:
        llm = get_llm()
        main = llm.primary if isinstance(llm, FallbackProvider) else llm
    except Exception as exc:  # noqa: BLE001
        main = None
        ok = False
        print(f"[FAIL] LLM: {exc}")
    checks = [("LLM", main)] if main else []
    try:
        backup = get_backup_llm()
        if backup:
            checks.append(("Backup LLM", backup))
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] Backup LLM: {exc}")
    main_ok = False
    for label, provider in checks:
        try:
            async def run(p=provider) -> str:
                return "".join([t async for t in p.stream(req)])

            answer = asyncio.run(run())
            print(f"[OK]   {label} ({provider.name}) answered: {answer[:200]}")
            main_ok = main_ok or label == "LLM"
        except Exception as exc:  # noqa: BLE001
            print(f"[FAIL] {label}: {exc}")
            if label == "LLM" and len(checks) == 1:
                ok = False
    if checks and not main_ok and len(checks) > 1:
        print("       The main LLM failed now; while it does, the bot answers with the backup LLM.")
    try:
        emb = get_embedder()
        v = emb.embed_documents(["שלום עולם", "hello world"])
        print(f"[OK]   Embeddings ({emb.name}): {v.shape[0]} vectors of size {v.shape[1]}")
    except Exception as exc:  # noqa: BLE001
        ok = False
        print(f"[FAIL] Embeddings: {exc}")
    if ok and s.embedding_provider != "hashing":
        print("If you changed the embedding provider, re-scan each site (dashboard: 'סריקה ועדכון').")


def create_user(username: str, role: str = "admin", display_name: str = "", reset: bool = False,
                reset_mfa: bool = False, password_stdin: bool = False) -> int:
    """The first admin of a new server, or a way back in (a forgotten password, a lost phone), from the server's
    terminal: no browser and no ADMIN_TOKEN needed. Written to the audit log as done from the terminal."""
    import getpass

    from sqlalchemy import delete, select

    from app.api import auth
    from app.api.audit import record
    from app.db.models import User, UserSession

    username = username.strip().lower()
    if not __import__("re").fullmatch(r"[a-z0-9._\-]{2,64}", username):
        print("שם משתמש באנגלית: אותיות, ספרות, נקודה, מקף או קו תחתון (2 עד 64 תווים)", file=sys.stderr)
        return 2
    if role not in auth.ROLES:
        print(f"תפקיד לא מוכר: {role}. אפשר: {', '.join(auth.ROLES)}", file=sys.stderr)
        return 2
    with get_session() as s:
        u = s.scalars(select(User).where(User.username == username)).first()
    if u is not None and not reset:
        print(f"המשתמש {username} כבר קיים. כדי לתת לו סיסמה חדשה: --reset", file=sys.stderr)
        return 1
    if u is None and reset:
        print(f"המשתמש {username} לא קיים", file=sys.stderr)
        return 1
    if password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        if not sys.stdin.isatty():
            print("אין מסוף להקלדת סיסמה. השתמשו ב---password-stdin", file=sys.stderr)
            return 2
        password = getpass.getpass("סיסמה: ")
        if getpass.getpass("שוב את הסיסמה: ") != password:
            print("הסיסמאות לא זהות", file=sys.stderr)
            return 1
    problem = auth.password_problem(password)
    if problem:
        print(problem, file=sys.stderr)
        return 1
    with get_session() as s:
        if u is None:
            u = User(username=username, display_name=display_name.strip() or username,
                     password_hash=auth.hash_password(password), role=role, bots=[])
            s.add(u)
            action, detail = "user_created", f"תפקיד: {auth.ROLE_NAMES[role]}; מהמסוף של השרת"
        else:
            u = s.get(User, u.id)
            u.password_hash, u.active = auth.hash_password(password), True
            if reset_mfa:
                u.totp_secret = u.totp_pending = None
                u.totp_enabled, u.totp_last_step, u.recovery_codes = False, None, None
            s.execute(delete(UserSession).where(UserSession.user_id == u.id))
            action, detail = "password_reset", "מהמסוף של השרת" + ("; גם האימות הדו-שלבי אופס" if reset_mfa else "")
        s.commit()
        role_name = auth.ROLE_NAMES.get(u.role, u.role)
    record(action, actor="terminal", target=username, detail=detail)
    if reset_mfa:
        record("mfa_reset", actor="terminal", target=username, detail="מהמסוף של השרת")
    from app.api import mfa

    print(f"{'נוצר' if action == 'user_created' else 'עודכן'}: {username} ({role_name}).")
    if mfa.is_required(u.role):
        print("בכניסה הראשונה ללוח הבקרה תתבקשו להגדיר אימות דו-שלבי (אפליקציית אימות בטלפון).")
    return 0


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="chatbot")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sites")
    ing = sub.add_parser("ingest")
    ing.add_argument("site_id")
    ing.add_argument("--force", action="store_true")
    ask = sub.add_parser("ask")
    ask.add_argument("site_id")
    ask.add_argument("question")
    k = sub.add_parser("kpis")
    k.add_argument("site_id")
    k.add_argument("--days", type=int, default=30)
    srv = sub.add_parser("serve")
    srv.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to accept connections from other machines")
    srv.add_argument("--port", type=int, default=None, help="default: the port in PUBLIC_BASE_URL")
    srv.add_argument("--open", action="store_true", help="open the demo page in the browser once the server is up")
    srv.add_argument("--no-open", action="store_true", help="do not open the browser (used after a restart for a new version)")
    sub.add_parser("check-ai")
    cu = sub.add_parser("create-user", help="a dashboard account from the server's terminal (default: an admin)")
    cu.add_argument("username")
    cu.add_argument("--role", default="admin", help="admin | manager | agent (default: admin)")
    cu.add_argument("--name", default="", help="the name shown in the dashboard")
    cu.add_argument("--reset", action="store_true", help="the account exists: give it a new password and sign it out")
    cu.add_argument("--reset-mfa", action="store_true", help="with --reset: two-step sign-in is set up again")
    cu.add_argument("--password-stdin", action="store_true", help="read the password from standard input (scripts)")
    cmp_ = sub.add_parser("compare", help="compare page-reading methods on a site (coverage report + texts)")
    cmp_.add_argument("target", help="bot id or a full https:// address")
    cmp_.add_argument("--pages", type=int, default=20)
    cmp_.add_argument("--out", default="compare_results")
    add = sub.add_parser("add-site")
    add.add_argument("url")
    add.add_argument("--name", help="display name (default: taken from the site)")
    add.add_argument("--id", dest="site_id", help="site id (default: from the domain)")
    add.add_argument("--max-pages", type=int, default=None, help="limit the number of pages (default: the whole site)")
    add.add_argument("--lang", choices=["he", "en"])
    add.add_argument("--path", help="crawl only under this path, e.g. /he/")
    add.add_argument("--ingest", action="store_true", help="crawl the site right away")
    args = p.parse_args(argv)
    if args.cmd == "serve":
        from app import logfile

        log_path = logfile.start("server")  # everything the console shows, also in logs/server_<time>.txt
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    for noisy in ("httpx", "httpcore", "trafilatura"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    if args.cmd == "serve":
        import uvicorn

        from app.config import get_settings

        port = args.port or urlparse(get_settings().public_base_url).port or 8080
        if log_path:
            print(f"\n  Log file: {log_path}")
        print(f"\n  Demo:   http://localhost:{port}/demo/\n  Agents: http://localhost:{port}/admin/\n"
              f"  API:    http://localhost:{port}/docs\n")
        if args.open:
            import threading
            import time
            import urllib.request
            import webbrowser

            def _open_when_ready() -> None:
                for _ in range(60):  # wait up to ~30 s for the server
                    try:
                        urllib.request.urlopen(f"http://localhost:{port}/health", timeout=1)
                        webbrowser.open(f"http://localhost:{port}/demo/")
                        return
                    except OSError:
                        time.sleep(0.5)

            threading.Thread(target=_open_when_ready, daemon=True).start()
        # proxy_headers=False: uvicorn keeps the connection's own address; app.api.security.client_ip
        # alone reads forwarding headers, by TRUSTED_PROXY and only from a proxy on this computer.
        uvicorn.run("app.main:app", host=args.host, port=port, proxy_headers=False)
        return

    if args.cmd == "compare":
        from app.ingestion.compare import run_cli

        logging.basicConfig(level=logging.INFO, format="%(message)s")
        run_cli(args.target, args.pages, args.out)
        return
    if args.cmd == "check-ai":
        check_ai()
        return

    init_db()
    if args.cmd == "create-user":
        sys.exit(create_user(args.username, args.role, args.name, args.reset, args.reset_mfa, args.password_stdin))
    if args.cmd == "add-site":
        from app.config import get_settings
        from app.sites.autoconfig import make_site_config

        reg = get_registry()
        site, info = make_site_config(args.url, name=args.name, site_id=args.site_id, max_pages=args.max_pages,
                                      language=args.lang, include_path=args.path)
        if reg.get(site.id):
            sys.exit(f"site '{site.id}' already exists (config/sites/{site.id}.yaml). Use --id to choose another id.")
        if info["error"]:
            print(f"warning: could not open {args.url} ({info['error']}); the config was created anyway.")
        path = reg.add(site)
        base = get_settings().public_base_url.rstrip("/")
        print(f"\nSite '{site.name}' added: {path}")
        print(f"  id:          {site.id}\n  base_url:    {site.base_url}\n  public key:  {site.public_key}")
        print(f"\nTry it:  {base}/demo/try.html?key={site.public_key}")
        print(f"Embed:   <script src=\"{base}/widget.js\" data-site-key=\"{site.public_key}\" async></script>")
        if args.ingest:
            from app.ingestion.pipeline import ingest_site

            with get_session() as session:
                run = asyncio.run(ingest_site(session, site))
                print(json.dumps({"status": run.status, "pages": run.pages_seen, "chunks": run.chunks_total,
                                  "error": run.error}, ensure_ascii=False, indent=2))
        else:
            print(f"\nNext: python -m app.cli ingest {site.id}")
    elif args.cmd == "sites":
        for s in get_registry().all():
            print(f"{s.id:24} {s.base_url}  key={s.public_key}")
    elif args.cmd == "ingest":
        from app.ingestion.pipeline import ingest_site

        with get_session() as session:
            run = asyncio.run(ingest_site(session, _site(args.site_id), force=args.force))
            print(json.dumps({"status": run.status, "pages_seen": run.pages_seen, "pages_changed": run.pages_changed,
                              "pages_removed": run.pages_removed, "chunks": run.chunks_total, "error": run.error},
                             ensure_ascii=False, indent=2))
    elif args.cmd == "ask":
        from app.chat.service import ChatService

        async def run():
            with get_session() as session:
                async for ev in ChatService(session, _site(args.site_id)).handle(args.question):
                    if ev["type"] in ("final", "message"):
                        print(ev["text"])
                        for src in ev.get("sources", []):
                            print(f"  [{src['n']}] {src['title']} - {src['url']}")
                    elif ev["type"] == "handoff_form":
                        print("(hand-over form:", ", ".join(f["name"] for f in ev["fields"]), ")")

        asyncio.run(run())
    elif args.cmd == "kpis":
        from app.analytics.kpis import compute_kpis

        with get_session() as session:
            print(json.dumps(compute_kpis(session, args.site_id, args.days), ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
