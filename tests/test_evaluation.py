"""The evaluation scripts of the project report keep working with the search (BM25 / embeddings / hybrid)."""
import asyncio
import json
from pathlib import Path

from evaluation import ablation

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
