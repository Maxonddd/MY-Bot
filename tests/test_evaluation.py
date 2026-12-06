"""The evaluation scripts of the project report keep working with the search (BM25 / embeddings / hybrid)."""
import asyncio
import json
from pathlib import Path

from evaluation import ablation
from tests.test_access import mode  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent


def _items(name):
    return [json.loads(line) for line in (ROOT / "evaluation" / name).read_text(encoding="utf-8").splitlines()
            if line.strip()]


def test_ablation_configs_run(site, ingested):
    summary, details = ablation.part1(site.id, _items("testset.demo.jsonl"), 5)
    keys = {r["config"] for r in summary}
    assert {"bm25", "dense", "hybrid"} <= keys  # the re-ranker row runs only when one is installed
    hybrid = next(r for r in summary if r["config"] == "hybrid")
    assert hybrid["hit@5"] > 0 and details


def test_followup_part_runs_offline(site, ingested):
    rows = asyncio.run(ablation.part2(site.id, _items("testset.followups.demo.jsonl"), 5))
    assert [r["config"] for r in rows] == ["none", "join"]


def test_an_organisation_bot_is_evaluated_on_its_answers(site, ingested, mode):
    """Seen on a dashboard where the demo bot asked for an ID number first: every question ended with no answer
    ("none"). The evaluation measures answers, so the ID step is skipped there."""
    from evaluation import run_eval

    mode("identify")
    items = [{"question": "כמה שנים לומדים מדעי המחשב?", "expected_url": "/demo/site/programs/computer-science.html"}]
    summary, rows, _ = asyncio.run(run_eval.evaluate(site.id, items, 5))
    assert rows[0]["answered"] and rows[0]["kind"] == "answer"
