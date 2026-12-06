"""A link for a partner on another network, opened by the server itself.

When SHARE_LINK=1 is in .env (or the switch in the dashboard is on), every start of the server also opens
a free Cloudflare quick tunnel (no account) to it, and the link is shown:
  * in the black server window, in a box,
  * in the dashboard sidebar, with a copy button,
  * in data/share-link.txt.
If the tunnel drops, it is opened again. Quick-tunnel links change on every start, so send the new link.

The link reaches the internet, so a default admin password is never left in place: a strong one is created,
saved in .env and printed once in the server window.

It is offered only where it makes sense (`available`): on Windows (the tunnel program it downloads is the Windows
one), and only while the server has no public HTTPS address of its own. A server with its own domain does not
need it, and the switch is hidden in the dashboard.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from app.config import get_settings

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
TOOLS = ROOT / "tools"
LINK_FILE = ROOT / "data" / "share-link.txt"
DOWNLOAD = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
# A quick tunnel's address is random words joined by "-" (https://hugo-utility-across-focal.trycloudflare.com).
# cloudflared also prints Cloudflare's own service address in its errors (https://api.trycloudflare.com/tunnel):
# that one must never be taken for the link.
_URL = re.compile(r"https://(?!api\.)[a-z0-9]+(?:-[a-z0-9]+)+\.trycloudflare\.com")
RETRY_WAITS = (10, 20, 40, 80, 120)  # seconds: waits grow while Cloudflare does not answer

STATE: dict = {"enabled": False, "url": None, "state": "off", "error": "", "since": None, "retry_in": None}
_task: asyncio.Task | None = None
_proc: "subprocess.Popen | None" = None


# ---------------------------------------------------------------- .env
def env_value(key: str) -> str | None:
    if not ENV_FILE.exists():
        return None
    for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
        m = re.match(rf"^\s*{re.escape(key)}\s*=(.*)$", line)
        if m:
            return m.group(1).strip().strip('"').strip("'")
    return None


def set_env_value(key: str, value: str) -> None:
    lines = ENV_FILE.read_text(encoding="utf-8-sig").splitlines() if ENV_FILE.exists() else []
    out, done = [], False
    for line in lines:
        if re.match(rf"^\s*{re.escape(key)}\s*=", line):
            if not done:
                out.append(f"{key}={value}")
                done = True
            continue
        out.append(line)
    if not done:
        out.append(f"{key}={value}")
    ENV_FILE.write_text("\r\n".join(out) + "\r\n", encoding="utf-8")


def enabled_in_env() -> bool:
    return (env_value("SHARE_LINK") or os.getenv("SHARE_LINK") or "").lower() in ("1", "true", "yes", "on")


def ensure_strong_password() -> str | None:
    """Returns a new password when the default one had to be replaced, else None."""
    s = get_settings()
    if s.admin_token not in ("", "change-me"):
        return None
    token = secrets.token_urlsafe(12)
    set_env_value("ADMIN_TOKEN", token)
    s.admin_token = token  # the running server uses it at once
    return token


# ---------------------------------------------------------------- cloudflared
def _find_cloudflared() -> str | None:
    for p in (TOOLS / "cloudflared.exe", TOOLS / "cloudflared"):
        if p.exists():
            return str(p)
    return shutil.which("cloudflared")


async def _download() -> str | None:
    if sys.platform != "win32":
        return None
    import httpx

    target = TOOLS / "cloudflared.exe"
    TOOLS.mkdir(exist_ok=True)
    log.info("downloading cloudflared for the shared link (once, about 60 MB)...")
    async with httpx.AsyncClient(follow_redirects=True, timeout=300) as c:
        async with c.stream("GET", DOWNLOAD) as r:
            r.raise_for_status()
            tmp = target.with_suffix(".part")
            with open(tmp, "wb") as f:
                async for chunk in r.aiter_bytes():
                    f.write(chunk)
    tmp.replace(target)
    return str(target)


def _port() -> int:
    return urlparse(get_settings().public_base_url).port or 8080


def _announce(url: str, password: str | None) -> None:
    LINK_FILE.parent.mkdir(parents=True, exist_ok=True)
    LINK_FILE.write_text(f"{url}/admin/\n{url}/demo/\n", encoding="utf-8")
    bar = "=" * 64
    lines = ["", bar, "  LINK FOR YOUR PARTNER (works while this window is open):", "",
             f"  Dashboard:  {url}/admin/", f"  Demo site:  {url}/demo/", ""]
    if password:
        lines += [f"  New admin password (saved in .env): {password}", "  Better: create a user for your partner in the dashboard (Users).", ""]
    lines += ["  The link changes on every start. It is also shown in the dashboard.", bar, ""]
    print("\n".join(lines), flush=True)


def _run_once(exe: str, password: str | None) -> None:
    """Runs cloudflared until it exits (in a worker thread: on Windows the server's event loop cannot start
    processes, a plain subprocess can)."""
    global _proc
    STATE.update(state="starting", url=None, error="")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    _proc = subprocess.Popen([exe, "tunnel", "--url", f"http://localhost:{_port()}", "--no-autoupdate"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=flags)
    tail: list[str] = []
    for raw in _proc.stderr:
        line = raw.decode("utf-8", "replace").rstrip()
        tail = (tail + [line])[-8:]
        failed = "ERR" in line or "error" in line.lower() or "failed" in line.lower()
        if STATE["url"] is None and not failed:
            m = _URL.search(line)
            if m:
                STATE.update(url=m.group(0), since=datetime.now(timezone.utc).isoformat())
                _announce(m.group(0), password)
        if STATE["url"] and "Registered tunnel connection" in line:
            STATE["state"] = "on"
    _proc.wait()
    raw = "\n".join(tail)[-600:]
    STATE.update(state="error" if STATE["enabled"] else "off", url=None, error=_explain(raw), detail=raw)


def _explain(raw: str) -> str:
    """cloudflared's English error, in words the dashboard can show."""
    low = raw.lower()
    if "failed to request quick tunnel" in low or "deadline exceeded" in low or "timeout" in low:
        return ("Cloudflare לא ענה בזמן ליצירת קישור. זה קורה כשהשירות החינמי שלהם עמוס, או כשהרשת אצלך עמוסה "
                "(למשל בזמן סריקה גדולה). מנסה שוב לבד.")
    if "429" in low or "too many" in low:
        return "Cloudflare ביקש להאט (יותר מדי קישורים בזמן קצר). מנסה שוב לבד בעוד כמה דקות."
    if "no such host" in low or "dial tcp" in low or "network is unreachable" in low:
        return "אין חיבור לאינטרנט מהמחשב הזה, או שחומת אש חוסמת את cloudflared. מנסה שוב לבד."
    return raw or "הקישור נסגר. מנסה שוב לבד."


