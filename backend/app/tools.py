"""Tutor tools shared by the text chat and (later) the voice pipeline.

search_materials, get_student_progress, get_next_question, evaluate_answer,
record_mistake, session_summary.
"""

from __future__ import annotations

import logging
import re
import uuid

from . import prompts
from .config import get_settings
from .db import connection
from .providers import get_provider, parse_json

log = logging.getLogger(__name__)

MASTERY_ALPHA = 0.4  # weight of the newest score in the mastery moving average


async def search_materials(session_id: uuid.UUID, query: str, top_k: int | None = None) -> list[dict]:
    s = get_settings()
    provider = get_provider()
    top_k = top_k or s.retrieve_top_k
    [qvec] = await provider.embed([query], input_type="query")
    # Exact cosine search scoped to the session: sessions hold few documents, and an ANN
    # index with a session filter can silently return too few rows.
    async with connection() as conn:
        rows = await (
            await conn.execute(
                "select c.id, c.page, c.text, d.filename, d.id as document_id, "
                "1 - (c.embedding <=> %s::vector) as similarity "
                "from chunks c join documents d on d.id = c.document_id "
                "where c.session_id = %s order by c.embedding <=> %s::vector limit %s",
                (qvec, session_id, qvec, s.retrieve_candidates),
            )
        ).fetchall()
    if not rows:
        return []
    if s.rerank_enabled and len(rows) > top_k:
        try:
            order = await provider.rerank(query, [r["text"] for r in rows])
            rows = [rows[i] for i in order]
        except Exception:
            log.warning("rerank failed; falling back to vector order", exc_info=True)
    return [
        {
            "chunk_id": r["id"],
            "document_id": str(r["document_id"]),
            "filename": r["filename"],
            "page": r["page"],
            "text": r["text"],
            "similarity": round(float(r["similarity"]), 4),
        }
        for r in rows[:top_k]
    ]


async def list_concepts(session_id: uuid.UUID) -> list[dict]:
    async with connection() as conn:
        return await (
            await conn.execute(
                "select id, name, summary, pages, mastery, attempts from concepts where session_id=%s order by id",
                (session_id,),
            )
        ).fetchall()


async def get_student_progress(session_id: uuid.UUID) -> dict:
    async with connection() as conn:
        concepts = await (
            await conn.execute(
                "select id, name, summary, pages, mastery, attempts from concepts "
                "where session_id=%s order by attempts > 0 desc, mastery asc, id",
                (session_id,),
            )
        ).fetchall()
        mistakes = await (
            await conn.execute(
                "select m.id, m.misconception, m.count, m.last_seen_at, c.name as concept "
                "from mistakes m left join concepts c on c.id = m.concept_id "
                "where m.session_id=%s order by m.count desc, m.last_seen_at desc limit 20",
                (session_id,),
            )
        ).fetchall()
        stats = await (
            await conn.execute(
                "select count(*) as attempts, coalesce(avg(score), 0) as avg_score, "
                "count(*) filter (where verdict='correct') as correct "
                "from attempts where session_id=%s",
                (session_id,),
            )
        ).fetchone()
    for c in concepts:
        c["status"] = (
            "untested"
            if c["attempts"] == 0
            else "mastered"
            if c["mastery"] >= 0.8
            else "learning"
            if c["mastery"] >= 0.4
            else "gap"
        )
    tested = [c for c in concepts if c["attempts"] > 0]
    return {
        "concepts": concepts,
        "weak": sorted(tested, key=lambda c: c["mastery"])[:5],
        "mistakes": mistakes,
        "stats": {
            "attempts": stats["attempts"],
            "avg_score": round(float(stats["avg_score"]), 3),
            "correct": stats["correct"],
        },
    }


