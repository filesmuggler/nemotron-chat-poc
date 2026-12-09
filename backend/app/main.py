from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from contextlib import asynccontextmanager, suppress
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import prompts, tools
from .config import get_settings
from .db import close_db, connection, init_db
from .ingest import IngestError, extract_pages, ingest_document
from .providers import get_provider
from .security import create_session, current_session, limiter

log = logging.getLogger("studylab")
logging.basicConfig(level=logging.INFO)

_background: set[asyncio.Task] = set()


def spawn(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)
    return task


async def _retention_loop() -> None:
    """Delete idle sessions (and, via cascade, their documents and learning state)."""
    s = get_settings()
    while True:
        try:
            async with connection() as conn:
                cur = await conn.execute(
                    "delete from study_sessions where last_seen_at < now() - make_interval(hours => %s)",
                    (s.session_ttl_hours,),
                )
                if cur.rowcount:
                    log.info("retention: deleted %s idle sessions", cur.rowcount)
        except Exception:
            log.exception("retention sweep failed")
        await asyncio.sleep(3600)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    sweeper = spawn(_retention_loop())
    yield
    sweeper.cancel()
    for t in list(_background):
        t.cancel()
    with suppress(Exception):
        await asyncio.gather(*_background, return_exceptions=True)
    await close_db()