async def _loop() -> None:
    password = ensure_strong_password()
    exe = _find_cloudflared()
    if exe is None:
        try:
            exe = await _download()
        except Exception as exc:  # noqa: BLE001
            STATE.update(state="error", error=f"could not download cloudflared: {exc}")
            log.warning("shared link: %s", STATE["error"])
            return
    if exe is None:
        STATE.update(state="error", error="cloudflared is not installed (https://github.com/cloudflare/cloudflared)")
        log.warning("shared link: %s", STATE["error"])
        return
    failures = 0
    while STATE["enabled"]:
        started = asyncio.get_running_loop().time()
        try:
            await asyncio.to_thread(_run_once, exe, password)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            STATE.update(state="error", error=str(exc)[:300])
        password = None  # printed once
        if not STATE["enabled"]:
            break
        # a link that worked for a while and dropped is opened again quickly; repeated failures wait longer
        failures = 0 if asyncio.get_running_loop().time() - started > 300 else failures + 1
        wait = RETRY_WAITS[min(max(failures - 1, 0), len(RETRY_WAITS) - 1)]
        STATE["retry_in"] = wait
        log.warning("shared link: %s Opening it again in %d seconds.", STATE.get("error", "")[:160], wait)
        await asyncio.sleep(wait)
        STATE["retry_in"] = None


LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "0.0.0.0")


def available(platform: str | None = None, base_url: str | None = None) -> tuple[bool, str]:
    """(may a share link be opened here, why not)."""
    platform = platform or sys.platform
    base = urlparse(base_url if base_url is not None else get_settings().public_base_url)
    if not platform.startswith("win"):
        return False, "קישור לשיתוף זמין רק כשהשרת רץ על Windows"
    host = (base.hostname or "").lower()
    if base.scheme == "https" and host and host not in LOCAL_HOSTS and not host.endswith(".trycloudflare.com"):
        return False, "לשרת כבר יש כתובת ציבורית מאובטחת (HTTPS), ואין צורך בקישור זמני"
    return True, ""


def start() -> dict:
    global _task
    ok, why = available()
    if not ok:
        STATE.update(enabled=False, state="off", url=None, error=why)
        return status()
    STATE["enabled"] = True
    if _task is None or _task.done():
        _task = asyncio.get_running_loop().create_task(_loop())
    return status()


async def stop() -> dict:
    global _task
    STATE.update(enabled=False, state="off", url=None, error="")
    if _proc is not None and _proc.poll() is None:
        try:
            _proc.terminate()
        except OSError:
            pass
    if _task is not None:
        _task.cancel()
        _task = None
    try:
        LINK_FILE.unlink()
    except OSError:
        pass
    return status()


def kill() -> None:
    """Stops cloudflared right away (server exit / restart): no tunnel is left behind."""
    if _proc is not None and _proc.poll() is None:
        try:
            _proc.terminate()
        except OSError:
            pass


def status() -> dict:
    ok, why = available()
    return {**{k: STATE.get(k) for k in ("enabled", "url", "state", "error", "since", "retry_in")},
            "available": ok, "unavailable_reason": why}


def start_if_enabled() -> None:
    if enabled_in_env():
        if not available()[0]:
            log.info("SHARE_LINK is on, but a share link is not used here: %s", available()[1])
            return
        start()
