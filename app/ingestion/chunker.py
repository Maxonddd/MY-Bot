"""Split extracted documents into passages ("chunks") that carry their section heading.

Strategy: split by headings into sections, then pack paragraphs into chunks of at most
`max_chars`; a paragraph that is too long is split by sentences. Consecutive chunks of the
same section share `overlap_chars` of text so that an answer is not cut in half.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.nlp.text import split_sentences

HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")


@dataclass
class TextChunk:
    text: str
    heading: str
    position: int


def _sections(text: str) -> list[tuple[str, str]]:
    """Return (heading_path, body) pairs."""
    path: list[str] = []
    sections: list[tuple[str, list[str]]] = [("", [])]
    for line in text.splitlines():
        m = HEADING_RE.match(line.strip())
        if m:
            level, title = len(m.group(1)), m.group(2).strip().strip("*")
            path = path[: level - 1] + [title]
            sections.append((" > ".join(path), []))
        else:
            sections[-1][1].append(line)
    return [(h, "\n".join(lines).strip()) for h, lines in sections if "\n".join(lines).strip()]


def _pieces(body: str, max_chars: int) -> list[str]:
    out: list[str] = []
    for para in re.split(r"\n\s*\n", body):
        para = para.strip()
        if not para:
            continue
        if len(para) <= max_chars:
            out.append(para)
            continue
        buf = ""
        for sent in split_sentences(para):
            while len(sent) > max_chars:  # pathological sentence without punctuation
                out.append(sent[:max_chars])
                sent = sent[max_chars:]
            if len(buf) + len(sent) + 1 > max_chars and buf:
                out.append(buf)
                buf = sent
            else:
                buf = f"{buf} {sent}".strip()
        if buf:
            out.append(buf)
    return out


def _tail(text: str, n: int) -> str:
    if n <= 0 or len(text) <= n:
        return text if n > 0 else ""
    cut = text[-n:]
    space = cut.find(" ")
    return cut[space + 1:] if 0 <= space < len(cut) // 2 else cut


def chunk_document(text: str, max_chars: int = 1200, overlap_chars: int = 150, min_chars: int = 40) -> list[TextChunk]:
    chunks: list[TextChunk] = []
    for heading, body in _sections(text):
        buf = ""
        for piece in _pieces(body, max_chars):
            if buf and len(buf) + len(piece) + 2 > max_chars:
                chunks.append(TextChunk(buf, heading, len(chunks)))
                buf = (_tail(buf, overlap_chars) + "\n\n" + piece).strip()
            else:
                buf = f"{buf}\n\n{piece}".strip()
        if buf:
            chunks.append(TextChunk(buf, heading, len(chunks)))
    # Merge very small chunks into their predecessor of the same section.
    merged: list[TextChunk] = []
    for c in chunks:
        if merged and len(c.text) < min_chars and merged[-1].heading == c.heading:
            merged[-1].text += "\n\n" + c.text
        else:
            merged.append(c)
    for i, c in enumerate(merged):
        c.position = i
    return merged


def embedding_text(page_title: str, heading: str, text: str) -> str:
    """Text actually embedded: title and heading give each passage its context."""
    head = " > ".join(x for x in (page_title, heading) if x)
    return f"{head}\n{text}" if head else text
