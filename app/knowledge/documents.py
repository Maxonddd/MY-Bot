"""Knowledge base files uploaded in the dashboard (מאגר מידע).

Supported: PDF, Word (.docx), Excel (.xlsx), CSV, text (.txt/.md) and HTML. Each file becomes a
page of type "upload": its text is split into passages and embedded like crawled pages, so the bot
answers from it and cites it by name. Files are read with the standard library and lxml only
(no extra packages to install). The original file is not kept and never shown to visitors.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import zipfile
from datetime import datetime, timezone
from pathlib import PurePath

import numpy as np
from lxml import etree
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import Chunk, Page, new_id
from app.ingestion.chunker import chunk_document, embedding_text
from app.ingestion.extractor import extract_html, extract_pdf
from app.knowledge.embeddings import Embedder, get_embedder
from app.knowledge.index import index_cache
from app.nlp.text import detect_language, garble_score
from app.sites.schemas import SiteConfig

UPLOAD = "upload"
KB_TYPES = ("faq", UPLOAD)
MAX_BYTES = 20 * 1024 * 1024
SUPPORTED = {".pdf", ".docx", ".xlsx", ".csv", ".txt", ".md", ".html", ".htm"}
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


class DocumentError(ValueError):
    pass


def _safe_xml(data: bytes):
    return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False))


def docx_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = _safe_xml(z.read("word/document.xml"))
    body = root.find(f"{W}body")
    lines = []
    for el in (body if body is not None else []):  # paragraphs and tables in document order
        if el.tag == f"{W}p":
            style = el.find(f"{W}pPr/{W}pStyle")
            text = "".join(t.text or "" for t in el.iter(f"{W}t")).strip()
            if not text:
                continue
            name = (style.get(f"{W}val") if style is not None else "") or ""
            m = re.search(r"(?:Heading|כותרת)\s*(\d)", name, re.I)
            lines.append(("#" * min(int(m.group(1)) + 1, 4) + " " + text) if m else text)
        elif el.tag == f"{W}tbl":  # one line per row, cells separated by " | "
            for row in el.iter(f"{W}tr"):
                cells = ["".join(t.text or "" for t in c.iter(f"{W}t")).strip() for c in row.iter(f"{W}tc")]
                if any(cells):
                    lines.append(" | ".join(cells))
    return "\n\n".join(lines)


def _col(ref: str) -> int:
    n = 0
    for ch in re.sub(r"\d", "", ref):
        n = n * 26 + (ord(ch.upper()) - 64)
    return n - 1


def xlsx_text(data: bytes) -> str:
    """Each row becomes 'header: value; header: value', so a row is a self-contained passage."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in _safe_xml(z.read("xl/sharedStrings.xml")).iter(f"{S}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{S}t")))
        sheets = sorted(n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
        out = []
        for name in sheets:
            rows = []
            for r in _safe_xml(z.read(name)).iter(f"{S}row"):
                cells: dict[int, str] = {}
                for c in r.iter(f"{S}c"):
                    v = c.find(f"{S}v")
                    if c.get("t") == "s" and v is not None:
                        val = shared[int(v.text)] if v.text and int(v.text) < len(shared) else ""
                    elif c.get("t") == "inlineStr":
                        val = "".join(t.text or "" for t in c.iter(f"{S}t"))
                    else:
                        val = v.text if v is not None and v.text else ""
                    cells[_col(c.get("r", "A1"))] = val.strip()
                if any(cells.values()):
                    rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
            out.append(_rows_to_text(rows))
    return "\n\n".join(x for x in out if x)


def csv_text(data: bytes) -> str:
    text = data.decode("utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(text[:4000], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return _rows_to_text([r for r in csv.reader(io.StringIO(text), dialect) if any(x.strip() for x in r)])


def _rows_to_text(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    header = [h.strip() for h in rows[0]]
    if len(rows) == 1 or not all(header):
        return "\n".join(" | ".join(r) for r in rows)
    lines = []
    for r in rows[1:]:
        pairs = [f"{h}: {v.strip()}" for h, v in zip(header, r) if v and v.strip()]
        if pairs:
            lines.append("; ".join(pairs))
    return "\n\n".join(lines)


def extract_file(filename: str, data: bytes) -> tuple[str, str]:
    """Returns (title, text)."""
    ext = PurePath(filename).suffix.lower()
    title = PurePath(filename).stem.replace("_", " ").strip() or filename
    if ext not in SUPPORTED:
        raise DocumentError(f"סוג הקובץ {ext or '?'} לא נתמך. אפשר להעלות: PDF, Word, Excel, CSV, טקסט או HTML")
    try:
        if ext == ".pdf":
            return title, extract_pdf(data, filename).text
        if ext == ".docx":
            return title, docx_text(data)
        if ext == ".xlsx":
            return title, xlsx_text(data)
        if ext == ".csv":
            return title, csv_text(data)
        if ext in (".html", ".htm"):
            doc = extract_html(data.decode("utf-8", errors="replace"), filename)
            return doc.title or title, doc.text
        return title, data.decode("utf-8-sig", errors="replace")
    except DocumentError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise DocumentError(f"לא הצלחתי לקרוא את הקובץ ({type(exc).__name__}). ייתכן שהוא פגום או מוגן בסיסמה") from exc


def add_document(session: Session, site: SiteConfig, filename: str, data: bytes,
                 embedder: Embedder | None = None) -> dict:
    if len(data) > MAX_BYTES:
        raise DocumentError("הקובץ גדול מ-20MB")
    embedder = embedder or get_embedder()
    title, text = extract_file(filename, data)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) < 20:
        raise DocumentError("לא נמצא טקסט בקובץ. אם זה PDF סרוק (תמונה), צריך קודם להמיר אותו לטקסט")
    s = get_settings()
    pieces = [p for p in chunk_document(text, s.chunk_max_chars, s.chunk_overlap_chars) if garble_score(p.text) <= 0.25]
    if not pieces:
        raise DocumentError("הטקסט בקובץ נראה משובש, ולא נוסף")
    digest = hashlib.sha256(data).hexdigest()
    existing = session.scalar(select(Page).where(Page.site_id == site.id, Page.content_type == UPLOAD,
                                                 Page.content_hash == digest))
    if existing is not None:
        raise DocumentError(f"הקובץ הזה כבר נמצא במאגר ({existing.title})")
    page_id = new_id()
    url = f"kb://{page_id}/{PurePath(filename).name}"
    page = Page(id=page_id, site_id=site.id, url=url, title=title[:500], content_type=UPLOAD,
                content_hash=digest, fetched_at=datetime.now(timezone.utc))
    session.add(page)
    session.flush()
    vectors = embedder.embed_documents([embedding_text(title, p.heading, p.text) for p in pieces])
    lang = detect_language(text, site.default_language)
    for p, vec in zip(pieces, vectors):
        session.add(Chunk(site_id=site.id, page_id=page.id, position=p.position, text=p.text, heading=p.heading[:500],
                          url=url, page_title=title[:500], topic="knowledge_base", language=lang,
                          embedding=np.asarray(vec, dtype=np.float32).tobytes(), embedding_model=embedder.name))
    session.commit()
    index_cache.invalidate(site.id)
    return {"id": page.id, "title": page.title, "filename": PurePath(filename).name, "passages": len(pieces),
            "characters": len(text)}


def list_documents(session: Session, site_id: str) -> list[dict]:
    rows = session.execute(
        select(Page, func.count(Chunk.id)).outerjoin(Chunk, Chunk.page_id == Page.id)
        .where(Page.site_id == site_id, Page.content_type == UPLOAD).group_by(Page.id)
        .order_by(Page.fetched_at.desc())
    ).all()
    return [{"id": p.id, "title": p.title, "filename": p.url.rsplit("/", 1)[-1], "passages": n,
             "uploaded_at": p.fetched_at.isoformat() if p.fetched_at else None} for p, n in rows]


def delete_document(session: Session, site_id: str, page_id: str) -> bool:
    page = session.get(Page, page_id)
    if page is None or page.site_id != site_id or page.content_type != UPLOAD:
        return False
    session.execute(delete(Chunk).where(Chunk.page_id == page.id))
    session.delete(page)
    session.commit()
    index_cache.invalidate(site_id)
    return True
