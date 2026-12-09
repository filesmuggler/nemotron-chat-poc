from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from pgvector.psycopg import register_vector_async
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from .config import get_settings

SCHEMA = """
create extension if not exists vector;

create table if not exists study_sessions (
    id uuid primary key,
    token_hash text not null,
    tutor_config text not null,
    created_at timestamptz not null default now(),
    last_seen_at timestamptz not null default now()
);
create unique index if not exists sessions_token_idx on study_sessions(token_hash);

create table if not exists documents (
    id uuid primary key,
    session_id uuid not null references study_sessions(id) on delete cascade,
    filename text not null,
    page_count int not null default 0,
    status text not null default 'processing',      -- processing | ready | failed
    concepts_status text not null default 'pending', -- pending | extracting | ready | failed
    error text,
    created_at timestamptz not null default now()
);

create table if not exists chunks (
    id bigserial primary key,
    session_id uuid not null references study_sessions(id) on delete cascade,
    document_id uuid not null references documents(id) on delete cascade,
    page int not null,
    ord int not null,
    text text not null,
    embedding vector({dim}) not null
);
create index if not exists chunks_session_idx on chunks(session_id);

create table if not exists concepts (
    id bigserial primary key,
    session_id uuid not null references study_sessions(id) on delete cascade,
    document_id uuid references documents(id) on delete cascade,
    name text not null,
    summary text not null default '',
    pages int[] not null default '{{}}',
    mastery real not null default 0,
    attempts int not null default 0,
    unique (session_id, name)
);

create table if not exists questions (
    id bigserial primary key,
    session_id uuid not null references study_sessions(id) on delete cascade,
    document_id uuid references documents(id) on delete cascade,
    concept_id bigint references concepts(id) on delete cascade,
    prompt text not null,
    reference_answer text not null default '',
    pages int[] not null default '{{}}',
    difficulty int not null default 2,
    times_asked int not null default 0,
    last_asked_at timestamptz
);

create table if not exists attempts (
    id bigserial primary key,
    session_id uuid not null references study_sessions(id) on delete cascade,
    question_id bigint references questions(id) on delete set null,
    concept_id bigint references concepts(id) on delete set null,
    answer text not null,
    score real not null,
    verdict text not null,
    feedback text not null,
    misconception text,
    created_at timestamptz not null default now()
);

create table if not exists mistakes (
    id bigserial primary key,
    session_id uuid not null references study_sessions(id) on delete cascade,
    concept_id bigint references concepts(id) on delete cascade,
    misconception text not null,
    key text not null,
    evidence text not null default '',
    count int not null default 1,
    last_seen_at timestamptz not null default now(),
    unique (session_id, key)
);

create table if not exists messages (
    id bigserial primary key,
    session_id uuid not null references study_sessions(id) on delete cascade,
    role text not null,
    mode text not null,
    content text not null,
    citations jsonb not null default '[]',
    created_at timestamptz not null default now()
);
create index if not exists messages_session_idx on messages(session_id, id);

alter table study_sessions add column if not exists chat_model text;
alter table messages add column if not exists model text;
alter table attempts add column if not exists model text;
"""

_pool: AsyncConnectionPool | None = None


async def _configure(conn: AsyncConnection) -> None:
    await register_vector_async(conn)


async def init_db() -> None:
    global _pool
    settings = get_settings()
    # The vector type must exist before connections register it.
    async with await AsyncConnection.connect(settings.database_url, autocommit=True) as conn:
        await conn.execute(SCHEMA.format(dim=settings.embed_dim))
    _pool = AsyncConnectionPool(
        settings.database_url,
        min_size=1,
        max_size=10,
        configure=_configure,
        kwargs={"row_factory": dict_row},
        open=False,
    )
    await _pool.open()


async def close_db() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


@asynccontextmanager
async def connection() -> AsyncIterator[AsyncConnection]:
    assert _pool is not None, "database not initialised"
    async with _pool.connection() as conn:
        yield conn
