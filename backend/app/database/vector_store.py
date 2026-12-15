"""
Vector store: FAISS on local disk, or PostgreSQL with pgvector (VECTOR_STORE_PROVIDER=pgvector).
"""
import os
import tempfile
from typing import Callable, Dict, List, Optional
from langchain_core.documents import Document
from loguru import logger

from app.config import settings


def _same_site_url(url: str, base: str) -> bool:
    """True when ``url`` is ``base`` or a page under it (https://a.com never matches https://a.com.evil)."""
    if not url or not base:
        return False
    base = base.rstrip("/")
    return url == base or url.startswith(base + "/") or url.startswith(base + "?") or url.startswith(base + "#")


def chunk_belongs_to_site(meta: Dict, site_id: Optional[str], site_url: Optional[str]) -> bool:
    """Whether a chunk belongs to a site.

    Chunks indexed by WebChat carry ``site_id``. Older chunks without it are matched
    by their URL: a crawled page under the site's URL, or an uploaded document
    stored as doc://<site_id>/<doc_id>.
    """
    if meta.get("source") == "init":
        return False
    if meta.get("site_id"):
        return meta["site_id"] == site_id
    url = meta.get("url") or meta.get("source") or ""
    if site_id and url.startswith(f"doc://{site_id}/"):
        return True
    return _same_site_url(url, site_url or "")


class FastEmbedEmbeddings:
    """all-MiniLM-L6-v2 through fastembed (ONNX): the same vectors as sentence-transformers
    without PyTorch, small enough for a serverless function."""

    def __init__(self, model_name: str):
        from fastembed import TextEmbedding
        # Serverless disks are read-only except the temp folder (/tmp on Vercel)
        cache_dir = os.path.join(tempfile.gettempdir(), "fastembed") if settings.SERVERLESS else None
        self.model = TextEmbedding(model_name=model_name, cache_dir=cache_dir)

    def _embed(self, texts: List[str]) -> List[List[float]]:
        import numpy as np
        vectors = np.array(list(self.model.embed(texts)), dtype="float32")
        vectors /= np.linalg.norm(vectors, axis=1, keepdims=True).clip(min=1e-12)
        return vectors.tolist()

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return self._embed(list(texts)) if texts else []

    def embed_query(self, text: str) -> List[float]:
        return self._embed([text])[0]


def make_embeddings():
    """Normalized all-MiniLM-L6-v2 embeddings (384 numbers per text)."""
    model = settings.EMBEDDINGS_MODEL
    if "/" not in model:
        model = f"sentence-transformers/{model}"
    if settings.EMBEDDINGS_PROVIDER == "fastembed":
        return FastEmbedEmbeddings(model)
    from langchain_community.embeddings import HuggingFaceEmbeddings
    return HuggingFaceEmbeddings(
        model_name=model,
        model_kwargs={'device': 'cpu'},
        encode_kwargs={'normalize_embeddings': True}
    )


