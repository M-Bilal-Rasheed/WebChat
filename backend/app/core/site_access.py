"""
Site access helpers: admin, site owner, and support agents (handoff).
"""
from typing import Any, Dict, List, Optional

from app.services.auth import UserRole


def is_admin(user: Dict[str, Any]) -> bool:
    return user.get("role") == UserRole.ADMIN.value


def is_agent(user: Dict[str, Any]) -> bool:
    return user.get("role") == UserRole.AGENT.value


def assigned_site_ids(user: Dict[str, Any]) -> List[str]:
    raw = user.get("assigned_site_ids")
    if not raw:
        return []
    return list(raw) if isinstance(raw, list) else []


def can_manage_site(user: Dict[str, Any], site: Dict[str, Any]) -> bool:
    """Full site management (config, crawl, delete, etc.)."""
    if is_admin(user):
        return True
    if is_agent(user):
        return False
    return site.get("user_id") == str(user.get("_id"))


def can_view_site(user: Dict[str, Any], site: Dict[str, Any]) -> bool:
    """Read site in dashboard (list/detail, handoff queue for that site)."""
    if can_manage_site(user, site):
        return True
    if is_agent(user):
        return site.get("site_id") in assigned_site_ids(user)
    return site.get("user_id") == str(user.get("_id"))


async def resolve_site_scope(user: Dict[str, Any], db, site_id: Optional[str] = None) -> Optional[List[str]]:
    """Sites the caller may see data for.

    Returns None for "every site" (admins without a filter), otherwise a list of
    site IDs (possibly empty). Raises 403/404 when ``site_id`` is not allowed.
    """
    from fastapi import HTTPException

    if site_id:
        site = await db.get_site(site_id)
        if not site:
            raise HTTPException(status_code=404, detail="Site not found")
        if not can_view_site(user, site):
            raise HTTPException(status_code=403, detail="Access denied")
        return [site_id]
    if is_admin(user):
        return None
    if is_agent(user):
        return assigned_site_ids(user)
    sites = await db.list_sites(user_id=str(user["_id"]))
    return [s["site_id"] for s in sites]


def can_access_handoff_session(user: Dict[str, Any], site_id: str, site: Optional[Dict[str, Any]]) -> bool:
    """Claim/reply to handoffs for this site."""
    if not site:
        return False
    if is_admin(user):
        return True
    if is_agent(user):
        return site_id in assigned_site_ids(user)
    return site.get("user_id") == str(user.get("_id"))
