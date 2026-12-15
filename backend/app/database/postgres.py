"""
PostgreSQL data layer (asyncpg).

All persistence for WebChat goes through the ``Database`` class below. Every
method is plain SQL against the schema in ``schema.sql``; the schema is applied
on startup, so a fresh database (local Postgres or Neon) needs no manual setup.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import asyncpg
from loguru import logger

from app.config import settings

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.utcnow()


def _json_default(value: Any):
    if isinstance(value, datetime):
        return {"$date": value.isoformat()}
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if hasattr(value, "model_dump"):
        return value.model_dump()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _json_object_hook(obj: Dict[str, Any]):
    # Datetimes inside JSONB settings round-trip as {"$date": "<iso>"}.
    if len(obj) == 1 and "$date" in obj:
        try:
            return datetime.fromisoformat(obj["$date"])
        except (TypeError, ValueError):
            return obj
    return obj


def _encode_json(value: Any) -> str:
    return json.dumps(value, default=_json_default)


def _decode_json(text: str) -> Any:
    return json.loads(text, object_hook=_json_object_hook)


def _clean_dsn(dsn: str) -> str:
    """Prepare a connection string for asyncpg.

    * Drops libpq-only options asyncpg does not understand (Neon adds channel_binding).
    * Uses Neon's direct endpoint instead of the "-pooler" one: WebChat keeps its own
      small connection pool, and PgBouncer would drop the schema setting below.
    """
    parts = urlsplit(dsn)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k not in {"channel_binding"}]
    netloc = parts.netloc
    if "-pooler." in netloc and netloc.split("@")[-1].split(":")[0].endswith(".neon.tech"):
        netloc = netloc.replace("-pooler.", ".", 1)
    return urlunsplit(parts._replace(netloc=netloc, query=urlencode(query)))


def _schema_name() -> str:
    """Postgres schema that holds WebChat's tables (keeps them apart from other apps' tables)."""
    name = (settings.DATABASE_SCHEMA or "webchat").strip().lower()
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", name):
        raise RuntimeError(f"DATABASE_SCHEMA '{name}' is not a valid schema name (letters, digits and _ only)")
    return name


def _as_uuid(value: Any) -> Optional[uuid.UUID]:
    if value is None or value == "":
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


def _record(row: Optional[asyncpg.Record]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    data = dict(row)
    for key, value in data.items():
        if isinstance(value, uuid.UUID):
            data[key] = str(value)
    return data


def _affected(status: str) -> int:
    """Row count from an asyncpg command tag such as 'UPDATE 3'."""
    try:
        return int(status.rsplit(" ", 1)[-1])
    except (ValueError, AttributeError):
        return 0


def _like(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class _Where:
    """Collects WHERE conditions and their positional parameters."""

    def __init__(self, args: Optional[List[Any]] = None):
        self.parts: List[str] = []
        self.args: List[Any] = args if args is not None else []

    def param(self, value: Any) -> str:
        self.args.append(value)
        return f"${len(self.args)}"

    def add(self, template: str, *values: Any) -> "_Where":
        self.parts.append(template.format(*[self.param(v) for v in values]))
        return self

    def sql(self) -> str:
        return ("WHERE " + " AND ".join(self.parts)) if self.parts else ""


def _site_filter(where: _Where, column: str, site_id: Optional[str], site_ids: Optional[Sequence[str]]):
    if site_id:
        where.add(f"{column} = {{}}", site_id)
    elif site_ids is not None:
        where.add(f"{column} = ANY({{}}::text[])", list(site_ids))


# Column whitelists for dict-based writes
USER_FIELDS = {
    "email", "name", "password_hash", "role", "owner_id", "assigned_site_ids",
    "must_change_password", "is_active", "created_at", "updated_at",
}
SITE_FIELDS = {
    "name", "url", "status", "user_id", "has_documents", "config",
    "handoff_config", "crawl_schedule", "created_at", "updated_at",
}
QA_FIELDS = {
    "site_id", "question", "answer", "enabled", "use_count", "created_by",
    "source_session_id", "source_message_index", "created_at", "updated_at",
}

USER_COLS = ("id, email, name, password_hash, role, owner_id, assigned_site_ids, "
             "must_change_password, is_active, created_at, updated_at")
SITE_COLS = ("site_id, user_id, name, url, status, has_documents, config, handoff_config, "
             "crawl_schedule, created_at, updated_at")
MESSAGE_COLS = ("message_id, role, content, sources, metadata, response_time_ms, feedback, "
                "feedback_at, qa_pair_id, created_at")
CONV_COLS = ("c.session_id, c.site_id, c.status, c.priority, c.tags, c.unread, c.visitor_name, "
             "c.visitor_email, c.satisfaction_rating, c.first_response_at, c.resolved_at, "
             "c.created_at, c.updated_at")
HANDOFF_COLS = ("handoff_id, session_id, site_id, status, reason, visitor_email, visitor_name, "
                "ai_summary, ai_conversation, assigned_agent_id, assigned_agent_name, "
                "visitor_queue_signals, created_at, updated_at, resolved_at")
QA_COLS = ("id, site_id, question, answer, enabled, use_count, created_by, source_session_id, "
           "source_message_index, created_at, updated_at")
JOB_COLS = ("id, site_id, target_url, status, pages_crawled, pages_indexed, errors, trigger, "
            "created_at, updated_at, completed_at")

DEFAULT_HANDOFF_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "confidence_threshold": 0.3,
    "business_hours": {
        "enabled": False,
        "timezone": "UTC",
        "schedule": {
            "mon": {"enabled": True, "start": "09:00", "end": "17:00"},
            "tue": {"enabled": True, "start": "09:00", "end": "17:00"},
            "wed": {"enabled": True, "start": "09:00", "end": "17:00"},
            "thu": {"enabled": True, "start": "09:00", "end": "17:00"},
            "fri": {"enabled": True, "start": "09:00", "end": "17:00"},
            "sat": {"enabled": False, "start": "09:00", "end": "17:00"},
            "sun": {"enabled": False, "start": "09:00", "end": "17:00"},
        },
        "offline_message": "We're currently offline. Leave your email and we'll get back to you.",
    },
    "auto_suggest_phrases": [
        "I'm not sure",
        "I don't have information",
        "I cannot help with",
        "please contact support",
    ],
}

DEFAULT_CRAWL_SCHEDULE: Dict[str, Any] = {
    "enabled": False,
    "frequency": "weekly",
    "custom_cron": None,
    "max_pages": 50,
    "include_patterns": [],
    "exclude_patterns": [],
    "notify_on_completion": True,
    "last_crawl_at": None,
    "next_crawl_at": None,
}


async def _init_connection(conn: asyncpg.Connection, schema: Optional[str] = None):
    if schema:
        # Set on every new connection: some proxies (Neon) drop search_path sent at startup.
        await conn.execute(f'SET search_path TO "{schema}"')
    for typename in ("jsonb", "json"):
        await conn.set_type_codec(
            typename, encoder=_encode_json, decoder=_decode_json, schema="pg_catalog"
        )


# ---------------------------------------------------------------------------
# Row shaping
# ---------------------------------------------------------------------------

def _user(row) -> Optional[Dict]:
    data = _record(row)
    if data is None:
        return None
    data["_id"] = data["id"]
    data["user_id"] = data["id"]
    data["assigned_site_ids"] = list(data.get("assigned_site_ids") or [])
    return data


def _site(row) -> Optional[Dict]:
    data = _record(row)
    if data is None:
        return None
    data["_id"] = data["site_id"]
    # Optional settings are absent rather than None so callers can use .get(key, default).
    for key in ("handoff_config", "crawl_schedule"):
        if data.get(key) is None:
            data.pop(key, None)
    return data


def _message(row) -> Dict:
    data = _record(row)
    data["timestamp"] = data.pop("created_at")
    for key in ("response_time_ms", "feedback", "feedback_at", "qa_pair_id"):
        if data.get(key) is None:
            data.pop(key, None)
    return data


def _conversation(row) -> Dict:
    data = _record(row)
    data["_id"] = data["session_id"]
    data["tags"] = list(data.get("tags") or [])
    return data


def _note(row) -> Dict:
    return _record(row)


def _handoff_message(row) -> Dict:
    data = _record(row)
    data["timestamp"] = data.pop("created_at")
    return data


def _handoff(row, messages: Optional[List[Dict]] = None) -> Optional[Dict]:
    data = _record(row)
    if data is None:
        return None
    data["_id"] = data["handoff_id"]
    if messages is not None:
        data["messages"] = messages
    return data


def _job(row) -> Optional[Dict]:
    data = _record(row)
    if data is None:
        return None
    data["_id"] = data.pop("id")
    data["errors"] = list(data.get("errors") or [])
    return data


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

class Database:
    """PostgreSQL access for sites, conversations, handoffs and settings."""

    def __init__(self, dsn: Optional[str] = None):
        self._dsn = dsn
        self.pool: Optional[asyncpg.Pool] = None

    # ----------------------------------------------------------- lifecycle

    async def connect(self):
        dsn = self._dsn or settings.DATABASE_URL or settings.POSTGRESQL_URL
        if not dsn:
            raise RuntimeError(
                "DATABASE_URL is not set. Add your PostgreSQL (Neon) connection string to backend/.env."
            )
        self.schema = _schema_name()
        clean = _clean_dsn(dsn)
        self._clean = clean
        # Create the schema first, then open the pool with it as the search path,
        # so every unqualified table name below resolves to WebChat's own tables.
        bootstrap = await asyncpg.connect(clean, statement_cache_size=0)
        try:
            await bootstrap.execute(f'CREATE SCHEMA IF NOT EXISTS "{self.schema}"')
        finally:
            await bootstrap.close()
        self.pool = await asyncpg.create_pool(
            clean,
            min_size=1,
            max_size=10,
            command_timeout=30,
            timeout=15,
            # Neon sleeps after a few idle minutes and drops its side of the connection;
            # close ours first so a question never waits on a dead one
            max_inactive_connection_lifetime=120,
            statement_cache_size=0,
            init=lambda conn: _init_connection(conn, self.schema),
            # The pool runs RESET ALL whenever a connection is returned, so the schema
            # is set again each time a connection is handed out.
            setup=self._use_schema,
        )
        await self.apply_schema()
        logger.info(f"Connected to PostgreSQL (schema: {self.schema})")

    async def _use_schema(self, conn: asyncpg.Connection):
        await conn.execute(f'SET search_path TO "{self.schema}"')

    # ------------------------------------------------- live updates (LISTEN/NOTIFY)

    @property
    def live_channel(self) -> str:
        """NOTIFY channel for live chat events, one per schema so two apps never cross-talk."""
        return f"webchat_live_{self.schema}"

    async def open_listener(self, on_notify, on_lost) -> asyncpg.Connection:
        """A dedicated connection that LISTENs for live chat events (pooled connections reset)."""
        conn = await asyncpg.connect(self._clean, statement_cache_size=0)
        await conn.add_listener(self.live_channel, on_notify)
        conn.add_termination_listener(on_lost)
        return conn

    async def notify(self, payload: str) -> None:
        await self.pool.execute("SELECT pg_notify($1, $2)", self.live_channel, payload)

    async def apply_schema(self):
        sql = SCHEMA_PATH.read_text(encoding="utf-8")
        async with self.pool.acquire() as conn:
            current = await conn.fetchval("SELECT current_schema()")
            if current != self.schema:
                raise RuntimeError(f"Expected schema {self.schema!r} but the connection uses {current!r}")
            await conn.execute(sql)

    async def disconnect(self):
        if self.pool:
            await self.pool.close()
            self.pool = None
            logger.info("Disconnected from PostgreSQL")

    async def ping(self) -> bool:
        return await self.pool.fetchval("SELECT 1") == 1

    # ===================================================== Conversations

    async def save_message(
        self,
        session_id: str,
        role: str,
        content: str,
        sources: List[Dict] = None,
        metadata: Dict = None,
        site_id: str = None,
        response_time_ms: int = None,
    ) -> str:
        """Append a message, creating the conversation on first use."""
        now = _now()
        async with self.pool.acquire() as conn, conn.transaction():
            known_site = None
            if site_id:
                known_site = await conn.fetchval("SELECT site_id FROM sites WHERE site_id = $1", site_id)
            # ON CONFLICT ... DO UPDATE locks the conversation row, so concurrent
            # appends to one session get consecutive positions.
            await conn.execute(
                """
                INSERT INTO conversations (session_id, site_id, created_at, updated_at)
                VALUES ($1, $2, $3, $3)
                ON CONFLICT (session_id) DO UPDATE
                    SET updated_at = EXCLUDED.updated_at,
                        site_id = COALESCE(EXCLUDED.site_id, conversations.site_id)
                """,
                session_id, known_site, now,
            )
            position = await conn.fetchval(
                "SELECT COALESCE(MAX(position) + 1, 0) FROM messages WHERE session_id = $1",
                session_id,
            )
            message_id = f"{session_id}_{position}"
            await conn.execute(
                """
                INSERT INTO messages
                    (message_id, session_id, position, role, content, sources, metadata,
                     response_time_ms, created_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                """,
                message_id, session_id, position, role, content,
                sources or [], metadata or {}, response_time_ms, now,
            )
            if role == "assistant":
                await conn.execute(
                    "UPDATE conversations SET first_response_at = $2 "
                    "WHERE session_id = $1 AND first_response_at IS NULL",
                    session_id, now,
                )
        return message_id

    async def add_message_feedback(self, session_id: str, message_id: str, feedback: str) -> bool:
        status = await self.pool.execute(
            "UPDATE messages SET feedback = $3, feedback_at = $4 "
            "WHERE session_id = $1 AND message_id = $2",
            session_id, message_id, feedback, _now(),
        )
        return _affected(status) > 0

    async def add_feedback_by_index(self, session_id: str, message_index: int, feedback: str) -> bool:
        status = await self.pool.execute(
            "UPDATE messages SET feedback = $3, feedback_at = $4 "
            "WHERE session_id = $1 AND position = $2",
            session_id, message_index, feedback, _now(),
        )
        return _affected(status) > 0

    async def get_conversation_history(self, session_id: str, limit: int = None) -> List[Dict]:
        limit = limit or settings.CONVERSATION_WINDOW_SIZE
        rows = await self.pool.fetch(
            f"""
            SELECT * FROM (
                SELECT {MESSAGE_COLS}, position FROM messages
                WHERE session_id = $1 ORDER BY position DESC LIMIT $2
            ) recent ORDER BY position
            """,
            session_id, limit,
        )
        return [{k: v for k, v in _message(r).items() if k != "position"} for r in rows]

    async def _messages_for(self, conn, session_ids: Sequence[str]) -> Dict[str, List[Dict]]:
        rows = await conn.fetch(
            f"SELECT session_id, {MESSAGE_COLS} FROM messages "
            "WHERE session_id = ANY($1::text[]) ORDER BY session_id, position",
            list(session_ids),
        )
        grouped: Dict[str, List[Dict]] = {sid: [] for sid in session_ids}
        for row in rows:
            msg = _message(row)
            grouped[msg.pop("session_id")].append(msg)
        return grouped

    async def _notes_for(self, conn, session_ids: Sequence[str]) -> Dict[str, List[Dict]]:
        rows = await conn.fetch(
            "SELECT session_id, note_id, content, created_at, updated_at FROM conversation_notes "
            "WHERE session_id = ANY($1::text[]) ORDER BY created_at",
            list(session_ids),
        )
        grouped: Dict[str, List[Dict]] = {sid: [] for sid in session_ids}
        for row in rows:
            note = _note(row)
            grouped[note.pop("session_id")].append(note)
        return grouped

    async def clear_conversation(self, session_id: str) -> bool:
        status = await self.pool.execute("DELETE FROM conversations WHERE session_id = $1", session_id)
        return _affected(status) > 0

    async def get_all_sessions(self, limit: int = 50) -> List[Dict]:
        rows = await self.pool.fetch(
            "SELECT session_id, created_at, updated_at FROM conversations "
            "ORDER BY updated_at DESC LIMIT $1",
            limit,
        )
        return [{**_record(r), "_id": r["session_id"]} for r in rows]

    async def get_conversations_paginated(
        self,
        site_id: str = None,
        site_ids: Optional[List[str]] = None,
        page: int = 1,
        limit: int = 20,
        sort_by: str = "updated_at",
        order: int = -1,
        date_from: datetime = None,
        date_to: datetime = None,
        status: str = None,
        priority: str = None,
        tag: str = None,
    ) -> Tuple[List[Dict], int]:
        where = _Where()
        _site_filter(where, "c.site_id", site_id, site_ids)
        if date_from:
            where.add("c.created_at >= {}", date_from)
        if date_to:
            where.add("c.created_at <= {}", date_to)
        if status:
            where.add("c.status = {}", status)
        if priority:
            where.add("c.priority = {}", priority)
        if tag:
            where.add("{} = ANY(c.tags)", tag)

        sort_column = sort_by if sort_by in {"updated_at", "created_at", "status", "priority"} else "updated_at"
        direction = "ASC" if order == 1 else "DESC"

        total = await self.pool.fetchval(f"SELECT count(*) FROM conversations c {where.sql()}", *where.args)
        limit_p, offset_p = where.param(limit), where.param((page - 1) * limit)
        rows = await self.pool.fetch(
            f"""
            SELECT {CONV_COLS},
                   (SELECT count(*) FROM messages m WHERE m.session_id = c.session_id) AS message_count,
                   COALESCE((SELECT left(m.content, 100) FROM messages m
                             WHERE m.session_id = c.session_id ORDER BY m.position LIMIT 1), '') AS first_message
            FROM conversations c
            {where.sql()}
            ORDER BY c.{sort_column} {direction}
            LIMIT {limit_p} OFFSET {offset_p}
            """,
            *where.args,
        )
        return [_conversation(r) for r in rows], total

    async def get_conversation_full(self, session_id: str) -> Optional[Dict]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(f"SELECT {CONV_COLS} FROM conversations c WHERE c.session_id = $1", session_id)
            if not row:
                return None
            conv = _conversation(row)
            messages = (await self._messages_for(conn, [session_id]))[session_id]
            conv["notes"] = (await self._notes_for(conn, [session_id]))[session_id]
        conv["messages"] = messages

        positive = sum(1 for m in messages if m.get("feedback") == "positive")
        negative = sum(1 for m in messages if m.get("feedback") == "negative")
        response_times = [m["response_time_ms"] for m in messages if m.get("response_time_ms")]
        stats = {
            "message_count": len(messages),
            "user_messages": sum(1 for m in messages if m.get("role") == "user"),
            "assistant_messages": sum(1 for m in messages if m.get("role") == "assistant"),
            "positive_feedback": positive,
            "negative_feedback": negative,
            "avg_response_time_ms": round(sum(response_times) / len(response_times), 2) if response_times else 0,
            "first_response_time_ms": None,
            "resolution_time_ms": None,
        }
        conv["sentiment"] = (
            round((positive - negative) / (positive + negative), 2) if positive + negative else None
        )
        first_user = next((m for m in messages if m.get("role") == "user"), None)
        first_assistant = next((m for m in messages if m.get("role") == "assistant"), None)
        if first_user and first_assistant:
            diff = (first_assistant["timestamp"] - first_user["timestamp"]).total_seconds() * 1000
            stats["first_response_time_ms"] = max(0, int(diff))
        if conv.get("resolved_at") and conv.get("created_at"):
            diff = (conv["resolved_at"] - conv["created_at"]).total_seconds() * 1000
            stats["resolution_time_ms"] = max(0, int(diff))
        conv["stats"] = stats
        return conv

    async def search_conversations(
        self,
        query: str,
        site_id: str = None,
        site_ids: Optional[List[str]] = None,
        page: int = 1,
        limit: int = 20,
    ) -> Tuple[List[Dict], int]:
        """Full-text search over message content (plus substring match for partial words)."""
        where = _Where()
        _site_filter(where, "c.site_id", site_id, site_ids)
        pattern = None
        if query:
            pattern = _like(query)
            where.add(
                "EXISTS (SELECT 1 FROM messages m WHERE m.session_id = c.session_id AND "
                "(to_tsvector('simple', m.content) @@ plainto_tsquery('simple', {}) OR m.content ILIKE {}))",
                query, pattern,
            )
        total = await self.pool.fetchval(f"SELECT count(*) FROM conversations c {where.sql()}", *where.args)

        match_sql = "NULL"
        if pattern:
            match_sql = (
                "(SELECT m.content FROM messages m WHERE m.session_id = c.session_id "
                f"AND m.content ILIKE {where.param(pattern)} ORDER BY m.position LIMIT 1)"
            )
        limit_p, offset_p = where.param(limit), where.param((page - 1) * limit)
        rows = await self.pool.fetch(
            f"""
            SELECT {CONV_COLS},
                   (SELECT count(*) FROM messages m WHERE m.session_id = c.session_id) AS message_count,
                   COALESCE((SELECT left(m.content, 100) FROM messages m
                             WHERE m.session_id = c.session_id ORDER BY m.position LIMIT 1), '') AS first_message,
                   {match_sql} AS match_content
            FROM conversations c
            {where.sql()}
            ORDER BY c.updated_at DESC
            LIMIT {limit_p} OFFSET {offset_p}
            """,
            *where.args,
        )
        results = []
        for row in rows:
            conv = _conversation(row)
            content = conv.pop("match_content") or ""
            snippet = ""
            if query and content:
                idx = content.lower().find(query.lower())
                if idx >= 0:
                    start, end = max(0, idx - 30), min(len(content), idx + len(query) + 30)
                    snippet = "..." + content[start:end] + "..."
            conv["matching_snippet"] = snippet
            results.append(conv)
        return results, total

    async def delete_conversations_bulk(self, session_ids: List[str]) -> int:
        status = await self.pool.execute(
            "DELETE FROM conversations WHERE session_id = ANY($1::text[])", list(session_ids)
        )
        return _affected(status)

    async def get_conversations_for_export(
        self, session_ids: List[str] = None, site_id: str = None
    ) -> List[Dict]:
        where = _Where()
        if session_ids:
            where.add("c.session_id = ANY({}::text[])", list(session_ids))
        elif site_id:
            where.add("c.site_id = {}", site_id)
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                f"SELECT {CONV_COLS} FROM conversations c {where.sql()} ORDER BY c.created_at DESC LIMIT 1000",
                *where.args,
            )
            conversations = [_conversation(r) for r in rows]
            ids = [c["session_id"] for c in conversations]
            messages = await self._messages_for(conn, ids)
            notes = await self._notes_for(conn, ids)
        for conv in conversations:
            conv["messages"] = messages[conv["session_id"]]
            conv["notes"] = notes[conv["session_id"]]
        return conversations

    # ------------------------------------------- conversation management

    async def update_conversation_status(self, session_id: str, status: str) -> bool:
        now = _now()
        result = await self.pool.execute(
            """
            UPDATE conversations
               SET status = $2, updated_at = $3,
                   resolved_at = CASE WHEN $2 IN ('resolved', 'closed') THEN $3 ELSE resolved_at END
             WHERE session_id = $1
            """,
            session_id, status, now,
        )
        return _affected(result) > 0

    async def update_conversation_priority(self, session_id: str, priority: str) -> bool:
        result = await self.pool.execute(
            "UPDATE conversations SET priority = $2, updated_at = $3 WHERE session_id = $1",
            session_id, priority, _now(),
        )
        return _affected(result) > 0

    async def update_conversation_tags(self, session_id: str, tags: list) -> bool:
        result = await self.pool.execute(
            "UPDATE conversations SET tags = $2, updated_at = $3 WHERE session_id = $1",
            session_id, list(tags), _now(),
        )
        return _affected(result) > 0

    async def add_conversation_note(self, session_id: str, content: str) -> dict:
        now = _now()
        async with self.pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                """
                INSERT INTO conversation_notes (session_id, content, created_at, updated_at)
                SELECT $1, $2, $3, $3 WHERE EXISTS (SELECT 1 FROM conversations WHERE session_id = $1)
                RETURNING note_id, content, created_at, updated_at
                """,
                session_id, content, now,
            )
            if row:
                await conn.execute("UPDATE conversations SET updated_at = $2 WHERE session_id = $1", session_id, now)
        if row:
            return _note(row)
        return {"note_id": str(uuid.uuid4()), "content": content, "created_at": now, "updated_at": now}

    async def update_conversation_note(self, session_id: str, note_id: str, content: str) -> bool:
        nid = _as_uuid(note_id)
        if not nid:
            return False
        result = await self.pool.execute(
            "UPDATE conversation_notes SET content = $3, updated_at = $4 WHERE session_id = $1 AND note_id = $2",
            session_id, nid, content, _now(),
        )
        return _affected(result) > 0

    async def delete_conversation_note(self, session_id: str, note_id: str) -> bool:
        nid = _as_uuid(note_id)
        if not nid:
            return False
        result = await self.pool.execute(
            "DELETE FROM conversation_notes WHERE session_id = $1 AND note_id = $2", session_id, nid
        )
        return _affected(result) > 0

    async def update_conversation_visitor(
        self, session_id: str, visitor_name: str = None, visitor_email: str = None
    ) -> bool:
        result = await self.pool.execute(
            """
            UPDATE conversations
               SET visitor_name = COALESCE($2, visitor_name),
                   visitor_email = COALESCE($3, visitor_email),
                   updated_at = $4
             WHERE session_id = $1
            """,
            session_id, visitor_name, visitor_email, _now(),
        )
        return _affected(result) > 0

    async def mark_conversation_read(self, session_id: str) -> bool:
        result = await self.pool.execute("UPDATE conversations SET unread = FALSE WHERE session_id = $1", session_id)
        return _affected(result) > 0

    async def set_conversation_rating(self, session_id: str, rating: int) -> bool:
        result = await self.pool.execute(
            "UPDATE conversations SET satisfaction_rating = $2, updated_at = $3 WHERE session_id = $1",
            session_id, rating, _now(),
        )
        return _affected(result) > 0

    async def auto_close_inactive_conversations(self, days_inactive: int = 7) -> int:
        cutoff = _now() - timedelta(days=days_inactive)
        result = await self.pool.execute(
            "UPDATE conversations SET status = 'closed', resolved_at = $2 "
            "WHERE updated_at < $1 AND status = 'open'",
            cutoff, _now(),
        )
        return _affected(result)

    async def get_message_by_index(self, session_id: str, message_index: int) -> Optional[Dict]:
        row = await self.pool.fetchrow(
            f"SELECT {MESSAGE_COLS} FROM messages WHERE session_id = $1 AND position = $2",
            session_id, message_index,
        )
        return _message(row) if row else None

    async def mark_message_has_qa(self, session_id: str, message_index: int, qa_id: str) -> bool:
        result = await self.pool.execute(
            "UPDATE messages SET qa_pair_id = $3 WHERE session_id = $1 AND position = $2",
            session_id, message_index, qa_id,
        )
        return _affected(result) > 0

    # ============================================================= Pages

    async def save_page(
        self, url: str, title: str, content: str, chunk_count: int = 0, metadata: Dict = None,
        site_id: Optional[str] = None,
    ) -> str:
        await self.pool.execute(
            """
            INSERT INTO pages (url, title, content, chunk_count, metadata, status, last_crawled, site_id)
            VALUES ($1, $2, $3, $4, $5, 'indexed', $6, $7)
            ON CONFLICT (url) DO UPDATE
                SET title = EXCLUDED.title, content = EXCLUDED.content,
                    chunk_count = EXCLUDED.chunk_count, metadata = EXCLUDED.metadata,
                    status = 'indexed', last_crawled = EXCLUDED.last_crawled,
                    site_id = COALESCE(EXCLUDED.site_id, pages.site_id)
            """,
            url, title or "", content or "", chunk_count, metadata or {}, _now(), site_id,
        )
        return url

    async def get_page(self, url: str) -> Optional[Dict]:
        return _record(await self.pool.fetchrow("SELECT * FROM pages WHERE url = $1", url))

    async def get_all_pages(self, status: str = None) -> List[Dict]:
        where = _Where()
        if status:
            where.add("status = {}", status)
        rows = await self.pool.fetch(
            f"SELECT * FROM pages {where.sql()} ORDER BY last_crawled DESC NULLS LAST LIMIT 1000", *where.args
        )
        return [_record(r) for r in rows]

    async def delete_page(self, url: str) -> bool:
        return _affected(await self.pool.execute("DELETE FROM pages WHERE url = $1", url)) > 0

    async def get_page_count(self) -> int:
        return await self.pool.fetchval("SELECT count(*) FROM pages WHERE status = 'indexed'")

    # ======================================================== Crawl jobs

    async def create_crawl_job(self, target_url: str) -> str:
        job_id = await self.pool.fetchval(
            "INSERT INTO crawl_jobs (target_url) VALUES ($1) RETURNING id", target_url
        )
        return str(job_id)

    async def create_scheduled_crawl_job(self, site_id: str, target_url: str, trigger: str = "manual") -> str:
        job_id = await self.pool.fetchval(
            "INSERT INTO crawl_jobs (site_id, target_url, trigger) VALUES ($1, $2, $3) RETURNING id",
            site_id, target_url, trigger,
        )
        return str(job_id)

    async def update_crawl_job(
        self,
        job_id: str,
        status: str = None,
        pages_crawled: int = None,
        pages_indexed: int = None,
        error: str = None,
    ):
        jid = _as_uuid(job_id)
        if not jid:
            return
        await self.pool.execute(
            """
            UPDATE crawl_jobs
               SET status        = COALESCE($2, status),
                   pages_crawled = COALESCE($3, pages_crawled),
                   pages_indexed = COALESCE($4, pages_indexed),
                   errors        = CASE WHEN $5::text IS NULL THEN errors ELSE array_append(errors, $5::text) END,
                   updated_at    = $6,
                   completed_at  = CASE WHEN $2 IN ('completed', 'failed') THEN COALESCE(completed_at, $6)
                                        ELSE completed_at END
             WHERE id = $1
            """,
            jid, status, pages_crawled, pages_indexed, error, _now(),
        )

    async def get_crawl_job(self, job_id: str) -> Optional[Dict]:
        jid = _as_uuid(job_id)
        if not jid:
            return None
        return _job(await self.pool.fetchrow(f"SELECT {JOB_COLS} FROM crawl_jobs WHERE id = $1", jid))

    async def get_latest_crawl_job(self) -> Optional[Dict]:
        return _job(await self.pool.fetchrow(f"SELECT {JOB_COLS} FROM crawl_jobs ORDER BY created_at DESC LIMIT 1"))

    async def get_crawl_job_by_url(self, url: str) -> Optional[Dict]:
        return _job(await self.pool.fetchrow(
            f"SELECT {JOB_COLS} FROM crawl_jobs WHERE target_url = $1 ORDER BY created_at DESC LIMIT 1", url
        ))

    async def get_crawl_history(self, site_id: str, limit: int = 10) -> List[Dict]:
        rows = await self.pool.fetch(
            f"""
            SELECT {JOB_COLS} FROM crawl_jobs j
            WHERE j.site_id = $1 OR j.target_url = (SELECT url FROM sites WHERE site_id = $1)
            ORDER BY j.created_at DESC LIMIT $2
            """,
            site_id, limit,
        )
        history = []
        for row in rows:
            job = _job(row)
            created, completed = job.get("created_at"), job.get("completed_at")
            history.append({
                "job_id": job["_id"],
                "status": job.get("status", "unknown"),
                "pages_crawled": job.get("pages_crawled", 0),
                "pages_indexed": job.get("pages_indexed", 0),
                "errors": job["errors"],
                "trigger": job.get("trigger", "manual"),
                "started_at": created,
                "completed_at": completed,
                "duration_seconds": int((completed - created).total_seconds()) if created and completed else None,
            })
        return history

    async def get_running_crawl_job(self, site_id: str) -> Optional[Dict]:
        return _job(await self.pool.fetchrow(
            f"""
            SELECT {JOB_COLS} FROM crawl_jobs j
            WHERE j.status = 'running'
              AND (j.site_id = $1 OR j.target_url = (SELECT url FROM sites WHERE site_id = $1))
            ORDER BY j.created_at DESC LIMIT 1
            """,
            site_id,
        ))

    # ================================================== Batched crawls (serverless)

    async def create_crawl_progress(
        self, job_id: str, site_id: Optional[str], start_url: str, max_pages: int,
        include_patterns: List[str], exclude_patterns: List[str], self_url: str,
    ):
        await self.pool.execute(
            """
            INSERT INTO crawl_progress (job_id, site_id, start_url, max_pages, include_patterns,
                                        exclude_patterns, queue, self_url, updated_at)
            VALUES ($1, $2, $3, $4, $5, $6, ARRAY[$3], $7, $8)
            """,
            _as_uuid(job_id), site_id, start_url, max_pages, list(include_patterns or []),
            list(exclude_patterns or []), self_url, _now(),
        )

    async def claim_crawl_progress(self, job_id: str, lease_seconds: int) -> Optional[Dict]:
        """Take the next batch of a crawl, unless another batch holds it right now.

        The claim counts as an attempt (``failures`` + 1) until the batch saves its
        progress, so batches the platform kills still count towards giving up.
        Returns the row with a fresh ``lease_token`` that later writes must present.
        """
        now = _now()
        row = await self.pool.fetchrow(
            """
            UPDATE crawl_progress
               SET lease_until = $2, lease_token = $3, failures = failures + 1, updated_at = $4
             WHERE job_id = $1 AND (lease_until IS NULL OR lease_until < $4)
            RETURNING *
            """,
            _as_uuid(job_id), now + timedelta(seconds=lease_seconds), uuid.uuid4().hex, now,
        )
        return dict(row) if row else None

    async def save_crawl_progress(
        self, job_id: str, token: str, *, queue: List[str], visited: List[str], pages_crawled: int,
        pages_indexed: int, failures: int = 0, release: bool = True,
    ) -> bool:
        """Store where the crawl got to; ``release`` lets the next batch take it.

        Returns False when this batch no longer holds the crawl (its lease ran out and
        another batch claimed it), so the caller must stop.
        """
        result = await self.pool.execute(
            """
            UPDATE crawl_progress
               SET queue = $3, visited = $4, sitemap_read = TRUE, pages_crawled = $5,
                   pages_indexed = $6, failures = $7, updated_at = $8,
                   lease_until = CASE WHEN $9 THEN NULL ELSE lease_until END,
                   lease_token = CASE WHEN $9 THEN NULL ELSE lease_token END
             WHERE job_id = $1 AND lease_token = $2
            """,
            _as_uuid(job_id), token, queue, visited, pages_crawled, pages_indexed, failures, _now(), release,
        )
        return _affected(result) > 0

    async def release_crawl_progress(self, job_id: str, token: str):
        """Let the next batch take the crawl now, without waiting for the lease to run out."""
        await self.pool.execute(
            "UPDATE crawl_progress SET lease_until = NULL, lease_token = NULL WHERE job_id = $1 AND lease_token = $2",
            _as_uuid(job_id), token,
        )

    async def finish_crawl_progress(self, job_id: str, token: Optional[str] = None) -> bool:
        """Remove a finished crawl's progress; with a token, only while that batch holds it."""
        if token is None:
            result = await self.pool.execute("DELETE FROM crawl_progress WHERE job_id = $1", _as_uuid(job_id))
        else:
            result = await self.pool.execute(
                "DELETE FROM crawl_progress WHERE job_id = $1 AND lease_token = $2", _as_uuid(job_id), token
            )
        return _affected(result) > 0

    async def get_crawl_progress(self, job_id: str) -> Optional[Dict]:
        row = await self.pool.fetchrow("SELECT * FROM crawl_progress WHERE job_id = $1", _as_uuid(job_id))
        return dict(row) if row else None

    _STALLED = "(lease_until IS NULL OR lease_until < $1) AND updated_at < $2"

    async def get_stalled_crawls(self, idle_seconds: int = 60) -> List[Dict]:
        """Crawls no batch is working on, idle for a while (a batch died or a hand-over was lost)."""
        now = _now()
        rows = await self.pool.fetch(
            f"SELECT job_id, self_url FROM crawl_progress WHERE {self._STALLED}",
            now, now - timedelta(seconds=idle_seconds),
        )
        return [{"job_id": str(r["job_id"]), "self_url": r["self_url"]} for r in rows]

    async def crawl_batch_state(self, job_id: str, idle_seconds: int = 60) -> str:
        """"active", "stalled" (no batch working on it) or "missing" (no progress row)."""
        now = _now()
        row = await self.pool.fetchrow(
            f"SELECT {self._STALLED} AS stalled FROM crawl_progress WHERE job_id = $3",
            now, now - timedelta(seconds=idle_seconds), _as_uuid(job_id),
        )
        if row is None:
            return "missing"
        return "stalled" if row["stalled"] else "active"

    # ================================================== Long-term memory

    async def save_user_memory(self, user_id: str, key: str, value: Any):
        await self.pool.execute(
            """
            INSERT INTO long_term_memory (user_id, memory) VALUES ($1, jsonb_build_object($2::text, $3::jsonb))
            ON CONFLICT (user_id) DO UPDATE
                SET memory = long_term_memory.memory || EXCLUDED.memory,
                    updated_at = (now() AT TIME ZONE 'utc')
            """,
            user_id, key, value,
        )

    async def get_user_memory(self, user_id: str) -> Dict:
        memory = await self.pool.fetchval("SELECT memory FROM long_term_memory WHERE user_id = $1", user_id)
        return memory or {}

    async def clear_user_memory(self, user_id: str) -> bool:
        return _affected(await self.pool.execute("DELETE FROM long_term_memory WHERE user_id = $1", user_id)) > 0

    # ============================================================= Users

    @staticmethod
    def _user_values(data: Dict) -> Dict[str, Any]:
        values = {}
        for key, value in data.items():
            if key not in USER_FIELDS:
                continue
            if key == "owner_id":
                value = _as_uuid(value)
            elif key == "role" and hasattr(value, "value"):
                value = value.value
            elif key == "assigned_site_ids":
                value = list(value or [])
            values[key] = value
        return values

    async def get_user_by_email(self, email: str) -> Optional[Dict]:
        return _user(await self.pool.fetchrow(f"SELECT {USER_COLS} FROM users WHERE lower(email) = lower($1)", email))

    async def get_user_by_id(self, user_id: str) -> Optional[Dict]:
        uid = _as_uuid(user_id)
        if not uid:
            return None
        return _user(await self.pool.fetchrow(f"SELECT {USER_COLS} FROM users WHERE id = $1", uid))

    async def get_user_by_role(self, role: str) -> Optional[Dict]:
        return _user(await self.pool.fetchrow(
            f"SELECT {USER_COLS} FROM users WHERE role = $1 ORDER BY created_at LIMIT 1", role
        ))

    async def create_user(self, user_data: Dict) -> str:
        values = self._user_values(user_data)
        columns = list(values)
        placeholders = ", ".join(f"${i}" for i in range(1, len(columns) + 1))
        user_id = await self.pool.fetchval(
            f"INSERT INTO users ({', '.join(columns)}) VALUES ({placeholders}) RETURNING id",
            *values.values(),
        )
        user_data["user_id"] = str(user_id)
        return str(user_id)

    async def update_user(self, user_id: str, updates: Dict) -> bool:
        uid = _as_uuid(user_id)
        values = self._user_values(updates)
        values.pop("created_at", None)
        values["updated_at"] = _now()
        if not uid:
            return False
        assignments = ", ".join(f"{col} = ${i}" for i, col in enumerate(values, start=2))
        result = await self.pool.execute(
            f"UPDATE users SET {assignments} WHERE id = $1", uid, *values.values()
        )
        return _affected(result) > 0

    async def get_all_users(self) -> List[Dict]:
        rows = await self.pool.fetch(f"SELECT {USER_COLS} FROM users ORDER BY created_at DESC LIMIT 500")
        return [_user(r) for r in rows]

    async def delete_user(self, user_id: str) -> bool:
        uid = _as_uuid(user_id)
        if not uid:
            return False
        return _affected(await self.pool.execute("DELETE FROM users WHERE id = $1", uid)) > 0

    async def list_users_agents_for_owner(self, owner_id: str) -> List[Dict]:
        oid = _as_uuid(owner_id)
        if not oid:
            return []
        rows = await self.pool.fetch(
            f"SELECT {USER_COLS} FROM users WHERE role = 'agent' AND owner_id = $1 ORDER BY created_at DESC LIMIT 200",
            oid,
        )
        return [_user(r) for r in rows]

    async def list_all_agents(self) -> List[Dict]:
        rows = await self.pool.fetch(
            f"SELECT {USER_COLS} FROM users WHERE role = 'agent' ORDER BY created_at DESC LIMIT 500"
        )
        return [_user(r) for r in rows]

    async def transfer_sites_to_user(self, from_user_id: str, to_user_id: str) -> int:
        result = await self.pool.execute(
            "UPDATE sites SET user_id = $2, updated_at = $3 WHERE user_id = $1",
            _as_uuid(from_user_id), _as_uuid(to_user_id), _now(),
        )
        return _affected(result)

    async def transfer_agents_to_user(self, from_owner_id: str, to_owner_id: str) -> int:
        result = await self.pool.execute(
            "UPDATE users SET owner_id = $2, updated_at = $3 WHERE role = 'agent' AND owner_id = $1",
            _as_uuid(from_owner_id), _as_uuid(to_owner_id), _now(),
        )
        return _affected(result)

    # ============================================================= Sites

    @staticmethod
    def _site_values(data: Dict) -> Dict[str, Any]:
        values = {}
        for key, value in data.items():
            if key not in SITE_FIELDS:
                continue
            if key == "user_id":
                value = _as_uuid(value)
            values[key] = value
        return values

    async def list_sites(self, user_id: Optional[str] = None) -> List[Dict]:
        if user_id:
            uid = _as_uuid(user_id)
            if not uid:
                return []
            rows = await self.pool.fetch(
                f"SELECT {SITE_COLS} FROM sites WHERE user_id = $1 ORDER BY created_at DESC LIMIT 100", uid
            )
        else:
            rows = await self.pool.fetch(f"SELECT {SITE_COLS} FROM sites ORDER BY created_at DESC LIMIT 100")
        return [_site(r) for r in rows]

    async def list_sites_by_site_ids(self, site_ids: List[str]) -> List[Dict]:
        if not site_ids:
            return []
        rows = await self.pool.fetch(
            f"SELECT {SITE_COLS} FROM sites WHERE site_id = ANY($1::text[]) ORDER BY created_at DESC LIMIT 100",
            list(site_ids),
        )
        return [_site(r) for r in rows]

    async def get_site(self, site_id: str) -> Optional[Dict]:
        return _site(await self.pool.fetchrow(f"SELECT {SITE_COLS} FROM sites WHERE site_id = $1", site_id))

    async def create_site(self, site_data: Dict) -> str:
        values = self._site_values(site_data)
        values.setdefault("config", {})
        columns = ["site_id", *values]
        placeholders = ", ".join(f"${i}" for i in range(1, len(columns) + 1))
        await self.pool.execute(
            f"INSERT INTO sites ({', '.join(columns)}) VALUES ({placeholders})",
            site_data["site_id"], *values.values(),
        )
        return site_data["site_id"]

    async def update_site(self, site_id: str, updates: Dict) -> bool:
        values = self._site_values(updates)
        values.pop("created_at", None)
        values["updated_at"] = _now()
        assignments = ", ".join(f"{col} = ${i}" for i, col in enumerate(values, start=2))
        result = await self.pool.execute(
            f"UPDATE sites SET {assignments} WHERE site_id = $1", site_id, *values.values()
        )
        return _affected(result) > 0

    async def delete_site(self, site_id: str) -> bool:
        """Delete a site; conversations, documents and handoffs cascade, its page records go too."""
        async with self.pool.acquire() as conn, conn.transaction():
            url = await conn.fetchval("DELETE FROM sites WHERE site_id = $1 RETURNING url", site_id)
            if url is None:
                return False
            await conn.execute(
                # Records saved before pages had a site_id are matched by their address
                """
                DELETE FROM pages WHERE site_id = $1 OR (site_id IS NULL AND (
                    url = $2 OR starts_with(url, $2 || '/') OR starts_with(url, $2 || '?')
                    OR starts_with(url, 'doc://' || $1 || '/')))
                """,
                site_id, url.rstrip("/"),
            )
        return True

    async def count_sites(self, status: Optional[str] = None) -> int:
        if status:
            return await self.pool.fetchval("SELECT count(*) FROM sites WHERE status = $1", status)
        return await self.pool.fetchval("SELECT count(*) FROM sites")

    # ========================================================= Documents

    async def create_document(self, record: Dict) -> str:
        await self.pool.execute(
            """
            INSERT INTO documents (doc_id, site_id, filename, file_type, word_count, char_count,
                                   metadata, status, uploaded_by, uploaded_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
            """,
            record["doc_id"], record["site_id"], record["filename"], record["file_type"],
            record.get("word_count", 0), record.get("char_count", 0), record.get("metadata") or {},
            record.get("status", "processing"), record.get("uploaded_by"), record.get("uploaded_at") or _now(),
        )
        await self.pool.execute(
            "UPDATE sites SET has_documents = TRUE, updated_at = $2 WHERE site_id = $1", record["site_id"], _now()
        )
        return record["doc_id"]

    async def mark_document_indexed(self, doc_id: str, chunks_created: int):
        await self.pool.execute(
            "UPDATE documents SET status = 'indexed', chunks_created = $2, indexed_at = $3, error = NULL "
            "WHERE doc_id = $1",
            doc_id, chunks_created, _now(),
        )

    async def mark_document_failed(self, doc_id: str, error: str):
        await self.pool.execute(
            "UPDATE documents SET status = 'error', error = $2 WHERE doc_id = $1", doc_id, error
        )

    async def list_documents(self, site_id: str) -> List[Dict]:
        rows = await self.pool.fetch(
            "SELECT * FROM documents WHERE site_id = $1 ORDER BY uploaded_at DESC LIMIT 1000", site_id
        )
        return [_record(r) for r in rows]

    async def get_document(self, site_id: str, doc_id: str) -> Optional[Dict]:
        return _record(await self.pool.fetchrow(
            "SELECT * FROM documents WHERE site_id = $1 AND doc_id = $2", site_id, doc_id
        ))

    async def delete_document(self, site_id: str, doc_id: str) -> bool:
        """Delete a document and keep sites.has_documents in step with what remains."""
        async with self.pool.acquire() as conn, conn.transaction():
            result = await conn.execute(
                "DELETE FROM documents WHERE site_id = $1 AND doc_id = $2", site_id, doc_id
            )
            await conn.execute(
                "UPDATE sites SET has_documents = EXISTS (SELECT 1 FROM documents WHERE site_id = $1) "
                "WHERE site_id = $1",
                site_id,
            )
        return _affected(result) > 0

    # =========================================================== Handoff

    async def create_handoff_session(
        self,
        session_id: str,
        site_id: str,
        reason: str = "user_request",
        visitor_email: str = None,
        visitor_name: str = None,
        ai_conversation: List[Dict] = None,
        ai_summary: str = None,
    ) -> Dict:
        row = await self.pool.fetchrow(
            f"""
            INSERT INTO handoff_sessions
                (handoff_id, session_id, site_id, reason, visitor_email, visitor_name, ai_summary, ai_conversation)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            RETURNING {HANDOFF_COLS}
            """,
            str(uuid.uuid4())[:12], session_id, site_id, reason, visitor_email, visitor_name,
            ai_summary, ai_conversation or [],
        )
        return _handoff(row, messages=[])

    async def _handoff_messages(self, conn, handoff_id: str) -> List[Dict]:
        rows = await conn.fetch(
            "SELECT id, role, content, sender_name, created_at FROM handoff_messages "
            "WHERE handoff_id = $1 ORDER BY created_at, id",
            handoff_id,
        )
        return [_handoff_message(r) for r in rows]

    async def get_handoff_session(self, handoff_id: str) -> Optional[Dict]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(f"SELECT {HANDOFF_COLS} FROM handoff_sessions WHERE handoff_id = $1", handoff_id)
            if not row:
                return None
            return _handoff(row, await self._handoff_messages(conn, handoff_id))

    async def get_handoff_by_session(self, session_id: str, active_only: bool = True) -> Optional[Dict]:
        status_sql = "AND status IN ('pending', 'active')" if active_only else ""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT {HANDOFF_COLS} FROM handoff_sessions WHERE session_id = $1 {status_sql} "
                "ORDER BY created_at DESC LIMIT 1",
                session_id,
            )
            if not row:
                return None
            return _handoff(row, await self._handoff_messages(conn, row["handoff_id"]))

    async def bump_handoff_visitor_requeue_pending(self, handoff_id: str) -> None:
        await self.pool.execute(
            "UPDATE handoff_sessions SET visitor_queue_signals = visitor_queue_signals + 1, updated_at = $2 "
            "WHERE handoff_id = $1 AND status = 'pending'",
            handoff_id, _now(),
        )

    async def get_handoff_queue(
        self,
        site_id: Optional[str] = None,
        site_ids: Optional[List[str]] = None,
        status: List[str] = None,
        page: int = 1,
        limit: int = 20,
        agent_queue_user_id: Optional[str] = None,
    ) -> Tuple[List[Dict], int, int, int]:
        """Queue rows plus total, pending and active counts.

        With ``agent_queue_user_id`` (support agents) only unassigned handoffs and
        handoffs assigned to that agent are visible.
        """
        where = _Where()
        if site_ids is not None:
            where.add("h.site_id = ANY({}::text[])", list(site_ids))
        elif site_id:
            where.add("h.site_id = {}", site_id)
        if agent_queue_user_id:
            where.add(
                "(h.assigned_agent_id IS NULL OR h.assigned_agent_id = '' OR h.assigned_agent_id = {})",
                str(agent_queue_user_id),
            )
        statuses = list(status) if status else ["pending", "active"]
        status_p = where.param(statuses)

        counts = await self.pool.fetchrow(
            f"""
            SELECT count(*) FILTER (WHERE h.status = ANY({status_p}::text[])) AS total,
                   count(*) FILTER (WHERE h.status = 'pending')              AS pending,
                   count(*) FILTER (WHERE h.status = 'active')               AS active
              FROM handoff_sessions h {where.sql()}
            """,
            *where.args,
        )

        where.parts.append(f"h.status = ANY({status_p}::text[])")
        limit_p, offset_p = where.param(limit), where.param((page - 1) * limit)
        rows = await self.pool.fetch(
            f"""
            SELECT h.handoff_id, h.session_id, h.site_id, h.status, h.reason, h.visitor_email,
                   h.visitor_name, h.ai_summary, h.assigned_agent_id, h.assigned_agent_name,
                   h.visitor_queue_signals, h.created_at, h.updated_at, h.resolved_at,
                   (SELECT count(*) FROM handoff_messages m WHERE m.handoff_id = h.handoff_id) AS message_count,
                   COALESCE((SELECT left(m.content, 100) FROM handoff_messages m
                             WHERE m.handoff_id = h.handoff_id
                             ORDER BY m.created_at DESC, m.id DESC LIMIT 1), '') AS last_message_preview
              FROM handoff_sessions h
              {where.sql()}
             ORDER BY CASE h.status WHEN 'pending' THEN 0 WHEN 'active' THEN 1
                                    WHEN 'resolved' THEN 2 WHEN 'abandoned' THEN 3 ELSE 99 END,
                      h.updated_at DESC, h.created_at DESC
             LIMIT {limit_p} OFFSET {offset_p}
            """,
            *where.args,
        )
        now = _now()
        handoffs = []
        for row in rows:
            item = _handoff(row)
            item["wait_time_seconds"] = int((now - item["created_at"]).total_seconds())
            handoffs.append(item)
        return handoffs, counts["total"], counts["pending"], counts["active"]

    async def update_handoff_status(
        self, handoff_id: str, status: str, agent_id: str = None, agent_name: str = None
    ) -> Optional[Dict]:
        now = _now()
        result = await self.pool.execute(
            """
            UPDATE handoff_sessions
               SET status = $2, updated_at = $3,
                   assigned_agent_id   = COALESCE($4, assigned_agent_id),
                   assigned_agent_name = COALESCE($5, assigned_agent_name),
                   resolved_at = CASE WHEN $2 = 'resolved' THEN $3 ELSE resolved_at END
             WHERE handoff_id = $1
            """,
            handoff_id, status, now, agent_id, agent_name,
        )
        return await self.get_handoff_session(handoff_id) if _affected(result) else None

    async def assign_handoff_agent(self, handoff_id: str, agent_id: str, agent_name: str) -> Optional[Dict]:
        result = await self.pool.execute(
            "UPDATE handoff_sessions SET assigned_agent_id = $2, assigned_agent_name = $3, updated_at = $4 "
            "WHERE handoff_id = $1",
            handoff_id, agent_id, agent_name, _now(),
        )
        return await self.get_handoff_session(handoff_id) if _affected(result) else None

    async def add_handoff_message(
        self, handoff_id: str, role: str, content: str, sender_name: str = None
    ) -> Optional[Dict]:
        async with self.pool.acquire() as conn, conn.transaction():
            # clock_timestamp() gives each message its own microsecond time, so
            # agents polling with ``since`` never miss a message sent in the same tick.
            row = await conn.fetchrow(
                """
                INSERT INTO handoff_messages (id, handoff_id, role, content, sender_name, created_at)
                SELECT $1, $2, $3, $4, $5, clock_timestamp() AT TIME ZONE 'utc'
                 WHERE EXISTS (SELECT 1 FROM handoff_sessions WHERE handoff_id = $2)
                RETURNING id, role, content, sender_name, created_at
                """,
                str(uuid.uuid4())[:8], handoff_id, role, content, sender_name,
            )
            if row:
                await conn.execute(
                    "UPDATE handoff_sessions SET updated_at = $2 WHERE handoff_id = $1",
                    handoff_id, row["created_at"],
                )
        return _handoff_message(row) if row else None

    async def get_handoff_messages(self, handoff_id: str, since: datetime = None):
        async with self.pool.acquire() as conn:
            head = await conn.fetchrow(
                "SELECT status, assigned_agent_name FROM handoff_sessions WHERE handoff_id = $1", handoff_id
            )
            if not head:
                return []
            where = _Where([handoff_id])
            where.parts.append("handoff_id = $1")
            if since:
                where.add("created_at > {}", since)
            rows = await conn.fetch(
                f"SELECT id, role, content, sender_name, created_at FROM handoff_messages "
                f"{where.sql()} ORDER BY created_at, id",
                *where.args,
            )
        return {
            "messages": [_handoff_message(r) for r in rows],
            "status": head["status"],
            "agent_name": head["assigned_agent_name"],
        }

    async def count_handoffs(self, site_id: Optional[str] = None, status: Optional[str] = None) -> int:
        where = _Where()
        if site_id:
            where.add("site_id = {}", site_id)
        if status:
            where.add("status = {}", status)
        return await self.pool.fetchval(f"SELECT count(*) FROM handoff_sessions {where.sql()}", *where.args)

    # ---------------------------------------------------- business hours

    async def get_site_handoff_config(self, site_id: str) -> Optional[Dict]:
        row = await self.pool.fetchrow("SELECT handoff_config FROM sites WHERE site_id = $1", site_id)
        if not row:
            return None
        return row["handoff_config"] or json.loads(json.dumps(DEFAULT_HANDOFF_CONFIG))

    async def update_site_handoff_config(self, site_id: str, config: Dict) -> bool:
        result = await self.pool.execute(
            "UPDATE sites SET handoff_config = $2, updated_at = $3 WHERE site_id = $1", site_id, config, _now()
        )
        return _affected(result) > 0

    async def check_business_hours(self, site_id: str) -> Dict:
        import pytz

        config = await self.get_site_handoff_config(site_id)
        if not config:
            return {"available": True, "is_within_hours": True}
        bh = config.get("business_hours", {})
        if not bh.get("enabled", False):
            return {"available": True, "is_within_hours": True}
        try:
            tz = pytz.timezone(bh.get("timezone", "UTC"))
        except Exception:
            tz = pytz.UTC
        now = datetime.now(tz)
        day_key = now.strftime("%a").lower()[:3]
        schedule = bh.get("schedule", {})
        day_schedule = schedule.get(day_key, {"enabled": False})
        if not day_schedule.get("enabled", False):
            return {
                "available": False,
                "is_within_hours": False,
                "offline_message": bh.get("offline_message"),
                "next_available": self._find_next_working_day(schedule, day_key),
            }
        try:
            start_h, start_m = map(int, day_schedule.get("start", "09:00").split(":"))
            end_h, end_m = map(int, day_schedule.get("end", "17:00").split(":"))
            start_time = now.replace(hour=start_h, minute=start_m, second=0, microsecond=0)
            end_time = now.replace(hour=end_h, minute=end_m, second=0, microsecond=0)
            if start_time <= now <= end_time:
                return {"available": True, "is_within_hours": True}
            next_available = (
                f"Today at {start_time.strftime('%H:%M')}" if now < start_time
                else self._find_next_working_day(schedule, day_key)
            )
            return {
                "available": False,
                "is_within_hours": False,
                "offline_message": bh.get("offline_message"),
                "next_available": next_available,
            }
        except Exception:
            return {"available": True, "is_within_hours": True}

    @staticmethod
    def _find_next_working_day(schedule: Dict, current_day: str) -> str:
        days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        current_idx = days.index(current_day) if current_day in days else 0
        for i in range(1, 8):
            idx = (current_idx + i) % 7
            day_schedule = schedule.get(days[idx], {})
            if day_schedule.get("enabled", False):
                return f"{names[idx]} at {day_schedule.get('start', '09:00')}"
        return "Unknown"

    # ==================================================== Crawl schedule

    async def get_crawl_schedule(self, site_id: str) -> Optional[Dict]:
        row = await self.pool.fetchrow("SELECT crawl_schedule FROM sites WHERE site_id = $1", site_id)
        if not row:
            return None
        return row["crawl_schedule"] or dict(DEFAULT_CRAWL_SCHEDULE)

    async def update_crawl_schedule(self, site_id: str, schedule_config: Dict) -> bool:
        """Merge the given keys into the site's schedule (other keys are kept)."""
        patch = {**schedule_config, "updated_at": _now()}
        result = await self.pool.execute(
            """
            UPDATE sites
               SET crawl_schedule = COALESCE(crawl_schedule, $3::jsonb) || $2::jsonb,
                   updated_at = $4
             WHERE site_id = $1
            """,
            site_id, patch, DEFAULT_CRAWL_SCHEDULE, _now(),
        )
        return _affected(result) > 0

    async def get_sites_with_schedules(self) -> List[Dict]:
        rows = await self.pool.fetch(
            "SELECT site_id, url, crawl_schedule FROM sites "
            "WHERE (crawl_schedule ->> 'enabled')::boolean IS TRUE"
        )
        return [{**_record(r), "_id": r["site_id"]} for r in rows]

    # ======================================================== White label

    async def get_platform_whitelabel(self) -> Optional[Dict]:
        return await self.pool.fetchval("SELECT value FROM platform_settings WHERE key = 'whitelabel'")

    async def update_platform_whitelabel(self, config: Dict) -> Dict:
        patch = {k: v for k, v in config.items() if k != "type"}
        patch["updated_at"] = _now()
        await self.pool.execute(
            """
            INSERT INTO platform_settings (key, value, updated_at) VALUES ('whitelabel', $1, $2)
            ON CONFLICT (key) DO UPDATE
                SET value = platform_settings.value || EXCLUDED.value, updated_at = EXCLUDED.updated_at
            """,
            patch, _now(),
        )
        return await self.get_platform_whitelabel()

    # ======================================================== AI usage

    async def take_ai_request(self, key: str, day, limit: int) -> bool:
        """Count one AI request for `key` on `day`; False (and nothing counted) once `limit` is reached."""
        used = await self.pool.fetchval(
            """
            INSERT INTO ai_usage (key, day, count) VALUES ($1, $2, 1)
            ON CONFLICT (key, day) DO UPDATE SET count = ai_usage.count + 1
                WHERE ai_usage.count < $3
            RETURNING count
            """,
            key, day, limit,
        )
        return used is not None and used <= limit

    # =========================================================== Q&A

    async def create_qa_pair(self, qa_data: Dict) -> Dict:
        qa_id = qa_data.get("id") or str(uuid.uuid4())
        values = {k: v for k, v in qa_data.items() if k in QA_FIELDS}
        values.setdefault("enabled", True)
        values.setdefault("use_count", 0)
        columns = ["id", *values]
        placeholders = ", ".join(f"${i}" for i in range(1, len(columns) + 1))
        row = await self.pool.fetchrow(
            f"INSERT INTO qa_pairs ({', '.join(columns)}) VALUES ({placeholders}) RETURNING {QA_COLS}",
            qa_id, *values.values(),
        )
        return _record(row)

    async def get_qa_pairs(
        self, site_id: str, page: int = 1, limit: int = 20, search: str = None, enabled_only: bool = False
    ) -> Tuple[List[Dict], int]:
        where = _Where()
        where.add("site_id = {}", site_id)
        if enabled_only:
            where.parts.append("enabled")
        if search:
            pattern = _like(search)
            where.add("(question ILIKE {} OR answer ILIKE {})", pattern, pattern)
        total = await self.pool.fetchval(f"SELECT count(*) FROM qa_pairs {where.sql()}", *where.args)
        limit_p, offset_p = where.param(limit), where.param((page - 1) * limit)
        rows = await self.pool.fetch(
            f"SELECT {QA_COLS} FROM qa_pairs {where.sql()} ORDER BY created_at DESC LIMIT {limit_p} OFFSET {offset_p}",
            *where.args,
        )
        return [_record(r) for r in rows], total

    async def get_qa_pair(self, qa_id: str) -> Optional[Dict]:
        return _record(await self.pool.fetchrow(f"SELECT {QA_COLS} FROM qa_pairs WHERE id = $1", qa_id))

    async def update_qa_pair(self, qa_id: str, updates: Dict) -> Optional[Dict]:
        values = {k: v for k, v in updates.items() if k in QA_FIELDS and k not in {"site_id", "created_at"}}
        values["updated_at"] = _now()
        assignments = ", ".join(f"{col} = ${i}" for i, col in enumerate(values, start=2))
        row = await self.pool.fetchrow(
            f"UPDATE qa_pairs SET {assignments} WHERE id = $1 RETURNING {QA_COLS}", qa_id, *values.values()
        )
        return _record(row)

    async def delete_qa_pair(self, qa_id: str) -> bool:
        return _affected(await self.pool.execute("DELETE FROM qa_pairs WHERE id = $1", qa_id)) > 0

    async def increment_qa_use_count(self, qa_id: str) -> bool:
        result = await self.pool.execute("UPDATE qa_pairs SET use_count = use_count + 1 WHERE id = $1", qa_id)
        return _affected(result) > 0

    async def get_qa_for_rag(self, site_id: str) -> List[Dict]:
        rows = await self.pool.fetch(
            f"SELECT {QA_COLS} FROM qa_pairs WHERE site_id = $1 AND enabled LIMIT 1000", site_id
        )
        return [_record(r) for r in rows]

    async def get_qa_stats(self, site_id: str) -> Dict:
        async with self.pool.acquire() as conn:
            totals = await conn.fetchrow(
                """
                SELECT count(*)                         AS total_pairs,
                       count(*) FILTER (WHERE enabled)  AS enabled_pairs,
                       COALESCE(sum(use_count), 0)      AS total_uses
                  FROM qa_pairs WHERE site_id = $1
                """,
                site_id,
            )
            top = await conn.fetch(
                "SELECT id, question, use_count FROM qa_pairs WHERE site_id = $1 AND use_count > 0 "
                "ORDER BY use_count DESC LIMIT 5",
                site_id,
            )
        return {
            "total_pairs": totals["total_pairs"],
            "enabled_pairs": totals["enabled_pairs"],
            "total_uses": int(totals["total_uses"]),
            "most_used": [
                {
                    "id": r["id"],
                    "question": r["question"][:50] + "..." if len(r["question"]) > 50 else r["question"],
                    "use_count": r["use_count"],
                }
                for r in top
            ],
        }

    # ========================================================= Analytics

    async def analytics_overview(self, site_ids: Optional[List[str]] = None) -> Dict[str, int]:
        today = _now().replace(hour=0, minute=0, second=0, microsecond=0)
        week_ago = today - timedelta(days=7)
        row = await self.pool.fetchrow(
            """
            WITH convs AS (
                SELECT session_id FROM conversations WHERE ($1::text[] IS NULL OR site_id = ANY($1::text[]))
            )
            SELECT (SELECT count(*) FROM convs)                                AS total_conversations,
                   count(m.id)                                                AS total_messages,
                   count(m.id) FILTER (WHERE m.created_at >= $2)              AS messages_today,
                   count(m.id) FILTER (WHERE m.created_at >= $3)              AS messages_this_week,
                   count(m.id) FILTER (WHERE m.feedback IS NOT NULL)          AS total_feedback,
                   count(m.id) FILTER (WHERE m.feedback = 'positive')         AS positive_feedback,
                   (SELECT count(*) FROM sites WHERE status = 'ready'
                     AND ($1::text[] IS NULL OR site_id = ANY($1::text[])))         AS active_sites,
                   (SELECT count(*) FROM handoff_sessions h
                     WHERE ($1::text[] IS NULL OR h.site_id = ANY($1::text[])))              AS total_handoffs,
                   (SELECT count(*) FROM handoff_sessions h
                     WHERE ($1::text[] IS NULL OR h.site_id = ANY($1::text[])) AND h.status = 'resolved') AS resolved_handoffs
              FROM convs c
              LEFT JOIN messages m ON m.session_id = c.session_id
            """,
            site_ids, today, week_ago,
        )
        return dict(row)

    async def conversation_trend(
        self, site_ids: Optional[List[str]], start: datetime, end: datetime, previous_start: datetime
    ) -> Dict[str, Any]:
        async with self.pool.acquire() as conn:
            daily = await conn.fetch(
                """
                SELECT m.created_at::date AS day,
                       count(DISTINCT m.session_id) AS conversations,
                       count(*) AS messages
                  FROM messages m JOIN conversations c ON c.session_id = m.session_id
                 WHERE ($1::text[] IS NULL OR c.site_id = ANY($1::text[])) AND m.created_at BETWEEN $2 AND $3
                 GROUP BY day ORDER BY day
                """,
                site_ids, start, end,
            )
            totals = await conn.fetchrow(
                """
                SELECT count(DISTINCT m.session_id) FILTER (WHERE m.created_at BETWEEN $2 AND $3) AS current_conversations,
                       count(*) FILTER (WHERE m.created_at BETWEEN $2 AND $3)                    AS current_messages,
                       count(DISTINCT m.session_id) FILTER (WHERE m.created_at >= $4 AND m.created_at < $2)
                                                                                                  AS previous_conversations
                  FROM messages m JOIN conversations c ON c.session_id = m.session_id
                 WHERE ($1::text[] IS NULL OR c.site_id = ANY($1::text[])) AND m.created_at >= $4
                """,
                site_ids, start, end, previous_start,
            )
        return {
            "daily": {r["day"].isoformat(): (r["conversations"], r["messages"]) for r in daily},
            **dict(totals),
        }

    async def popular_questions(self, site_ids: Optional[List[str]], limit: int) -> Tuple[List[Dict], int]:
        async with self.pool.acquire() as conn:
            base = """
                FROM messages m JOIN conversations c ON c.session_id = m.session_id
               WHERE m.role = 'user' AND length(btrim(m.content)) > 5
                 AND ($1::text[] IS NULL OR c.site_id = ANY($1::text[]))
            """
            total = await conn.fetchval(f"SELECT count(*) {base}", site_ids)
            rows = await conn.fetch(
                f"""
                SELECT lower(left(btrim(m.content), 100)) AS question_key,
                       min(left(btrim(m.content), 150))   AS question,
                       count(*)                           AS count
                {base}
                GROUP BY question_key
                ORDER BY count DESC, question_key
                LIMIT $2
                """,
                site_ids, limit,
            )
        return [{"question": r["question"], "count": r["count"]} for r in rows], total

    async def sources_used(self, site_ids: Optional[List[str]], limit: int) -> Tuple[List[Dict], int]:
        async with self.pool.acquire() as conn:
            base = """
                FROM messages m
                JOIN conversations c ON c.session_id = m.session_id
                CROSS JOIN LATERAL jsonb_array_elements(m.sources) AS s(source)
               WHERE m.role = 'assistant' AND COALESCE(s.source ->> 'url', '') <> ''
                 AND ($1::text[] IS NULL OR c.site_id = ANY($1::text[]))
            """
            total = await conn.fetchval(f"SELECT count(*) {base}", site_ids)
            rows = await conn.fetch(
                f"""
                SELECT s.source ->> 'url' AS url,
                       max(COALESCE(s.source ->> 'title', s.source ->> 'url')) AS title,
                       count(*) AS citation_count
                {base}
                GROUP BY url
                ORDER BY citation_count DESC, url
                LIMIT $2
                """,
                site_ids, limit,
            )
        return [dict(r) for r in rows], total

    async def recent_conversations(self, site_ids: Optional[List[str]], limit: int) -> List[Dict]:
        rows = await self.pool.fetch(
            """
            SELECT c.session_id, c.site_id, COALESCE(c.updated_at, c.created_at) AS last_activity,
                   (SELECT count(*) FROM messages m WHERE m.session_id = c.session_id) AS message_count,
                   COALESCE((SELECT left(m.content, 100) FROM messages m
                             WHERE m.session_id = c.session_id AND m.role = 'user'
                             ORDER BY m.position LIMIT 1), '') AS first_message,
                   EXISTS (SELECT 1 FROM messages m
                            WHERE m.session_id = c.session_id AND m.feedback IS NOT NULL) AS has_feedback
              FROM conversations c
             WHERE ($1::text[] IS NULL OR c.site_id = ANY($1::text[]))
             ORDER BY c.updated_at DESC
             LIMIT $2
            """,
            site_ids, limit,
        )
        return [dict(r) for r in rows]

    async def conversations_by_site(self, site_ids: Optional[List[str]] = None, limit: int = 20) -> List[Dict]:
        rows = await self.pool.fetch(
            """
            SELECT COALESCE(c.site_id, '')                     AS site_id,
                   COALESCE(s.name, c.site_id, 'Unknown')      AS site_name,
                   count(DISTINCT c.session_id)                AS conversation_count,
                   count(m.id)                                 AS message_count
              FROM conversations c
              LEFT JOIN sites s ON s.site_id = c.site_id
              LEFT JOIN messages m ON m.session_id = c.session_id
             WHERE ($2::text[] IS NULL OR c.site_id = ANY($2::text[]))
             GROUP BY c.site_id, s.name
             ORDER BY conversation_count DESC
             LIMIT $1
            """,
            limit, site_ids,
        )
        return [dict(r) for r in rows]

    # ============================================================ Admin

    async def clear_knowledge_data(self):
        """Remove conversations, crawled pages, crawl jobs and memory (accounts and sites stay)."""
        await self.pool.execute(
            "TRUNCATE conversations, messages, conversation_notes, pages, crawl_jobs, crawl_progress, long_term_memory"
        )


# Singleton
_database: Optional[Database] = None


async def get_database() -> Database:
    """Return the connected Database instance, connecting on first use."""
    global _database
    if _database is None:
        db = Database()
        await db.connect()
        _database = db
    return _database


async def close_database():
    global _database
    if _database is not None:
        await _database.disconnect()
        _database = None
