"""
Vector store in PostgreSQL with the pgvector extension (Neon supports it).

Chunks live in the ``chunks`` table of the WebChat schema, so they survive restarts
and are shared by every server process, which serverless hosting (Vercel) needs.
Search is exact (no approximate index): a site's chunks are filtered first, then
ranked by cosine distance, so another site's content never crowds a site out.
"""
import json
import threading
from typing import Dict, List, Optional, Tuple

import psycopg
from langchain_core.documents import Document
from loguru import logger

from app.config import settings
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.database.postgres import _clean_dsn, _schema_name
from app.database.vector_store import make_embeddings


_SSLMODES = {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}


def _libpq_dsn(dsn: str) -> str:
    """Connection string for psycopg (libpq).

    asyncpg accepts ``?ssl=require`` but libpq only knows ``sslmode``, so an
    asyncpg-style URL would stop the app at start-up. Turn ``ssl`` into ``sslmode``.
    """
    parts = urlsplit(_clean_dsn(dsn))
    query = parse_qsl(parts.query)
    keys = {k for k, _ in query}
    out = []
    for k, v in query:
        if k == "ssl":
            if "sslmode" in keys:
                continue
            v = v.lower()
            v = "require" if v in {"true", "1", "on", "yes"} else ("disable" if v in {"false", "0", "off", "no"} else v)
            if v not in _SSLMODES:
                v = "require"
            out.append(("sslmode", v))
        else:
            out.append((k, v))
    return urlunsplit(parts._replace(query=urlencode(out)))


