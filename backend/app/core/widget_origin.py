"""
Allowed websites: a site owner can limit their chatbot to the websites they list
(for example https://ledgergeeks.com or https://my-shop.vercel.app).

When the limit is on, widget requests whose browser Origin (or Referer) is not on
the list get 403, so someone who copies the embed code onto another website
cannot use the chatbot or spend the owner's model credits. WebChat's own pages
(the hosted chat link and the dashboard preview) are always allowed.
"""
import time
from typing import Dict, Optional, Tuple
from urllib.parse import urlparse

from fastapi import HTTPException, Request

from app import database as _database

CACHE_SECONDS = 30
_cache: Dict[str, Tuple[float, Optional[dict]]] = {}

BLOCKED_MESSAGE = "This chatbot is not enabled on this website."


DEFAULT_PORTS = {"http": 80, "https": 443}


def _site_address(value: str) -> Optional[str]:
    """'https://www.Shop.com:8443/x' -> 'shop.com:8443'; the port is kept unless it is
    the scheme's default, so localhost:4200 and localhost:3000 are different websites."""
    parsed = urlparse(value if "://" in value else "http://" + value)
    try:
        host, port = parsed.hostname or "", parsed.port
    except ValueError:          # a port that is not a number
        return None
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return None
    if port and port != DEFAULT_PORTS.get(parsed.scheme):
        return f"{host}:{port}"
    return host


def normalize_website(value: str) -> Optional[str]:
    """'https://www.My-Shop.vercel.app/about' -> 'my-shop.vercel.app';
    'http://localhost:4200' -> 'localhost:4200'; keeps '*.example.com'."""
    value = (value or "").strip().lower()
    if not value:
        return None
    wildcard = value.startswith("*.")
    if wildcard:
        value = value[2:]
    address = _site_address(value)
    if not address:
        return None
    host = address.split(":")[0]
    if "." not in host and host != "localhost":
        return None
    return ("*." + host) if wildcard else address


def _host_of(header_value: Optional[str]) -> Optional[str]:
    """The website a request came from, as host[:port], from an Origin or Referer header."""
    if not header_value or header_value == "null":
        return None
    return _site_address(header_value.strip().lower())


def website_allowed(caller: str, allowed: list) -> bool:
    """Whether ``caller`` (host[:port]) is on the list.

    An entry with a port allows only that port (localhost:4200); an entry without one
    allows the host on any port; '*.example.com' also allows its subdomains.
    """
    caller_host = caller.split(":")[0]
    for entry in allowed:
        pattern = normalize_website(entry)
        if not pattern:
            continue
        if pattern.startswith("*."):
            base = pattern[2:]
            if caller_host == base or caller_host.endswith("." + base):
                return True
        elif ":" in pattern:
            if caller == pattern:
                return True
        elif caller_host == pattern:
            return True
    return False


async def _site(site_id: str) -> Optional[dict]:
    now = time.monotonic()
    hit = _cache.get(site_id)
    if hit and hit[0] > now:
        return hit[1]
    db = await _database.get_database()
    site = await db.get_site(site_id)
    _cache[site_id] = (now + CACHE_SECONDS, site)
    return site


def forget_site(site_id: str) -> None:
    """Call after a site's settings change so the new list applies at once."""
    _cache.pop(site_id, None)


async def check_widget_origin(request: Request, site_id: Optional[str]) -> None:
    """Raise 403 when this site only allows listed websites and the request comes from elsewhere."""
    if not site_id:
        return
    site = await _site(site_id)
    if not site:
        return  # unknown sites are handled by the route itself
    security = ((site.get("config") or {}).get("security") or {})
    allowed = [d for d in (security.get("allowed_domains") or []) if normalize_website(d)]
    if not security.get("enforce_domain_validation") or not allowed:
        return

    caller = _host_of(request.headers.get("origin")) or _host_of(request.headers.get("referer"))
    own = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip()
    own_address = _host_of(f"{proto}://{own}") if own else None
    if caller and own_address and caller == own_address:
        return  # WebChat's own hosted chat page and dashboard preview (same host and port)
    if caller and website_allowed(caller, allowed):
        return
    raise HTTPException(status_code=403, detail=BLOCKED_MESSAGE)
