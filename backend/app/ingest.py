"""PDF ingestion: page-level text extraction, chunking, embedding, concept extraction."""

from __future__ import annotations

import io
import logging
import re
import uuid

from pypdf import PdfReader

from . import prompts
from .config import get_settings
from .db import connection
from .providers import get_provider, parse_json

log = logging.getLogger(__name__)


class IngestError(ValueError):
    pass


def extract_pages(data: bytes, max_pages: int) -> list[str]:
    """Return the text of each page (index 0 = page 1). Untrusted input."""
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise IngestError("Encrypted PDFs are not supported.")
        n = len(reader.pages)
    except IngestError:
        raise
    except Exception as e:  # pypdf raises many types on malformed input
        raise IngestError(f"Could not read PDF: {e}") from e
    if n > max_pages:
        raise IngestError(f"PDF has {n} pages; the limit is {max_pages}.")
    pages = []
    for page in reader.pages:
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        pages.append(clean_text(text))
    if not any(p.strip() for p in pages):
        raise IngestError("No extractable text found (scanned PDFs need OCR, which is not supported yet).")
    return pages


def clean_text(text: str) -> str:
    text = text.replace("\x00", "")
    text = re.sub(r"-\n(?=[a-z])", "", text)  # de-hyphenate line breaks
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def chunk_page(text: str, size: int, overlap: int) -> list[str]:
    """Split one page into overlapping windows, preferring paragraph/sentence boundaries."""
    text = text.strip()
    if len(text) <= size:
        return [text] if text else []
    chunks, start = [], 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            window = text[start:end]
            cut = max(window.rfind("\n\n"), window.rfind(". "), window.rfind("\n"))
            if cut > size // 2:
                end = start + cut + 1
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return [c for c in chunks if c]


async def ingest_document(
    session_id: uuid.UUID, document_id: uuid.UUID, pages: list[str], model: str | None = None
) -> None:
    """Chunk + embed (document becomes searchable), then extract concepts and questions."""
    s = get_settings()
    provider = get_provider()
    try:
        rows: list[tuple[int, int, str]] = []
        for page_no, text in enumerate(pages, start=1):
            for ord_, chunk in enumerate(chunk_page(text, s.chunk_chars, s.chunk_overlap)):
                rows.append((page_no, ord_, chunk))
        embeddings = await provider.embed([r[2] for r in rows], input_type="passage")
        async with connection() as conn, conn.cursor() as cur:
            await cur.executemany(
                "insert into chunks (session_id, document_id, page, ord, text, embedding) "
                "values (%s, %s, %s, %s, %s, %s)",
                [(session_id, document_id, p, o, t, e) for (p, o, t), e in zip(rows, embeddings, strict=True)],
            )
            await cur.execute(
                "update documents set status='ready', concepts_status='extracting' where id=%s",
                (document_id,),
            )
    except Exception as e:
        log.exception("indexing failed")
        async with connection() as conn:
            await conn.execute(
                "update documents set status='failed', concepts_status='failed', error=%s where id=%s",
                (str(e)[:500], document_id),
            )
        return

    try:
        await extract_concepts(session_id, document_id, pages, model)
        status = "ready"
    except Exception:
        log.exception("concept extraction failed")
        status = "failed"
    async with connection() as conn:
        await conn.execute("update documents set concepts_status=%s where id=%s", (status, document_id))


def sections(pages: list[str], max_chars: int, max_sections: int) -> list[list[dict]]:
    """Group consecutive pages into sections of at most ~max_chars, spread over the document."""
    groups, cur, size = [], [], 0
    for i, text in enumerate(pages, start=1):
        if not text.strip():
            continue
        text = text[:max_chars]
        if cur and size + len(text) > max_chars:
            groups.append(cur)
            cur, size = [], 0
        cur.append({"page": i, "text": text})
        size += len(text)
    if cur:
        groups.append(cur)
    if len(groups) <= max_sections:
        return groups
    step = len(groups) / max_sections
    return [groups[int(i * step)] for i in range(max_sections)]


async def extract_concepts(
    session_id: uuid.UUID, document_id: uuid.UUID, pages: list[str], model: str | None = None
) -> None:
    s = get_settings()
    provider = get_provider()
    for section in sections(pages, s.extract_section_chars, s.extract_max_sections):
        raw = await provider.chat(
            prompts.extraction_messages(section), task="extract", context={"pages": section}, model=model
        )
        try:
            data = parse_json(raw)
        except ValueError:
            log.warning("extraction returned invalid JSON; skipping section")
            continue
        valid_pages = {p["page"] for p in section}
        async with connection() as conn:
            ids: dict[str, int] = {}
            for c in data.get("concepts", [])[:15]:
                name = str(c.get("name", "")).strip()[:120]
                if not name:
                    continue
                cpages = [int(p) for p in c.get("pages", []) if str(p).isdigit() and int(p) in valid_pages]
                row = await (
                    await conn.execute(
                        "insert into concepts (session_id, document_id, name, summary, pages) "
                        "values (%s, %s, %s, %s, %s) "
                        "on conflict (session_id, name) do update set "
                        "pages = (select array(select distinct unnest(concepts.pages || excluded.pages))) "
                        "returning id",
                        (session_id, document_id, name, str(c.get("summary", ""))[:600], cpages),
                    )
                ).fetchone()
                ids[name.lower()] = row["id"]
            for q in data.get("questions", [])[:15]:
                prompt = str(q.get("question", "")).strip()[:600]
                if not prompt:
                    continue
                qpages = [int(p) for p in q.get("pages", []) if str(p).isdigit() and int(p) in valid_pages]
                await conn.execute(
                    "insert into questions (session_id, document_id, concept_id, prompt, reference_answer, pages, difficulty) "
                    "values (%s, %s, %s, %s, %s, %s, %s)",
                    (
                        session_id,
                        document_id,
                        ids.get(str(q.get("concept", "")).strip().lower()),
                        prompt,
                        str(q.get("reference_answer", ""))[:1500],
                        qpages,
                        int(q.get("difficulty", 2)) if str(q.get("difficulty", "")).isdigit() else 2,
                    ),
                )
