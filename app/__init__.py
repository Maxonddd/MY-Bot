"""Smart Website ChatBot - a plug-and-play RAG assistant for any public website."""

import os

# Use SQLAlchemy's pure-Python code instead of its compiled helpers. Windows Smart App Control
# (on by default on new Windows 11 computers) may block those unsigned files; the speed
# difference is not noticeable for this app.
os.environ.setdefault("DISABLE_SQLALCHEMY_CEXT_RUNTIME", "1")

# A library we use imports urllib3's optional SOCKS proxy support and warns that it is missing.
# Proxies are not used, so the warning is only noise in the console.
import warnings  # noqa: E402

warnings.filterwarnings("ignore", message="SOCKS support in urllib3 requires")

__version__ = "2026.12.07.12"  # = the newest entry in app/changelog.json (tests/test_changelog.py)
