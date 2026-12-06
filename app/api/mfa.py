"""Two-step sign-in with an authenticator app (TOTP, RFC 6238: Google / Microsoft Authenticator and the like).

* A 160-bit random secret per user, shown once as a QR code (and as text, for typing it in by hand). In the
  database it is kept encrypted with the server's own key (data/access.key, see app/access.py): a copy of the
  database alone does not reveal it.
* A code is 6 digits for a 30-second step; the step before and after are accepted too (a clock a little off),
  and a code that was already used is refused (it cannot be replayed).
* 10 recovery codes, each usable once, for a lost phone. Only their hashes are stored; they are shown once.
* Required for admins and managers (MFA_REQUIRED_ROLES), optional for agents. Signing in with ADMIN_TOKEN on the
  server's own computer is the way back in when every admin lost their phone.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import logging
import secrets
import struct
import time
from urllib.parse import quote

from app.config import get_settings

log = logging.getLogger(__name__)

STEP = 30
DIGITS = 6
WINDOW = 1  # steps accepted before and after the current one
RECOVERY_COUNT = 10
_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o, 1/l/i: easy to copy from paper
ISSUER = "Smart ChatBot"


def required_roles() -> set[str]:
    return {r.strip() for r in get_settings().mfa_required_roles.split(",") if r.strip()}


def is_required(role: str) -> bool:
    return role in required_roles()


# ---------- codes ----------

def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key_bytes(secret: str) -> bytes:
    return base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))


def code_at(secret: str, step: int) -> str:
    digest = hmac.new(_key_bytes(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10 ** DIGITS).zfill(DIGITS)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // STEP)


def check_code(secret: str, code: str, last_step: int | None = None, now: float | None = None) -> int | None:
    """The step the code belongs to, or None. A step at or before last_step was used already: refused."""
    code = "".join(ch for ch in str(code) if ch.isdigit())
    if len(code) != DIGITS or not secret:
        return None
    step = current_step(now)
    for s in range(step - WINDOW, step + WINDOW + 1):
        if hmac.compare_digest(code_at(secret, s), code):
            return None if last_step is not None and s <= last_step else s
    return None


def otpauth_uri(secret: str, username: str) -> str:
    label = quote(f"{ISSUER}:{username}")
    return (f"otpauth://totp/{label}?secret={secret}&issuer={quote(ISSUER)}"
            f"&algorithm=SHA1&digits={DIGITS}&period={STEP}")


def qr_svg(uri: str) -> str | None:
    """The QR code as SVG, or None when the QR library (segno, in requirements.txt) is not installed yet: the
    dashboard then shows the key as text, which every authenticator app accepts too."""
    try:
        import segno
    except ImportError:
        log.info("segno is not installed: the two-step setup shows the key as text (run start.bat once to install it)")
        return None
    out = io.BytesIO()
    # omitsize: no fixed width/height but a viewBox, so the dashboard scales the whole code (never crops it);
    # border=4 is the standard quiet zone around a QR code, the same on every side
    segno.make(uri, error="m", micro=False).save(out, kind="svg", scale=1, border=4, xmldecl=False, svgns=True,
                                                  omitsize=True, dark="#000", light="#fff")
    return out.getvalue().decode()


# ---------- recovery codes ----------

def _norm(code: str) -> str:
    return "".join(ch for ch in str(code).lower() if ch.isalnum())


def hash_recovery(code: str) -> str:
    return hashlib.sha256(_norm(code).encode()).hexdigest()


def new_recovery_codes() -> tuple[list[str], list[str]]:
    """(codes to show once, hashes to store)."""
    codes = []
    for _ in range(RECOVERY_COUNT):
        raw = "".join(secrets.choice(_ALPHABET) for _ in range(8))
        codes.append(f"{raw[:4]}-{raw[4:]}")
    return codes, [hash_recovery(c) for c in codes]


def use_recovery(code: str, hashes: list[str] | None) -> list[str] | None:
    """The hashes left after using this code, or None when it is not one of them (or was used)."""
    h = hash_recovery(code)
    hashes = list(hashes or [])
    for stored in hashes:
        if hmac.compare_digest(stored, h):
            hashes.remove(stored)
            return hashes
    return None


def looks_like_recovery(code: str) -> bool:
    return len(_norm(code)) == 8 and not _norm(code).isdigit()


# ---------- the secret at rest ----------

def _stream(nonce: bytes, length: int) -> bytes:
    from app.access import _secret

    out, counter = b"", 0
    while len(out) < length:
        out += hmac.new(_secret(), b"totp|" + nonce + struct.pack(">I", counter), hashlib.sha256).digest()
        counter += 1
    return out[:length]


def seal(secret: str) -> str:
    """Encrypted with the server key (HMAC-SHA256 as a stream cipher, a fresh nonce each time) and tagged."""
    from app.access import _secret

    nonce = secrets.token_bytes(16)
    data = secret.encode()
    body = bytes(a ^ b for a, b in zip(data, _stream(nonce, len(data))))
    tag = hmac.new(_secret(), b"tag|" + nonce + body, hashlib.sha256).hexdigest()[:32]
    return f"v1:{nonce.hex()}:{body.hex()}:{tag}"


def unseal(sealed: str | None) -> str | None:
    """The secret, or None when it is missing or the server key changed (an admin then resets it)."""
    from app.access import _secret

    try:
        version, nonce_hex, body_hex, tag = (sealed or "").split(":")
        if version != "v1":
            return None
        nonce, body = bytes.fromhex(nonce_hex), bytes.fromhex(body_hex)
        if not hmac.compare_digest(hmac.new(_secret(), b"tag|" + nonce + body, hashlib.sha256).hexdigest()[:32], tag):
            log.warning("an encrypted value (a two-step secret or an ID number) cannot be read with this server key "
                        "(data/access.key changed?)")
            return None
        return bytes(a ^ b for a, b in zip(body, _stream(nonce, len(body)))).decode()
    except (ValueError, UnicodeDecodeError):
        return None
