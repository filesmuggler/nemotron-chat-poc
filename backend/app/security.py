"""Anonymous session tokens and simple in-memory rate limiting."""

from __future__ import annotations

import hashlib
import secrets
import time
import uuid
from collections import defaultdict, deque

from fastapi import Header, HTTPException

from .config import get_settings
from .db import connection


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create_session() -> tuple[uuid.UUID, str]:
    token = secrets.token_urlsafe(32)
    sid = uuid.uuid4()
    async with connection() as conn:
        await conn.execute(
            "insert into study_sessions (id, token_hash, tutor_config) values (%s, %s, %s)",
            (sid, hash_token(token), get_settings().tutor_config),
        )
    return sid, token


async def current_session(authorization: str = Header(default="")) -> dict:
    """Resolve `Authorization: Bearer <session token>` to a session; every query is scoped by it."""
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "Missing session token")
    async with connection() as conn:
        row = await (
            await conn.execute(
                "update study_sessions set last_seen_at = now() where token_hash=%s "
                "returning id, tutor_config, chat_model, created_at",
                (hash_token(token),),
            )
        ).fetchone()
    if not row:
        raise HTTPException(401, "Session expired or not found")
    s = get_settings()
    if row["chat_model"] not in s.allowed_chat_models:
        row["chat_model"] = s.chat_model
    return row


class RateLimiter:
    """Sliding-window limiter. Per-process; replace with Redis when running >1 worker."""

    def __init__(self) -> None:
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, limit: int, window_s: float) -> None:
        now = time.monotonic()
        q = self.hits[key]
        while q and q[0] <= now - window_s:
            q.popleft()
        if len(q) >= limit:
            retry = int(window_s - (now - q[0])) + 1
            raise HTTPException(429, f"Rate limit reached; try again in {retry}s", headers={"Retry-After": str(retry)})
        q.append(now)


limiter = RateLimiter()