class VectorStore:
    """FAISS vector store saved on local disk."""
    
    def __init__(self):
        self.embeddings = None
        self.vector_store = None
        self._initialized = False
        self.index_path = os.path.join(settings.CHROMA_PERSIST_DIR, "faiss_index")
    
    def initialize(self):
        """Initialize the vector store and embeddings."""
        if self._initialized:
            return
        
        try:
            # Create directories
            os.makedirs(settings.CHROMA_PERSIST_DIR, exist_ok=True)
            
            logger.info("Loading embedding model...")
            self.embeddings = make_embeddings()
            
            from langchain_community.vectorstores import FAISS
            # Try to load existing index
            if os.path.exists(self.index_path):
                logger.info("Loading existing FAISS index...")
                self.vector_store = FAISS.load_local(
                    self.index_path,
                    self.embeddings,
                    allow_dangerous_deserialization=True
                )
            else:
                logger.info("Creating new FAISS index...")
                # Create empty index with a dummy document
                self.vector_store = FAISS.from_texts(
                    ["Initial document"],
                    self.embeddings,
                    metadatas=[{"source": "init"}]
                )
                self._save_index()
            
            self._initialized = True
            logger.info("Vector store initialized successfully")
            
        except Exception as e:
            logger.error(f"Failed to initialize vector store: {e}")
            raise
    
    def _save_index(self):
        """Save the FAISS index to disk."""
        if self.vector_store:
            self.vector_store.save_local(self.index_path)
    
    def add_documents(self, documents: List[Document]) -> List[str]:
        """Add documents to the vector store."""
        if not self._initialized:
            self.initialize()
        
        try:
            if not documents:
                return []
            
            # Add documents
            ids = self.vector_store.add_documents(documents)
            
            # Save to disk
            self._save_index()
            
            logger.info(f"Added {len(documents)} documents to vector store")
            return ids
        except Exception as e:
            logger.error(f"Failed to add documents: {e}")
            raise
    
    def similarity_search(
        self,
        query: str,
        k: int = None,
        filter: Dict = None
    ) -> List[Document]:
        """Search for similar documents."""
        if not self._initialized:
            self.initialize()
        
        k = k or settings.RETRIEVAL_K
        
        try:
            # FAISS doesn't support filtering directly, so we fetch more and filter
            results = self.vector_store.similarity_search(query, k=k)
            
            # Apply filter if provided
            if filter:
                results = [
                    doc for doc in results
                    if all(doc.metadata.get(key) == value for key, value in filter.items())
                ]
            
            return results
        except Exception as e:
            logger.error(f"Similarity search failed: {e}")
            return []
    
    def similarity_search_with_score(
        self,
        query: str,
        k: int = None,
        filter: Dict = None
    ) -> List[tuple]:
        """Search for similar documents with relevance scores."""
        if not self._initialized:
            self.initialize()
        
        k = k or settings.RETRIEVAL_K
        
        try:
            results = self.vector_store.similarity_search_with_score(query, k=k)
            
            # Apply filter if provided
            if filter:
                results = [
                    (doc, score) for doc, score in results
                    if all(doc.metadata.get(key) == value for key, value in filter.items())
                ]
            
            return results
        except Exception as e:
            logger.error(f"Similarity search with score failed: {e}")
            return []
    
    # ------------------------------------------------------------------ deletes

    def delete_where(self, predicate: Callable[[Dict], bool]) -> int:
        """Delete every chunk whose metadata matches ``predicate``; returns how many."""
        if not self._initialized:
            self.initialize()
        docstore = getattr(self.vector_store.docstore, "_dict", {})
        ids = [doc_id for doc_id, doc in docstore.items() if predicate(doc.metadata or {})]
        if not ids:
            return 0
        self.vector_store.delete(ids)
        self._save_index()
        logger.info(f"Deleted {len(ids)} chunks from the vector store")
        return len(ids)

    def delete_by_metadata(self, filter: Dict) -> bool:
        """Delete chunks whose metadata equals every key/value in ``filter``."""
        return self.delete_where(
            lambda meta: all(meta.get(key) == value for key, value in filter.items())
        ) > 0

    def delete_url(self, url: str, site_id: Optional[str] = None) -> int:
        """Delete all chunks of one page or document (used before re-indexing it).

        With ``site_id``, only that site's chunks (and untagged legacy chunks) go, so
        re-crawling one site never removes another site's copy of the same URL.
        """
        return self.delete_where(
            lambda meta: meta.get("url") == url
            and (site_id is None or meta.get("site_id") in (None, site_id))
        )

    def delete_site(self, site_id: str, site_url: Optional[str] = None) -> int:
        """Delete every chunk that belongs to a site."""
        return self.delete_where(lambda meta: chunk_belongs_to_site(meta, site_id, site_url))

    # ------------------------------------------------------------------ search

    def search_site(
        self,
        query: str,
        k: int,
        site_id: Optional[str] = None,
        site_url: Optional[str] = None,
    ) -> List[tuple]:
        """Top-k chunks for one site (crawled pages and uploaded documents).

        The filter runs inside FAISS over a large candidate pool, so other sites'
        chunks cannot crowd a site's own content out of the results.
        """
        if not self._initialized:
            self.initialize()
        total = self.vector_store.index.ntotal if self.vector_store else 0
        if total == 0:
            return []
        if not site_id and not site_url:
            pool = min(total, k)
            results = self.vector_store.similarity_search_with_score(query, k=pool)
            return [(d, s) for d, s in results if d.metadata.get("source") != "init"][:k]
        fetch_k = min(total, max(k * 50, 250))
        return self.vector_store.similarity_search_with_score(
            query,
            k=k,
            fetch_k=fetch_k,
            filter=lambda meta: chunk_belongs_to_site(meta, site_id, site_url),
        )

    def clear_collection(self):
        """Clear all documents from the collection."""
        if not self._initialized:
            self.initialize()
        
        try:
            # Remove the index file and reinitialize
            if os.path.exists(self.index_path):
                import shutil
                shutil.rmtree(self.index_path, ignore_errors=True)
            
            # Reinitialize with empty index
            from langchain_community.vectorstores import FAISS
            self.vector_store = FAISS.from_texts(
                ["Initial document"],
                self.embeddings,
                metadatas=[{"source": "init"}]
            )
            self._save_index()
            
            logger.info("Cleared vector store collection")
        except Exception as e:
            logger.error(f"Failed to clear collection: {e}")
            raise
    
    def get_collection_stats(self) -> Dict:
        """Get statistics about the collection."""
        if not self._initialized:
            self.initialize()
        
        try:
            count = self.vector_store.index.ntotal if self.vector_store else 0
            return {
                "name": "faiss_index",
                "count": count
            }
        except Exception as e:
            logger.error(f"Failed to get collection stats: {e}")
            return {"name": "faiss_index", "count": 0}


# Singleton instance
_vector_store = None


def get_vector_store():
    """Get or create the vector store chosen by VECTOR_STORE_PROVIDER (faiss or pgvector)."""
    global _vector_store
    if _vector_store is None:
        if settings.VECTOR_STORE_PROVIDER == "pgvector":
            from app.database.pgvector_store import PgVectorStore
            store = PgVectorStore()
        else:
            store = VectorStore()
        store.initialize()
        _vector_store = store
    return _vector_store