app = FastAPI(title="StudyLab API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


# ------------------------------------------------------------------ sessions


@app.get("/api/health")
async def health():
    s = get_settings()
    return {"ok": True, "provider": s.provider, "chat_model": s.chat_model, "tutor_config": s.tutor_config}


def model_label(model_id: str) -> str:
    name = model_id.split("/")[-1].replace("-", " ")
    return " ".join(w.upper() if any(ch.isdigit() for ch in w) or len(w) <= 2 else w.capitalize() for w in name.split())


@app.get("/api/models")
async def list_models():
    s = get_settings()
    return {
        "default": s.chat_model,
        "models": [{"id": m, "label": model_label(m)} for m in s.allowed_chat_models],
    }


@app.post("/api/sessions")
async def new_session(request: Request):
    limiter.check(f"session:{client_ip(request)}", get_settings().session_rate_per_hour, 3600)
    sid, token = await create_session()
    return {"session_id": str(sid), "token": token, "ttl_hours": get_settings().session_ttl_hours}


@app.get("/api/session")
async def get_session(sess=Depends(current_session)):
    return {
        "session_id": str(sess["id"]),
        "tutor_config": sess["tutor_config"],
        "chat_model": sess["chat_model"],
        "created_at": sess["created_at"],
    }


class SessionPatch(BaseModel):
    chat_model: str


@app.patch("/api/session")
async def update_session(body: SessionPatch, sess=Depends(current_session)):
    if body.chat_model not in get_settings().allowed_chat_models:
        raise HTTPException(400, "This model is not enabled on this server.")
    async with connection() as conn:
        await conn.execute("update study_sessions set chat_model=%s where id=%s", (body.chat_model, sess["id"]))
    return {"chat_model": body.chat_model}


@app.delete("/api/session")
async def delete_session(sess=Depends(current_session)):
    async with connection() as conn:
        await conn.execute("delete from study_sessions where id=%s", (sess["id"],))
    return {"deleted": True}


# ------------------------------------------------------------------ documents


@app.post("/api/documents")
async def upload_document(file: UploadFile, sess=Depends(current_session)):
    s = get_settings()
    sid = sess["id"]
    limiter.check(f"upload:{sid}", s.upload_rate_per_hour, 3600)
    async with connection() as conn:
        n = (await (await conn.execute("select count(*) as n from documents where session_id=%s", (sid,))).fetchone())[
            "n"
        ]
    if n >= s.max_documents_per_session:
        raise HTTPException(400, f"A session can hold at most {s.max_documents_per_session} documents.")

    max_bytes = s.max_upload_mb * 1024 * 1024
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(413, f"File is larger than {s.max_upload_mb} MB.")
    if not data.startswith(b"%PDF-"):
        raise HTTPException(415, "Only PDF files are supported.")
    try:
        pages = await asyncio.to_thread(extract_pages, data, s.max_pages)
    except IngestError as e:
        raise HTTPException(422, str(e)) from e

    filename = re.sub(r"[^\w.\- ()]", "_", file.filename or "document.pdf")[:120]
    doc_id = uuid.uuid4()
    async with connection() as conn:
        await conn.execute(
            "insert into documents (id, session_id, filename, page_count) values (%s, %s, %s, %s)",
            (doc_id, sid, filename, len(pages)),
        )
    # The raw PDF is not stored: only extracted text, chunks and derived learning data.
    spawn(ingest_document(sid, doc_id, pages, sess["chat_model"]))
    return {"id": str(doc_id), "filename": filename, "page_count": len(pages), "status": "processing"}


@app.get("/api/documents")
async def list_documents(sess=Depends(current_session)):
    async with connection() as conn:
        rows = await (
            await conn.execute(
                "select d.id, d.filename, d.page_count, d.status, d.concepts_status, d.error, d.created_at, "
                "(select count(*) from concepts c where c.document_id=d.id) as concept_count, "
                "(select count(*) from questions q where q.document_id=d.id) as question_count "
                "from documents d where d.session_id=%s order by d.created_at",
                (sess["id"],),
            )
        ).fetchall()
    return [dict(r, id=str(r["id"])) for r in rows]


@app.delete("/api/documents/{doc_id}")
async def delete_document(doc_id: uuid.UUID, sess=Depends(current_session)):
    async with connection() as conn:
        cur = await conn.execute("delete from documents where id=%s and session_id=%s", (doc_id, sess["id"]))
    if not cur.rowcount:
        raise HTTPException(404, "Document not found")
    return {"deleted": True}


@app.get("/api/documents/{doc_id}/pages/{page}")
async def get_page(doc_id: uuid.UUID, page: int, sess=Depends(current_session)):
    """Text of one page, for showing a citation in context."""
    async with connection() as conn:
        rows = await (
            await conn.execute(
                "select c.text, d.filename from chunks c join documents d on d.id=c.document_id "
                "where c.document_id=%s and c.session_id=%s and c.page=%s order by c.ord",
                (doc_id, sess["id"], page),
            )
        ).fetchall()
    if not rows:
        raise HTTPException(404, "Page not found")
    return {"filename": rows[0]["filename"], "page": page, "chunks": [r["text"] for r in rows]}


# ------------------------------------------------------------------ chat


class ChatIn(BaseModel):
    message: str = Field(min_length=1)
    mode: Literal["explain", "socratic"] = "explain"


def sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


@app.get("/api/messages")
async def list_messages(sess=Depends(current_session)):
    async with connection() as conn:
        return await (
            await conn.execute(
                "select id, role, mode, content, citations, model, created_at from messages "
                "where session_id=%s order by id desc limit 100",
                (sess["id"],),
            )
        ).fetchall()


@app.post("/api/chat")
async def chat(body: ChatIn, sess=Depends(current_session)):
    s = get_settings()
    sid, config, model = sess["id"], sess["tutor_config"], sess["chat_model"]
    if len(body.message) > s.max_message_chars:
        raise HTTPException(413, f"Message is longer than {s.max_message_chars} characters.")
    limiter.check(f"chat:{sid}", s.chat_rate_per_minute, 60)

    async with connection() as conn:
        history = list(
            reversed(
                await (
                    await conn.execute(
                        "select role, content from messages where session_id=%s order by id desc limit 10",
                        (sid,),
                    )
                ).fetchall()
            )
        )
        await conn.execute(
            "insert into messages (session_id, role, mode, content) values (%s, 'user', %s, %s)",
            (sid, body.mode, body.message),
        )

    # Short follow-ups ("why?") retrieve better with the previous turn as context.
    query = body.message
    if len(query) < 60 and history:
        query = f"{history[-1]['content'][:500]}\n{query}"
    sources = await tools.search_materials(sid, query)
    concepts = await tools.list_concepts(sid) if config in ("rag_tools", "full") else None
    progress = await tools.get_student_progress(sid) if config == "full" else None
    messages = prompts.tutor_messages(body.mode, history, body.message, sources, concepts, progress)
    public = tools.public_sources(sources)

    async def stream():
        yield sse("sources", public)
        parts: list[str] = []
        try:
            async for delta in get_provider().chat_stream(
                messages, task=body.mode, context={"sources": sources, "question": body.message}, model=model
            ):
                parts.append(delta)
                yield sse("token", {"t": delta})
        except Exception:
            log.exception("chat stream failed")
            yield sse(
                "error", {"message": f"{model_label(model)} is unavailable right now. Try again or pick another model."}
            )
        text = "".join(parts).strip()
        if not text:
            return
        cited = sorted(set(re.findall(r"\[S(\d+)\]", text)), key=int)
        used = [p for p in public if p["id"][1:] in cited]
        async with connection() as conn:
            row = await (
                await conn.execute(
                    "insert into messages (session_id, role, mode, content, citations, model) "
                    "values (%s, 'assistant', %s, %s, %s, %s) returning id",
                    (sid, body.mode, text, json.dumps(used), model),
                )
            ).fetchone()
        yield sse("done", {"message_id": row["id"], "cited": [p["id"] for p in used], "model": model})

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


# ------------------------------------------------------------------ oral exam + progress


class NextQuestionIn(BaseModel):
    concept_id: int | None = None


class AnswerIn(BaseModel):
    question_id: int
    answer: str = Field(min_length=1)


@app.post("/api/exam/next")
async def exam_next(body: NextQuestionIn, sess=Depends(current_session)):
    limiter.check(f"chat:{sess['id']}", get_settings().chat_rate_per_minute, 60)
    q = await tools.get_next_question(sess["id"], body.concept_id, sess["chat_model"])
    if not q:
        raise HTTPException(409, "Upload a PDF first; questions are generated from your material.")
    return q


@app.post("/api/exam/answer")
async def exam_answer(body: AnswerIn, sess=Depends(current_session)):
    s = get_settings()
    if len(body.answer) > s.max_message_chars:
        raise HTTPException(413, "Answer is too long.")
    limiter.check(f"chat:{sess['id']}", s.chat_rate_per_minute, 60)
    try:
        return await tools.evaluate_answer(sess["id"], body.question_id, body.answer, sess["chat_model"])
    except LookupError as e:
        raise HTTPException(404, str(e)) from e


@app.get("/api/progress")
async def progress(sess=Depends(current_session)):
    return await tools.get_student_progress(sess["id"])


@app.post("/api/summary")
async def summary(sess=Depends(current_session)):
    limiter.check(f"chat:{sess['id']}", get_settings().chat_rate_per_minute, 60)
    return {"markdown": await tools.session_summary(sess["id"], sess["chat_model"])}
