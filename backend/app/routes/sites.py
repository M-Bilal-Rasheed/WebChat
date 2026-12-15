"""
Sites API routes for managing chatbot sites.
"""
from fastapi import APIRouter, HTTPException, Depends, Request
from app.core.widget_origin import check_widget_origin, forget_site
from typing import List, Literal, Optional
from loguru import logger

from app.database import get_database
from app.database.vector_store import get_vector_store
from app.routes.auth import require_auth
from app.core.site_access import can_manage_site, can_view_site, is_admin, is_agent
from app.services.rag_engine import get_rag_engine
from app.services.scheduler import get_scheduler
from app.models.schemas import SiteConfig, SiteConfigUpdate, SiteQuickPromptsConfig

router = APIRouter(prefix="/api/sites", tags=["sites"])


@router.get("")
async def list_sites(user: dict = Depends(require_auth)):
    """Get sites for the current user (or all sites for admin)."""
    db = await get_database()

    if is_agent(user):
        ids = user.get("assigned_site_ids") or []
        sites = await db.list_sites_by_site_ids(ids) if ids else []
    elif is_admin(user):
        sites = await db.list_sites(user_id=None)
    else:
        user_id = str(user["_id"])
        sites = await db.list_sites(user_id=user_id)

    result = []
    for site in sites:
        site_url = site.get("url", "")

        job = await db.get_crawl_job_by_url(site_url) if hasattr(db, 'get_crawl_job_by_url') else None

        job_status = job.get("status") if job else site.get("status", "pending")
        result.append({
            "site_id": site.get("site_id"),
            "name": site.get("name"),
            "url": site.get("url"),
            "user_id": site.get("user_id"),
            "status": job_status,
            "pages_crawled": job.get("pages_crawled", 0) if job else 0,
            "pages_indexed": job.get("pages_indexed", 0) if job else 0,
            "created_at": site.get("created_at"),
            "error": job.get("errors", [])[-1] if job and job_status == "failed" and job.get("errors") else None
        })

    return result


@router.get("/{site_id}")
async def get_site(site_id: str, user: dict = Depends(require_auth)):
    """Get a specific site by ID."""
    db = await get_database()

    site = await db.get_site(site_id)
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")

    if not can_view_site(user, site):
        raise HTTPException(status_code=403, detail="Access denied")

    job = await db.get_crawl_job_by_url(site.get("url", "")) if hasattr(db, 'get_crawl_job_by_url') else None

    return {
        "site_id": site.get("site_id"),
        "name": site.get("name"),
        "url": site.get("url"),
        "user_id": site.get("user_id"),
        "status": job.get("status") if job else site.get("status", "pending"),
        "pages_crawled": job.get("pages_crawled", 0) if job else 0,
        "pages_indexed": job.get("pages_indexed", 0) if job else 0
    }


@router.delete("/{site_id}")
async def delete_site(site_id: str, user: dict = Depends(require_auth)):
    """Delete a site and all its data."""
    db = await get_database()

    site = await db.get_site(site_id)
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")

    if not can_manage_site(user, site):
        raise HTTPException(status_code=403, detail="Access denied")

    url = site.get("url")

    try:
        await db.delete_site(site_id)
        # Nothing of the site may answer or crawl again: settings, trained answers, schedule
        forget_site(site_id)
        get_rag_engine().invalidate_qa_cache(site_id)
        get_scheduler().remove_crawl_schedule(site_id)

        try:
            vector_store = get_vector_store()
            removed = vector_store.delete_site(site_id, url)
            logger.info(f"Removed {removed} indexed chunks for site {site_id}")
        except Exception as e:
            logger.warning(f"Could not delete vectors for site {url}: {e}")

        logger.info(f"Deleted site: {url}")
        return {"message": f"Site {site_id} deleted successfully"}

    except Exception as e:
        logger.error(f"Error deleting site {site_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete site")


# ==================== Site Configuration Endpoints ====================

@router.get("/{site_id}/config", response_model=SiteConfig)
async def get_site_config(site_id: str, request: Request):
    """
    Get the configuration for a site.
    This endpoint is public as the widget needs to fetch config.
    """
    await check_widget_origin(request, site_id)
    db = await get_database()

    site = await db.get_site(site_id)
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")

    config_data = site.get("config", {})
    return SiteConfig(**config_data) if config_data else SiteConfig()


@router.put("/{site_id}/config", response_model=SiteConfig)
async def update_site_config(
    site_id: str,
    config: SiteConfigUpdate,
    user: dict = Depends(require_auth)
):
    """Update the configuration for a site."""
    db = await get_database()

    site = await db.get_site(site_id)
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")

    if not can_manage_site(user, site):
        raise HTTPException(status_code=403, detail="Access denied")

    current_config = site.get("config", {})

    update_data = {}
    # Only the fields that were sent change; the rest of a section keeps its saved values
    for section in ("appearance", "behavior", "security", "quick_prompts"):
        sent = getattr(config, section)
        if sent is not None:
            saved = current_config.get(section) or {}
            merged = type(sent)(**{**saved, **sent.model_dump(exclude_unset=True)})
            update_data[f"config.{section}"] = merged.model_dump()

    if update_data:
        # For provider interface, flatten update_data for update_site method
        merged_config = current_config.copy()
        for key, value in update_data.items():
            # key is like "config.appearance", need to extract just "appearance"
            config_key = key.replace("config.", "")
            merged_config[config_key] = value

        await db.update_site(site_id, {"config": merged_config})
        forget_site(site_id)  # a new websites list applies at once

    updated_site = await db.get_site(site_id)
    updated_config = updated_site.get("config", {})

    return SiteConfig(**updated_config) if updated_config else SiteConfig()


@router.post("/{site_id}/config/reset", response_model=SiteConfig)
async def reset_site_config(
    site_id: str,
    section: Optional[Literal["appearance", "behavior", "security", "quick_prompts"]] = None,
    user: dict = Depends(require_auth)
):
    """Reset one section of the site configuration to defaults, or all of it when no section is given."""
    db = await get_database()

    site = await db.get_site(site_id)
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")

    if not can_manage_site(user, site):
        raise HTTPException(status_code=403, detail="Access denied")

    default_config = SiteConfig()
    if section:
        default_config = SiteConfig(**{
            **(site.get("config") or {}),
            section: getattr(default_config, section).model_dump(),
        })

    await db.update_site(site_id, {"config": default_config.model_dump()})
    forget_site(site_id)

    return default_config


@router.put("/{site_id}/quick-prompts", response_model=SiteQuickPromptsConfig)
async def update_quick_prompts(
    site_id: str,
    quick_prompts: SiteQuickPromptsConfig,
    user: dict = Depends(require_auth)
):
    """Update quick prompts configuration for a site."""
    db = await get_database()

    site = await db.get_site(site_id)
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")

    if not can_manage_site(user, site):
        raise HTTPException(status_code=403, detail="Access denied")

    current_config = site.get("config", {})
    current_config["quick_prompts"] = quick_prompts.model_dump()

    await db.update_site(site_id, {"config": current_config})

    return quick_prompts


@router.get("/{site_id}/quick-prompts", response_model=SiteQuickPromptsConfig)
async def get_quick_prompts(site_id: str):
    """
    Get quick prompts configuration for a site.
    This endpoint is public as the widget needs to fetch config.
    """
    db = await get_database()

    site = await db.get_site(site_id)
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")

    config_data = site.get("config", {})
    quick_prompts_data = config_data.get("quick_prompts", {})

    return SiteQuickPromptsConfig(**quick_prompts_data) if quick_prompts_data else SiteQuickPromptsConfig()
