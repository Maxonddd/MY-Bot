"""Before `git push`: makes sure nothing secret or private is in the repository.

    python tools/check_before_push.py            checks what git tracks now (and what is staged)
    python tools/check_before_push.py --install  also runs it by itself before every `git push` (a git hook)

It fails (exit code 1, with the file names) on:
* .env files (only .env.example belongs in git), the data/ and logs/ folders, databases (*.db), data/access.key;
* bots created on a machine (config/sites/*.yaml other than the demo): they are a customer's data, not code;
* the downloaded tunnel program (tools/cloudflared*), very large files;
* text that looks like a real secret: private keys, API keys (Google, OpenAI, GitHub, Slack, AWS), or a
  real ADMIN_TOKEN / password value written in a tracked file;
* a commit message (not pushed yet) that credits a co-author or a writing tool: the project's history shows only
  its own authors. To fix the last commit's message:  git commit --amend
Nothing is changed or deleted: it only reports. To take a file out of git but keep it on disk:
    git rm --cached <file>
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_BYTES = 5 * 1024 * 1024

FORBIDDEN_PATHS = [
    (re.compile(r"(^|/)\.env(\..+)?$"), "קובץ סביבה עם סיסמאות (רק .env.example שייך ל-git)"),
    (re.compile(r"^data/"), "התיקייה data: מסד הנתונים, המפתח של השרת וקבצים של ההתקנה"),
    (re.compile(r"^logs/"), "קובצי יומן של השרת"),
    (re.compile(r"\.log$"), "קובץ יומן (למשל tools/tunnel.log)"),
    (re.compile(r"\.db(-wal|-shm|-journal)?$"), "מסד נתונים"),
    (re.compile(r"(^|/)access\.key$"), "המפתח של השרת"),
    (re.compile(r"^config/sites/(?!demo-college\.ya?ml$).+"), "בוט של לקוח (רק הדוגמה demo-college שייכת לקוד)"),
    (re.compile(r"^tools/cloudflared"), "תוכנה שהורדה (cloudflared)"),
    (re.compile(r"(^|/)(\.venv|venv)/"), "סביבת Python"),
    (re.compile(r"^(evaluation/results|compare_results)/"), "דוחות שנוצרו בהרצה"),
]
EXAMPLES = re.compile(r"(^|/)\.env\.example$")

SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"), "מפתח פרטי"),
    (re.compile(r"AIza[0-9A-Za-z_\-]{35}"), "מפתח Google API (למשל Gemini)"),
    (re.compile(r"sk-(proj-)?[A-Za-z0-9_\-]{20,}"), "מפתח OpenAI"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"), "Token של GitHub"),
    (re.compile(r"xox[baprs]-[A-Za-z0-9\-]{10,}"), "Token של Slack"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "מפתח AWS"),
]
# KEY=value lines with a real-looking value (not a placeholder) in files that are not examples
ASSIGNED = re.compile(r"^\s*(ADMIN_TOKEN|OPENAI_API_KEY|EMBEDDING_API_KEY|SMTP_PASSWORD|GEMINI_API_KEY)\s*=\s*(\S+)", re.M)
REAL_VALUE = re.compile(r"[A-Za-z0-9_\-.+/=]{12,}")  # how real keys look (an example in words does not)
PLACEHOLDERS = {"change-me", "changeme", "ollama", "", "your-key", "your-key-here", "test-admin-token", "xxx", "..."}
TEXT_SUFFIXES = {".py", ".js", ".html", ".md", ".txt", ".yaml", ".yml", ".json", ".toml", ".ps1", ".bat", ".sh", ".cfg",
                 ".ini", ".env", ".example", ".csv", ".css"}


def git(*args: str) -> list[str]:
    out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    if out.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed: {out.stderr.strip() or out.stdout.strip()}")
    return [line for line in out.stdout.splitlines() if line.strip()]


# Credit lines in a commit message: a co-author trailer, a "generated with" line, or an AI assistant's name. The
# name is built from parts so that this file itself does not carry it.
_ASSISTANT = "cl" + "aude"
CREDIT_PATTERNS = [
    (re.compile(r"^\s*co-authored-by\s*:", re.I | re.M), "שורת Co-Authored-By"),
    (re.compile(r"generated (?:with|by)\b", re.I), "שורת \"Generated with\""),
    (re.compile(r"\b" + _ASSISTANT + r"\b|" + "anth" + "ropic", re.I), "שם של כלי AI"),
]


def unpushed_commits() -> list[str]:
    """Commits on local branches that no remote branch has yet (all of them when there is no remote)."""
    return git("rev-list", "--branches", "--not", "--remotes")


def message_problems(commits: list[str] | None = None) -> list[tuple[str, str]]:
    found = []
    for sha in unpushed_commits() if commits is None else commits:
        msg = subprocess.run(["git", "log", "-1", "--format=%B", sha], cwd=ROOT, capture_output=True,
                             text=True).stdout
        for pattern, why in CREDIT_PATTERNS:
            if pattern.search(msg):
                found.append((f"commit {sha[:10]}: {msg.splitlines()[0][:70] if msg else ''}",
                              f"בהודעת ה-commit יש {why}. ההיסטוריה מציגה רק את מחברי הפרויקט."))
                break
    return found


def files_to_check() -> list[str]:
    tracked = set(git("ls-files"))
    staged = set(git("diff", "--cached", "--name-only", "--diff-filter=ACMR"))
    return sorted(tracked | staged)


def problems(paths: list[str], root: Path = ROOT) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for rel in paths:
        rel = rel.replace("\\", "/")
        if not EXAMPLES.search(rel):
            for pattern, why in FORBIDDEN_PATHS:
                if pattern.search(rel):
                    found.append((rel, why))
                    break
        path = root / rel
        if not path.is_file():
            continue
        size = path.stat().st_size
        if size > MAX_BYTES:
            found.append((rel, f"קובץ גדול ({size / 1024 / 1024:.1f}MB): כנראה לא קוד"))
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES and not rel.endswith((".env.example", "Dockerfile")):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for pattern, why in SECRET_PATTERNS:
            if pattern.search(text):
                found.append((rel, f"נראה כמו {why}"))
        if not rel.startswith("tests/") and not rel.endswith((".example", "check_before_push.py")):
            for key, value in ASSIGNED.findall(text):
                value = value.strip("\"'")
                if value.lower() not in PLACEHOLDERS and REAL_VALUE.fullmatch(value) and re.search(r"\d", value) \
                        and re.search(r"[A-Za-z]", value):
                    found.append((rel, f"ערך אמיתי של {key}"))
    return found


HOOK = """#!/bin/sh
# installed by tools/check_before_push.py --install: nothing secret leaves this computer.
# The project's own Python first (Windows: .venv/Scripts, Linux: .venv/bin), then the system's.
for py in .venv/Scripts/python.exe .venv/bin/python; do
  if [ -x "$py" ]; then exec "$py" tools/check_before_push.py; fi
