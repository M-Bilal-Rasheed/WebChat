"""
Admin API routes.
"""
from fastapi import APIRouter, Depends, HTTPException
from loguru import logger

from app.models.schemas import HealthCheck, SystemStats
from app.database import get_database, get_vector_store
from app.services.llm import get_llm_service
from app.config import settings
from app.routes.auth import require_admin, require_auth

router = APIRouter(prefix="/api/admin", tags=["Admin"])


@router.get("/health", response_model=HealthCheck)
async def health_check(user: dict = Depends(require_auth)):
    """
    Check the health of all services.
    """
    database_status = "unknown"
    vector_store_status = "unknown"
    llm_status = "unknown"
    
    try:
        # Check PostgreSQL
        try:
            db = await get_database()
            await db.ping()
            database_status = "healthy"
        except Exception as e:
            database_status = f"unhealthy: {str(e)}"
        
        # Check Vector Store
        try:
            vector_store = get_vector_store()
            stats = vector_store.get_collection_stats()
            vector_store_status = f"healthy ({stats['count']} documents)"
        except Exception as e:
            vector_store_status = f"unhealthy: {str(e)}"
        
        # Check the chat model provider (LLM_PROVIDER)
        try:
            llm = get_llm_service()
            if await llm.check_health():
                llm_status = f"healthy ({settings.LLM_PROVIDER}: {settings.LLM_MODEL})"
            else:
                llm_status = "unhealthy: not responding"
        except Exception as e:
            llm_status = f"unhealthy: {str(e)}"
        
        overall = "healthy" if all(
            s.startswith("healthy")
            for s in [database_status, vector_store_status, llm_status]
        ) else "degraded"
        
        return HealthCheck(
            status=overall,
            database=database_status,
            vector_store=vector_store_status,
            llm=llm_status
        )
        
    except Exception as e:
        logger.error(f"Health check error: {e}")
        return HealthCheck(
            status="unhealthy",
            database=database_status,
            vector_store=vector_store_status,
            llm=llm_status
        )


@router.get("/stats", response_model=SystemStats)
async def get_stats(user: dict = Depends(require_admin)):
    """
    Get system statistics.
    """
    try:
        db = await get_database()
        vector_store = get_vector_store()
        
        # Get counts
        page_count = await db.get_page_count()
        vector_stats = vector_store.get_collection_stats()
        
        # Get conversation stats
        conversations = await db.get_all_sessions(limit=1000)
        total_conversations = len(conversations)
        
        # Get latest crawl
        latest_job = await db.get_latest_crawl_job()
        last_crawl = latest_job.get("created_at") if latest_job else None
        
        return SystemStats(
            total_pages=page_count,
            total_chunks=vector_stats.get("count", 0),
            total_conversations=total_conversations,
            total_messages=0,  # Would need to aggregate
            last_crawl=last_crawl
        )
        
    except Exception as e:
        logger.error(f"Stats error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/config")
async def get_config(user: dict = Depends(require_admin)):
    """
    Get current configuration (non-sensitive).
    """
    return {
        "app_name": settings.APP_NAME,
        "llm_provider": settings.LLM_PROVIDER,
        "llm_model": settings.LLM_MODEL,
        "chunk_size": settings.CHUNK_SIZE,
        "chunk_overlap": settings.CHUNK_OVERLAP,
        "retrieval_k": settings.RETRIEVAL_K,
        "conversation_window": settings.CONVERSATION_WINDOW_SIZE,
        "rate_limit": f"{settings.RATE_LIMIT_REQUESTS}/{settings.RATE_LIMIT_WINDOW}s"
    }


@router.post("/clear-cache")
async def clear_cache(user: dict = Depends(require_admin)):
    """
    Clear all caches.
    """
    try:
        import shutil
        import os
        
        # Clear LLM cache
        if os.path.exists(settings.LLM_CACHE_DIR):
            os.remove(settings.LLM_CACHE_DIR)
        
        # Clear embedding cache
        if os.path.exists(settings.EMBEDDING_CACHE_DIR):
            shutil.rmtree(settings.EMBEDDING_CACHE_DIR)
            os.makedirs(settings.EMBEDDING_CACHE_DIR)
        
        return {"success": True, "message": "Caches cleared"}
        
    except Exception as e:
        logger.error(f"Clear cache error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/clear-all")
async def clear_all_data(user: dict = Depends(require_admin)):
    """
    Clear all data (conversations, pages, vectors).
    
    WARNING: This is destructive and cannot be undone!
    """
    try:
        db = await get_database()
        vector_store = get_vector_store()
        
        # Clear collections
        await db.clear_knowledge_data()
        
        # Clear vector store
        vector_store.clear_collection()
        
        return {"success": True, "message": "All data cleared"}
        
    except Exception as e:
        logger.error(f"Clear all error: {e}")
        raise HTTPException(status_code=500, detail=str(e))