def _vector(values: List[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in values) + "]"


def _like(prefix: str) -> str:
    """LIKE pattern for "starts with prefix", with % and _ in the prefix taken literally."""
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class PgVectorStore:
    """Same interface as the FAISS ``VectorStore``, stored in PostgreSQL."""

    def __init__(self):
        self.embeddings = None
        self._conn: Optional[psycopg.Connection] = None
        self._lock = threading.Lock()
        self._initialized = False

    # ------------------------------------------------------------------ connection

    def _connect(self) -> psycopg.Connection:
        # Neon's direct endpoint (as the asyncpg pool uses): its "-pooler" endpoint would
        # drop the search_path set below between statements
        conn = psycopg.connect(_libpq_dsn(settings.DATABASE_URL), autocommit=True, prepare_threshold=None)
        conn.execute(f'SET search_path TO "{_schema_name()}", public')
        return conn

    def _run(self, sql: str, params=None, *, fetch: bool = False, many: bool = False):
        """Run one statement, reconnecting once if the connection was dropped."""
        with self._lock:
            for attempt in (1, 2):
                try:
                    if self._conn is None or self._conn.closed:
                        self._conn = self._connect()
                    with self._conn.cursor() as cur:
                        if many:
                            cur.executemany(sql, params)
                            return None
                        cur.execute(sql, params)
                        if fetch:
                            return cur.fetchall()
                        return cur.rowcount
                except psycopg.OperationalError:
                    self._conn = None
                    if attempt == 2:
                        raise

    def initialize(self):
        if self._initialized:
            return
        self.embeddings = make_embeddings()
        dim = len(self.embeddings.embed_query("dimension check"))
        self._run("CREATE EXTENSION IF NOT EXISTS vector")
        self._run(
            f"""CREATE TABLE IF NOT EXISTS chunks (
                id BIGSERIAL PRIMARY KEY,
                site_id TEXT,
                url TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL,
                metadata JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                embedding vector({dim}) NOT NULL
            )"""
        )
        self._run("CREATE INDEX IF NOT EXISTS chunks_site_idx ON chunks (site_id)")
        self._run("CREATE INDEX IF NOT EXISTS chunks_url_idx ON chunks (url)")
        self._initialized = True
        logger.info("pgvector store ready")

    # ------------------------------------------------------------------ writes

    def add_documents(self, documents: List[Document]) -> List[str]:
        if not documents:
            return []
        vectors = self.embeddings.embed_documents([d.page_content for d in documents])
        rows = [
            (
                d.metadata.get("site_id"),
                d.metadata.get("url") or d.metadata.get("source") or "",
                d.page_content,
                json.dumps(d.metadata, default=str),
                _vector(v),
            )
            for d, v in zip(documents, vectors)
        ]
        self._run(
            "INSERT INTO chunks (site_id, url, content, metadata, embedding) VALUES (%s, %s, %s, %s::jsonb, %s::vector)",
            rows,
            many=True,
        )
        logger.info(f"Added {len(documents)} documents to vector store")
        return [str(i) for i in range(len(documents))]

    def delete_url(self, url: str, site_id: Optional[str] = None) -> int:
        """Delete one page's chunks; with site_id, only that site's (and untagged older) chunks."""
        if site_id is None:
            return self._run("DELETE FROM chunks WHERE url = %s", (url,))
        return self._run(
            "DELETE FROM chunks WHERE url = %s AND (site_id IS NULL OR site_id = %s)", (url, site_id)
        )

    def delete_by_metadata(self, filter: Dict) -> bool:
        return self._run("DELETE FROM chunks WHERE metadata @> %s::jsonb", (json.dumps(filter),)) > 0

    def delete_site(self, site_id: str, site_url: Optional[str] = None) -> int:
        where, params = self._site_filter(site_id, site_url)
        return self._run(f"DELETE FROM chunks WHERE {where}", params)

    def clear_collection(self):
        self._run("TRUNCATE chunks")
        logger.info("Cleared vector store collection")

    # ------------------------------------------------------------------ search

    @staticmethod
    def _site_filter(site_id: Optional[str], site_url: Optional[str]) -> Tuple[str, tuple]:
        """SQL twin of ``chunk_belongs_to_site``: tagged chunks by site_id, older ones by URL."""
        legacy = []
        params: list = [site_id]
        if site_id:
            legacy.append("url LIKE %s")
            params.append(_like(f"doc://{site_id}/"))
        base = (site_url or "").rstrip("/")
        if base:
            legacy.append("url = %s")
            params.append(base)
            for sep in ("/", "?", "#"):
                legacy.append("url LIKE %s")
                params.append(_like(base + sep))
        where = "site_id = %s"
        if legacy:
            where = f"({where} OR (site_id IS NULL AND ({' OR '.join(legacy)})))"
        return where, tuple(params)

    def search_site(
        self,
        query: str,
        k: int,
        site_id: Optional[str] = None,
        site_url: Optional[str] = None,
    ) -> List[tuple]:
        """Top-k (Document, score) for one site. Score is squared L2 distance, like FAISS."""
        q = _vector(self.embeddings.embed_query(query))
        where, params = ("TRUE", ()) if not site_id and not site_url else self._site_filter(site_id, site_url)
        rows = self._run(
            f"SELECT content, metadata, embedding <=> %s::vector AS dist FROM chunks "
            f"WHERE {where} ORDER BY dist LIMIT %s",
            (q, *params, k),
            fetch=True,
        )
        return [
            (Document(page_content=content, metadata=meta if isinstance(meta, dict) else json.loads(meta)), 2 * float(dist))
            for content, meta, dist in rows
        ]

    def similarity_search_with_score(self, query: str, k: int = None, filter: Dict = None) -> List[tuple]:
        results = self.search_site(query, k=(k or settings.RETRIEVAL_K) * (5 if filter else 1))
        if filter:
            results = [(d, s) for d, s in results if all(d.metadata.get(a) == b for a, b in filter.items())]
        return results[: k or settings.RETRIEVAL_K]

    def similarity_search(self, query: str, k: int = None, filter: Dict = None) -> List[Document]:
        return [d for d, _ in self.similarity_search_with_score(query, k=k, filter=filter)]

    def get_collection_stats(self) -> Dict:
        try:
            count = self._run("SELECT count(*) FROM chunks", fetch=True)[0][0]
        except Exception as e:
            logger.error(f"Failed to get collection stats: {e}")
            count = 0
        return {"name": "pgvector", "count": count}
