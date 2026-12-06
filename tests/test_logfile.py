"""Every server start writes everything the console shows to logs/server_<time>.txt."""
import subprocess
import sys


def test_console_is_copied_to_a_text_file(tmp_path):
    code = (
        "import sys, logging\n"
        "from app import logfile\n"
        f"logfile.LOG_DIR = __import__('pathlib').Path(r'{tmp_path}')\n"
        "p = logfile.start('server')\n"
        "logging.basicConfig(level=logging.INFO)\n"
        "print('שלום מהקונסולה')\n"
        "logging.getLogger('x').warning('\\x1b[31mאזהרה\\x1b[0m')\n"
        "try:\n    1/0\nexcept ZeroDivisionError:\n    logging.getLogger('x').exception('נפל')\n"
        "print(p)\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8")
    assert out.returncode == 0, out.stderr
    files = list(tmp_path.glob("server_*.txt"))
    assert len(files) == 1
    text = files[0].read_text(encoding="utf-8-sig")
    assert "שלום מהקונסולה" in text and "אזהרה" in text and "\x1b[" not in text
    assert "ZeroDivisionError" in text  # full tracebacks too
    assert "שלום מהקונסולה" in out.stdout  # the console still shows everything


def test_log_file_names_are_safe():
    from app import logfile

    assert logfile.path_of("../.env") is None and logfile.path_of("x.txt/../../a.txt") is None


def test_powershell_scripts_open_on_any_windows_language():
    """Windows PowerShell 5.1 reads a .ps1 without a BOM in the computer's own code page (Russian, Hebrew...):
    any non-ASCII character then breaks the script. Every script is plain ASCII or starts with a UTF-8 BOM."""
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    for f in list(root.glob("*.ps1")) + list((root / "tools").glob("*.ps1")):
        b = f.read_bytes()
        assert b.startswith(b"\xef\xbb\xbf") or all(c < 128 for c in b), f.name
