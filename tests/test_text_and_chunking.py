from app.ingestion.chunker import chunk_document
from app.knowledge.bm25 import BM25
from app.nlp.text import detect_language, tokenize


def test_hebrew_prefixes_are_expanded():
    toks = tokenize("והספרייה בספרייה")
    assert "ספרייה" in toks


def test_final_letters_normalised():
    assert set(tokenize("שעון")) & set(tokenize("שעונ"))


def test_detect_language():
    assert detect_language("מה שעות הפתיחה?") == "he"
    assert detect_language("When is the library open?") == "en"
    assert detect_language("1234", default="he") == "he"


def test_chunks_keep_headings_and_size():
    text = "# Library\n\n## Hours\n\n" + ("Open daily from 8 to 20. " * 120) + "\n\n## Loans\n\nUp to five books."
    chunks = chunk_document(text, max_chars=500, overlap_chars=50)
    assert all(len(c.text) <= 600 for c in chunks)
    assert any(c.heading == "Library > Loans" for c in chunks)
    assert chunks[0].heading == "Library > Hours"


def test_bm25_coverage_penalises_unseen_terms():
    bm = BM25(["מעונות סטודנטים מחיר", "ספרייה שעות פתיחה סטודנטים"])
    assert bm.query_coverage("חניה לסטודנטים", 0) < 0.5
    assert bm.query_coverage("שעות הספרייה", 1) == 1.0