async def get_next_question(
    session_id: uuid.UUID, concept_id: int | None = None, model: str | None = None
) -> dict | None:
    """Pick the next oral-exam question, preferring weak/untested concepts and repeated mistakes."""
    async with connection() as conn:
        row = await (
            await conn.execute(
                "select q.id, q.prompt, q.pages, q.concept_id, c.name as concept, d.filename "
                "from questions q left join concepts c on c.id = q.concept_id "
                "left join documents d on d.id = q.document_id "
                "left join (select concept_id, sum(count) as n from mistakes where session_id=%s "
                "           group by concept_id) m on m.concept_id = q.concept_id "
                "where q.session_id=%s and (%s::bigint is null or q.concept_id = %s::bigint) "
                "order by q.times_asked asc, "
                "  coalesce(c.mastery, 0) - 0.15 * coalesce(m.n, 0) asc, "
                "  coalesce(q.last_asked_at, 'epoch') asc, random() "
                "limit 1",
                (session_id, session_id, concept_id, concept_id),
            )
        ).fetchone()
        if row:
            await conn.execute(
                "update questions set times_asked = times_asked + 1, last_asked_at = now() where id=%s",
                (row["id"],),
            )
            return dict(row)
    return await _generate_question(session_id, concept_id, model)


async def _generate_question(session_id: uuid.UUID, concept_id: int | None, model: str | None) -> dict | None:
    """Fallback when extraction has not produced questions yet: write one from the material."""
    focus = None
    async with connection() as conn:
        if concept_id is not None:
            c = await (
                await conn.execute("select name from concepts where id=%s and session_id=%s", (concept_id, session_id))
            ).fetchone()
            focus = c["name"] if c else None
        sample = None
        if not focus:
            sample = await (
                await conn.execute(
                    "select c.page, c.text, d.filename, d.id as document_id from chunks c "
                    "join documents d on d.id = c.document_id where c.session_id=%s "
                    "order by length(c.text) > 200 desc, random() limit 1",
                    (session_id,),
                )
            ).fetchone()
    if focus:
        sources = await search_materials(session_id, focus, top_k=3)
    elif sample:
        sources = [dict(sample, document_id=str(sample["document_id"]))]
    else:
        return None
    if not sources:
        return None
    raw = await get_provider().chat(
        prompts.question_messages(sources, focus), task="question", context={"sources": sources}, model=model
    )
    data = parse_json(raw)
    async with connection() as conn:
        row = await (
            await conn.execute(
                "insert into questions (session_id, document_id, concept_id, prompt, reference_answer, pages, times_asked, last_asked_at) "
                "values (%s, %s, %s, %s, %s, %s, 1, now()) returning id, prompt, pages, concept_id",
                (
                    session_id,
                    sources[0]["document_id"],
                    concept_id,
                    str(data["question"])[:600],
                    str(data.get("reference_answer", ""))[:1500],
                    sorted({s["page"] for s in sources}),
                ),
            )
        ).fetchone()
    return dict(row, concept=focus or data.get("concept"), filename=sources[0]["filename"])


def misconception_key(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))[:200]


async def record_mistake(session_id: uuid.UUID, concept_id: int | None, misconception: str, evidence: str) -> dict:
    """Upsert a misconception; repeated occurrences increment its count."""
    async with connection() as conn:
        return await (
            await conn.execute(
                "insert into mistakes (session_id, concept_id, misconception, key, evidence) "
                "values (%s, %s, %s, %s, %s) "
                "on conflict (session_id, key) do update set count = mistakes.count + 1, "
                "last_seen_at = now(), evidence = excluded.evidence "
                "returning id, misconception, count",
                (session_id, concept_id, misconception[:300], misconception_key(misconception), evidence[:1000]),
            )
        ).fetchone()


