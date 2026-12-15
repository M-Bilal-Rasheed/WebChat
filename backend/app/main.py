"""
WebChat - FastAPI Application

A production-ready RAG chatbot platform with configurable providers.

Provider Architecture:
- LLM: Ollama, OpenAI, Anthropic, Azure (via LangChain)
- Embeddings: HuggingFace, OpenAI, Ollama (via LangChain)
- Vector Store: FAISS, Chroma, Pinecone, Qdrant (via LangChain)
- Database: PostgreSQL (asyncpg; works with Neon)
- Storage: Local (extensible to S3, GCS)
- Cache: Memory (extensible to Redis)
"""
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse
from typing import Optional
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from loguru import logger
import asyncio
import sys
import os

from app.config import settings
from app.database import close_database, get_database, get_vector_store
from app.core.security import (
    SecurityHeadersMiddleware,
    RequestValidationMiddleware,
    log_security_warnings,
    get_client_ip
)
from app.routes import chat_router, crawl_router, admin_router, analytics_router, conversations_router, handoff_router, platform_router
from app.routes.embed import router as embed_router, get_widget_sri_hash
from app.public_html import apply_public_html_placeholders
from app.routes.sites import router as sites_router
from app.routes.auth import router as auth_router
from app.routes.documents import router as documents_router
from app.routes.schedule import router as schedule_router
from app.routes.qa import router as qa_router
from app.routes.realtime import router as realtime_router
from app.routes.batch_crawl import router as batch_crawl_router
from app.services.auth import AuthService
from app.services.scheduler import get_scheduler


# Configure logging
logger.remove()
logger.add(
    sys.stdout,
    format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
    level="INFO"
)
if not settings.SERVERLESS:  # serverless disks are read-only; the platform keeps stdout logs
    logger.add(
        "logs/app.log",
        rotation="10 MB",
        retention="7 days",
        level="DEBUG"
    )


