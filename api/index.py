"""
Vercel entry point: the whole WebChat app (API, dashboard, widget) as one Python function.

Vercel's disk is read-only and temporary, so the defaults below keep vectors in
PostgreSQL (pgvector) and use fastembed, a small build of the same embedding model.
Every value can still be overridden in the Vercel project's environment variables.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

os.environ.setdefault("VECTOR_STORE_PROVIDER", "pgvector")
os.environ.setdefault("EMBEDDINGS_PROVIDER", "fastembed")
os.environ.setdefault("LOCAL_STORAGE_PATH", "/tmp/webchat/uploads")
os.environ.setdefault("CHROMA_PERSIST_DIR", "/tmp/webchat/chroma_db")
os.environ.setdefault("FAISS_INDEX_PATH", "/tmp/webchat/faiss_index")

from app.main import app  # noqa: E402,F401
