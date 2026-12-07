"""Rules of the product branch (this file exists only there).

The core (main) and the product edition each write their own "what's new" file, so merging main into product
never conflicts: product commits never change the core's changelog.json, app/__init__.py or pyproject.toml
(they arrive from main by merging), and the product's own entries go to app/changelog.product.json.
"""
import subprocess
from pathlib import Path

import pytest

from app import changelog

ROOT = Path(__file__).resolve().parent.parent
CORE_FILES = {"app/changelog.json", "app/__init__.py", "pyproject.toml"}


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def _main_ref() -> str | None:
    for ref in ("main", "origin/main"):  # the local main first: it is the one this branch merged
        try:
            _git("rev-parse", "--verify", "-q", ref)
            return ref
        except (subprocess.CalledProcessError, FileNotFoundError):
            continue
    return None


def test_product_commits_leave_the_core_version_files_alone():
    if not (ROOT / ".git").exists():
        pytest.skip("not a git checkout (an exported copy)")
    ref = _main_ref()
    if ref is None:
        pytest.skip("the main branch is not known here (git fetch origin main)")
    bad = []
    for commit in _git("rev-list", "--no-merges", f"{ref}..HEAD").split():
        changed = set(_git("diff-tree", "--no-commit-id", "--name-only", "-r", commit).split())
        if changed & CORE_FILES:
            bad.append(f"{commit[:10]} {_git('log', '-1', '--format=%s', commit).strip()}: "
                       f"{', '.join(sorted(changed & CORE_FILES))}")
    assert not bad, ("product commits changed core version files; put the change in main, or the entry in "
                     "app/changelog.product.json:\n" + "\n".join(bad))


def test_product_entries_build_on_a_core_version():
    core = {e["version"] for e in changelog.core_entries()}
    rows = changelog.edition_entries()
    assert rows, "app/changelog.product.json is missing or empty"
    for e in rows:
        base = e["version"].rsplit(".", 1)[0]
        assert base in core, f"{e['version']}: {base} is not a core version"
    assert changelog.latest_version() == changelog.entries()[0]["version"]