done
if command -v python3 >/dev/null 2>&1; then exec python3 tools/check_before_push.py; fi
exec python tools/check_before_push.py
"""


def install() -> None:
    hooks = Path(git("rev-parse", "--git-path", "hooks")[0])
    hooks = hooks if hooks.is_absolute() else ROOT / hooks
    hooks.mkdir(parents=True, exist_ok=True)
    hook = hooks / "pre-push"
    hook.write_text(HOOK, encoding="utf-8")
    hook.chmod(0o755)
    print(f"מעכשיו הבדיקה רצה לבד לפני כל git push ({hook})")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="checks that nothing secret or private is in git")
    p.add_argument("--install", action="store_true", help="run this check before every git push")
    args = p.parse_args(argv)
    if args.install:
        install()
    found = problems(files_to_check()) + message_problems()
    if not found:
        print("בסדר: אין ב-git קבצים רגישים או סודות.")
        return 0
    print("עצרו: יש ב-git דברים שלא צריכים להיות שם:\n")
    for rel, why in found:
        print(f"  {rel}\n      {why}")
    print("\nלהוציא קובץ מ-git ולהשאיר אותו במחשב:  git rm --cached <file>   (ותיקייה: git rm -r --cached <folder>)")
    print("לתקן את ההודעה של ה-commit האחרון:  git commit --amend")
    print("ואחר כך:  git commit  ושוב את הבדיקה.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
