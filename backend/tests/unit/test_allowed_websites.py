"""
Allowed websites: when a site limits its chatbot to listed websites, widget calls
from anywhere else are refused, while WebChat's own pages keep working.
"""
import pytest

from app.core.widget_origin import normalize_website, website_allowed

SITE = "kestrel01"


async def _site(mock_db, enforce=True, allowed=("https://LedgerGeeks.vercel.app/about", "*.ledgergeeks.com", "localhost")):
    await mock_db.create_site({
        "site_id": SITE, "url": "https://kestrel.example", "name": "Kestrel",
        "config": {"security": {"allowed_domains": list(allowed), "enforce_domain_validation": enforce}},
    })


def test_website_entries_are_normalised():
    assert normalize_website("https://www.My-Shop.vercel.app/about?x=1") == "my-shop.vercel.app"
    assert normalize_website("ledgergeeks.com") == "ledgergeeks.com"
    assert normalize_website("*.ledgergeeks.com") == "*.ledgergeeks.com"
    assert normalize_website("http://localhost:4200") == "localhost:4200"
    assert normalize_website("localhost:4200") == "localhost:4200"
    assert normalize_website("https://shop.com:443/x") == "shop.com"
    assert normalize_website("localhost") == "localhost"
    assert normalize_website("not a site") is None


def test_matching_handles_www_and_subdomains():
    allowed = ["https://ledgergeeks.vercel.app", "*.ledgergeeks.com"]
    assert website_allowed("ledgergeeks.vercel.app", allowed)
    assert website_allowed("blog.ledgergeeks.com", allowed) and website_allowed("ledgergeeks.com", allowed)
    assert not website_allowed("evil-ledgergeeks.vercel.app", allowed)


@pytest.mark.asyncio
async def test_listed_websites_and_webchat_itself_are_served(client, mock_db):
    await _site(mock_db)
    for origin in ("https://ledgergeeks.vercel.app", "https://www.ledgergeeks.vercel.app",
                   "https://shop.ledgergeeks.com", "http://localhost:4200", "http://test"):
        res = await client.get(f"/api/sites/{SITE}/config", headers={"Origin": origin})
        assert res.status_code == 200, origin


@pytest.mark.asyncio
async def test_other_websites_are_refused_everywhere_the_widget_calls(client, mock_db):
    await _site(mock_db)
    bad = {"Origin": "https://copycat.example"}
    checks = [
        await client.get(f"/api/sites/{SITE}/config", headers=bad),
        await client.post("/api/chat", json={"message": "Hi", "session_id": "s1", "site_id": SITE}, headers=bad),
        await client.get(f"/api/sites/{SITE}/handoff/availability", headers=bad),
        await client.post("/api/handoff", json={"session_id": "s1", "site_id": SITE, "reason": "user_request"}, headers=bad),
    ]
    assert [r.status_code for r in checks] == [403] * len(checks)
    assert "not enabled on this website" in checks[0].json()["detail"]


@pytest.mark.asyncio
async def test_a_request_with_no_website_is_refused_when_the_limit_is_on(client, mock_db):
    await _site(mock_db)
    res = await client.post("/api/chat", json={"message": "Hi", "session_id": "s1", "site_id": SITE})
    assert res.status_code == 403


@pytest.mark.asyncio
async def test_everyone_is_served_while_the_limit_is_off(client, mock_db):
    await _site(mock_db, enforce=False)
    res = await client.get(f"/api/sites/{SITE}/config", headers={"Origin": "https://copycat.example"})
    assert res.status_code == 200


def test_a_port_on_the_list_allows_only_that_port():
    """Regression: localhost:4200 on the list also let localhost:3000 use the chatbot."""
    allowed = ["http://localhost:4200"]
    assert website_allowed("localhost:4200", allowed)
    assert not website_allowed("localhost:3000", allowed)
    assert not website_allowed("localhost", allowed)
    assert website_allowed("localhost:3000", ["localhost"])          # no port: any port


@pytest.mark.asyncio
async def test_another_local_project_is_refused(client, mock_db):
    await _site(mock_db, allowed=("http://localhost:4200",))
    ok = await client.post("/api/chat", json={"message": "Hi", "session_id": "s1", "site_id": SITE},
                           headers={"Origin": "http://localhost:4200"})
    assert ok.status_code != 403
    other = await client.post("/api/chat", json={"message": "Hi", "session_id": "s1", "site_id": SITE},
                              headers={"Origin": "http://localhost:3000"})
    assert other.status_code == 403


@pytest.mark.asyncio
async def test_same_host_on_another_port_is_not_webchat_itself(client, mock_db):
    """Regression: WebChat on localhost:8000 treated every localhost page as its own."""
    await _site(mock_db, allowed=("https://ledgergeeks.com",))
    own = await client.get(f"/api/sites/{SITE}/config",
                           headers={"Origin": "http://webchat.local:8000", "Host": "webchat.local:8000"})
    assert own.status_code == 200
    other = await client.get(f"/api/sites/{SITE}/config",
                             headers={"Origin": "http://webchat.local:3000", "Host": "webchat.local:8000"})
    assert other.status_code == 403