# Rate limiter - use get_client_ip for proper proxy support
limiter = Limiter(key_func=get_client_ip)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan events."""
    # Startup
    logger.info(f"Starting {settings.APP_NAME}...")
    logger.info("=" * 50)
    logger.info(f"Environment: {settings.ENVIRONMENT}")
    logger.info(f"Debug Mode: {settings.DEBUG}")
    logger.info("=" * 50)
    
    # Security checks
    log_security_warnings()
    
    logger.info("Provider Configuration:")
    logger.info(f"  LLM Provider: {settings.LLM_PROVIDER} ({settings.LLM_MODEL})")
    logger.info(f"  Embeddings Provider: {settings.EMBEDDINGS_PROVIDER} ({settings.EMBEDDINGS_MODEL})")
    logger.info(f"  Vector Store Provider: {settings.VECTOR_STORE_PROVIDER}")
    logger.info("  Database: PostgreSQL")
    logger.info(f"  Storage Provider: {settings.STORAGE_PROVIDER}")
    logger.info(f"  Cache Provider: {settings.CACHE_PROVIDER}")
    logger.info("=" * 50)
    
    try:
        # Connect to PostgreSQL and apply the schema
        db = await get_database()

        # Live chat events between server processes (PostgreSQL LISTEN/NOTIFY).
        # Serverless functions cannot hold a listening connection; chats use polling there.
        if not settings.SERVERLESS:
            from app.services.realtime import bridge as realtime_bridge
            await realtime_bridge.start(db)
        
        # Initialize Vector Store
        vector_store = get_vector_store()
        if not settings.SERVERLESS:
            # The first use of the embedding model is slow; do it now, not on a visitor's question
            await asyncio.to_thread(vector_store.embeddings.embed_query, "warm up")
        logger.info("Vector store initialized")
        
        # Ensure default admin exists (if configured)
        auth_service = AuthService(db)
        await auth_service.ensure_admin_exists()
        
        # Initialize and start the scheduler (on serverless hosting, Vercel Cron does this job)
        if not settings.SERVERLESS:
            from app.routes.schedule import _execute_crawl_job
            scheduler = get_scheduler()
            scheduler.set_dependencies(db, _execute_crawl_job)
            await scheduler.start()
            logger.info("Crawl scheduler started")
        
        logger.info(f"{settings.APP_NAME} started successfully!")
        
    except Exception as e:
        logger.error(f"Startup error: {e}")
        raise
    
    yield
    
    # Shutdown
    logger.info(f"Shutting down {settings.APP_NAME}...")
    
    try:
        # Shutdown scheduler first
        scheduler = get_scheduler()
        scheduler.shutdown()
        logger.info("Crawl scheduler stopped")
        
        from app.services.realtime import bridge as realtime_bridge
        await realtime_bridge.stop()
        await close_database()
    except Exception as e:
        logger.error(f"Shutdown error: {e}")


# Create FastAPI app
app = FastAPI(
    title=settings.APP_NAME,
    description="A production-ready RAG chatbot for your website",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/api/docs",
    redoc_url="/api/redoc"
)

# Add rate limiter
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# Security middleware (order matters - outermost first)
# 1. Security headers
app.add_middleware(SecurityHeadersMiddleware)

# 2. Request validation
app.add_middleware(RequestValidationMiddleware)

# 3. Trusted host middleware (only in production)
if settings.is_production and settings.TRUSTED_HOSTS != "*":
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=settings.trusted_hosts_list
    )

# 4. CORS middleware - using configurable origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_origin_regex=settings.cors_origin_regex,
    allow_credentials=settings.CORS_ALLOW_CREDENTIALS,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"],
    allow_headers=["Authorization", "Content-Type", "X-Requested-With", "Accept", "Origin"],
    expose_headers=["X-Total-Count", "X-Page", "X-Per-Page"],
)

# 5. Widget endpoints answer any website (added last, so it runs first)
from app.core.widget_cors import WidgetCORSMiddleware
app.add_middleware(WidgetCORSMiddleware)

# Include routers
app.include_router(auth_router)
app.include_router(chat_router)
app.include_router(crawl_router)
app.include_router(admin_router)
app.include_router(analytics_router)
app.include_router(conversations_router)
app.include_router(handoff_router)
app.include_router(platform_router)
app.include_router(embed_router)
app.include_router(sites_router)
app.include_router(documents_router)
app.include_router(schedule_router)
app.include_router(qa_router)
app.include_router(realtime_router)
app.include_router(batch_crawl_router)

# Serve static files (frontend)
# Get the absolute path to the frontend directory
backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
project_root = os.path.dirname(backend_dir)
frontend_path = os.path.join(project_root, "frontend")

logger.info(f"Frontend path: {frontend_path}")

def _html_file_response(filename: str, *, widget_sri: Optional[str] = None) -> HTMLResponse:
    path = os.path.join(frontend_path, filename)
    with open(path, "r", encoding="utf-8") as f:
        body = apply_public_html_placeholders(f.read(), widget_sri=widget_sri)
    return HTMLResponse(content=body, media_type="text/html; charset=utf-8")


class RevalidatedStaticFiles(StaticFiles):
    """Static files that browsers re-check on every load (a cheap 304 when unchanged),
    so a rebuilt widget or dashboard reaches visitors at once instead of hours later."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


if os.path.exists(frontend_path):
    # Mount CSS and JS directories
    css_path = os.path.join(frontend_path, "css")
    js_path = os.path.join(frontend_path, "js")
    widget_path = os.path.join(frontend_path, "widget")
    
    if os.path.exists(css_path):
        app.mount("/css", RevalidatedStaticFiles(directory=css_path), name="css")
    if os.path.exists(js_path):
        app.mount("/js", RevalidatedStaticFiles(directory=js_path), name="js")
    if os.path.exists(widget_path):
        app.mount("/widget", RevalidatedStaticFiles(directory=widget_path), name="widget")


@app.get("/")
async def root():
    """Serve marketing landing page, or dashboard fallback if landing missing."""
    landing_path = os.path.join(frontend_path, "landing.html")
    if os.path.exists(landing_path):
        return _html_file_response("landing.html", widget_sri=get_widget_sri_hash())

    frontend_index = os.path.join(frontend_path, "index.html")
    logger.info(f"Looking for index.html at: {frontend_index}")
    if os.path.exists(frontend_index):
        return FileResponse(frontend_index)

    return {
        "name": settings.APP_NAME,
        "version": "1.0.0",
        "status": "running",
        "docs": "/api/docs",
        "frontend_path": frontend_path,
        "exists": os.path.exists(frontend_path),
    }