async def evaluate_answer(session_id: uuid.UUID, question_id: int, answer: str, model: str | None = None) -> dict:
    async with connection() as conn:
        q = await (
            await conn.execute(
                "select q.id, q.prompt, q.reference_answer, q.concept_id, c.name as concept "
                "from questions q left join concepts c on c.id = q.concept_id "
                "where q.id=%s and q.session_id=%s",
                (question_id, session_id),
            )
        ).fetchone()
        if not q:
            raise LookupError("question not found")
        known = [
            r["misconception"]
            for r in await (
                await conn.execute(
                    "select misconception from mistakes where session_id=%s order by count desc limit 15",
                    (session_id,),
                )
            ).fetchall()
        ]
    sources = await search_materials(session_id, f"{q['prompt']}\n{q['reference_answer']}", top_k=4)
    raw = await get_provider().chat(
        prompts.evaluate_messages(q["prompt"], q["reference_answer"], answer, sources, known),
        task="evaluate",
        context={
            "reference_answer": q["reference_answer"],
            "answer": answer,
            "concept": q["concept"],
            "sources": sources,
        },
        model=model,
    )
    data = parse_json(raw)
    score = min(1.0, max(0.0, float(data.get("score", 0))))
    verdict = (
        data.get("verdict")
        if data.get("verdict") in ("correct", "partial", "incorrect")
        else ("correct" if score >= 0.8 else "partial" if score >= 0.4 else "incorrect")
    )
    misconception = (data.get("misconception") or "").strip() or None

    mistake = None
    if misconception:
        mistake = await record_mistake(session_id, q["concept_id"], misconception, answer)
    async with connection() as conn:
        await conn.execute(
            "insert into attempts (session_id, question_id, concept_id, answer, score, verdict, feedback, misconception, model) "
            "values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                session_id,
                q["id"],
                q["concept_id"],
                answer,
                score,
                verdict,
                str(data.get("feedback", "")),
                misconception,
                model,
            ),
        )
        if q["concept_id"]:
            await conn.execute(
                "update concepts set attempts = attempts + 1, mastery = case when attempts = 0 then %s "
                "else (1 - %s) * mastery + %s * %s end where id=%s",
                (score, MASTERY_ALPHA, MASTERY_ALPHA, score, q["concept_id"]),
            )
    return {
        "question_id": q["id"],
        "concept": q["concept"],
        "score": score,
        "verdict": verdict,
        "feedback": str(data.get("feedback", "")),
        "misconception": misconception,
        "repeated_misconception": bool(mistake and mistake["count"] > 1),
        "misconception_count": mistake["count"] if mistake else 0,
        "correct_explanation": str(data.get("correct_explanation", "")),
        "follow_up_question": data.get("follow_up_question"),
        "sources": public_sources(sources),
        "model": model,
    }


def public_sources(sources: list[dict]) -> list[dict]:
    return [
        {
            "id": f"S{i}",
            "document_id": s["document_id"],
            "filename": s["filename"],
            "page": s["page"],
            "excerpt": s["text"][:700],
        }
        for i, s in enumerate(sources, start=1)
    ]


async def session_summary(session_id: uuid.UUID, model: str | None = None) -> str:
    progress = await get_student_progress(session_id)
    async with connection() as conn:
        attempts = await (
            await conn.execute(
                "select a.score, a.verdict, a.misconception, q.prompt as question, c.name as concept "
                "from attempts a left join questions q on q.id=a.question_id "
                "left join concepts c on c.id=a.concept_id where a.session_id=%s order by a.id",
                (session_id,),
            )
        ).fetchall()
    data = {
        "stats": progress["stats"],
        "concepts": [
            {"name": c["name"], "mastery": round(c["mastery"], 2), "attempts": c["attempts"], "status": c["status"]}
            for c in progress["concepts"]
        ],
        "misconceptions": [{"text": m["misconception"], "count": m["count"]} for m in progress["mistakes"]],
        "attempts": attempts[-40:],
    }
    return await get_provider().chat(
        prompts.summary_messages(data),
        task="summary",
        context={
            "attempts": progress["stats"]["attempts"],
            "strong": [c["name"] for c in progress["concepts"] if c["status"] == "mastered"],
            "weak": [c["name"] for c in progress["concepts"] if c["status"] in ("gap", "learning")],
        },
        model=model,
    )
