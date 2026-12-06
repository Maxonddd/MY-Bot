"""Phones, hour ranges and e-mails in Hebrew answers are shown left-to-right and are not broken over lines."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_phone_and_hours_are_one_ltr_piece():
    out = subprocess.run(["node", str(ROOT / "tests" / "widget_format_check.js"), str(ROOT / "widget" / "chat-widget.js")],
                         capture_output=True, text=True, check=True).stdout.splitlines()
    span = '<span dir="ltr" style="unicode-bidi:isolate;white-space:nowrap">'
    assert f"{span}+972 8-854-8111</span>\u200f." in out[0]
    assert f"{span}08:00-16:00</span>" in out[1]
    assert f"{span}08-8548101/3</span>" in out[2] and f"{span}052-123-4567</span>" in out[2]
    assert f"{span}info_x@kannot.org.il</span>" in out[3]
    assert span not in out[4]  # a date, a year and "+5" are left alone
    assert f"{span}*2345</span>" in out[5] and f"{span}1-800-200-300</span>" in out[5]