@app.get("/app")
@app.get("/dashboard")
async def dashboard_app():
    """Serve authenticated SPA dashboard."""
    frontend_index = os.path.join(frontend_path, "index.html")
    if os.path.exists(frontend_index):
        return _html_file_response("index.html")
    return {"error": "Dashboard not found"}


@app.get("/demo")
async def demo_page():
    """Redirect to landing page — the landing page is the demo."""
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/#live-demo", status_code=301)


@app.get("/favicon.ico", include_in_schema=False)
@app.get("/favicon.svg", include_in_schema=False)
async def favicon():
    """Brand mark used as the browser tab icon."""
    return FileResponse(os.path.join(frontend_path, "favicon.svg"), media_type="image/svg+xml")


@app.get("/login")
async def login_page():
    """Serve the login page."""
    login_path = os.path.join(frontend_path, "login.html")
    if os.path.exists(login_path):
        return _html_file_response("login.html")
    return {"error": "Login page not found"}


@app.get("/signup")
async def signup_page():
    """Serve the sign-up form (same page as sign in, opened in sign-up mode)."""
    if not settings.ALLOW_SIGNUP:
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url="/login", status_code=302)
    return _html_file_response("login.html")


def _chat_link(site_id: str, request: Request) -> str:
    """Same address the dashboard shows: the host the owner opened WebChat on."""
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host.split(',')[0].strip()}/chat/{site_id}"


async def _public_site(site_id: str) -> Optional[dict]:
    if not site_id or len(site_id) > 64 or not all(c.isalnum() or c in "-_" for c in site_id):
        return None
    from app.database import get_database
    db = await get_database()
    return await db.get_site(site_id)


@app.get("/chat/{site_id}", include_in_schema=False)
async def hosted_chat_page(site_id: str):
    """A full-page chat for one site, so owners can share a link or QR code instead of adding code."""
    import html as _html
    site = await _public_site(site_id)
    if not site:
        return HTMLResponse("<!doctype html><title>Chat not found</title><p style='font:16px system-ui;padding:40px'>This chat link is not valid.</p>", status_code=404)
    appearance = ((site.get("config") or {}).get("appearance") or {})
    color = appearance.get("primary_color") or "#0a0a0a"
    if not (isinstance(color, str) and len(color) == 7 and color.startswith("#") and all(c in "0123456789abcdefABCDEF" for c in color[1:])):
        color = "#0a0a0a"
    name = site.get("name") or (site.get("url") or "").replace("https://", "").replace("http://", "").rstrip("/") or "Chat"
    response = _html_file_response("chat.html")
    body = response.body.decode("utf-8")
    body = (body.replace("__CHAT_SITE_ID__", site_id)
                .replace("__CHAT_SITE_NAME__", _html.escape(name))
                .replace("__CHAT_COLOR__", color))
    return HTMLResponse(content=body, media_type="text/html; charset=utf-8")


@app.get("/chat/{site_id}/qr.svg", include_in_schema=False)
async def hosted_chat_qr(site_id: str, request: Request, download: bool = False):
    """QR code that opens the site's hosted chat page."""
    import io
    import segno
    from fastapi import Response
    if not await _public_site(site_id):
        return Response(status_code=404)
    buf = io.BytesIO()
    segno.make(_chat_link(site_id, request), error="m").save(buf, kind="svg", scale=8, border=2, dark="#0a0a0a", xmldecl=False)
    headers = {"Cache-Control": "public, max-age=3600"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="webchat-chat-{site_id}.svg"'
    return Response(content=buf.getvalue(), media_type="image/svg+xml", headers=headers)


@app.get("/api")
async def api_info():
    """API information."""
    return {
        "name": settings.APP_NAME,
        "version": "1.0.0",
        "endpoints": {
            "chat": "/api/chat",
            "stream": "/api/chat/stream",
            "crawl": "/api/crawl",
            "admin": "/api/admin",
            "embed": "/api/embed/setup",
            "docs": "/api/docs"
        }
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=8000,
        reload=settings.DEBUG
    )
