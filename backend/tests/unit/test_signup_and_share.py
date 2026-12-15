"""
Sign-up, the hosted chat link (with QR code) and the chat button corner.
"""
import pytest
from pydantic import ValidationError

from app.config import settings
from app.models.schemas import SiteAppearanceConfig


@pytest.mark.asyncio
async def test_signup_creates_a_site_owner_and_signs_in(client):
    res = await client.post("/api/auth/signup", json={"name": "Sara Malik", "email": "sara@example.com", "password": "Kestrel#Owner2026"})
    assert res.status_code == 201
    body = res.json()
    assert body["access_token"]
    assert body["user"]["role"] == "user"
    assert body["user"]["name"] == "Sara Malik"

    login = await client.post("/api/auth/login", json={"email": "sara@example.com", "password": "Kestrel#Owner2026"})
    assert login.status_code == 200


@pytest.mark.asyncio
async def test_signup_rejects_a_taken_email_and_a_weak_password(client):
    payload = {"name": "Tom Reid", "email": "tom@example.com", "password": "Clinic#Owner2026"}
    assert (await client.post("/api/auth/signup", json=payload)).status_code == 201
    again = await client.post("/api/auth/signup", json=payload)
    assert again.status_code == 409
    weak = await client.post("/api/auth/signup", json={**payload, "email": "tom2@example.com", "password": "short"})
    assert weak.status_code == 422


@pytest.mark.asyncio
async def test_signup_can_be_turned_off(client, monkeypatch):
    monkeypatch.setattr(settings, "ALLOW_SIGNUP", False)
    res = await client.post("/api/auth/signup", json={"name": "Ann Lee", "email": "ann@example.com", "password": "Clinic#Owner2026"})
    assert res.status_code == 403


@pytest.mark.asyncio
async def test_signup_page_is_served(client):
    res = await client.get("/signup")
    assert res.status_code == 200
    assert 'id="signup-name"' in res.text


@pytest.mark.asyncio
async def test_hosted_chat_page_and_qr_code(client, mock_db):
    await mock_db.create_site({
        "site_id": "kestrel01", "url": "https://kestrel.example", "name": "Kestrel <Physio>",
        "config": {"appearance": {"primary_color": "#123456"}},
    })
    page = await client.get("/chat/kestrel01")
    assert page.status_code == 200
    assert 'data-site-id="kestrel01"' in page.text
    assert 'data-display="page"' in page.text
    assert "Kestrel &lt;Physio&gt;" in page.text  # the site name is escaped
    assert "#123456" in page.text

    qr = await client.get("/chat/kestrel01/qr.svg")
    assert qr.status_code == 200
    assert qr.headers["content-type"].startswith("image/svg+xml")
    assert b"<svg" in qr.content

    download = await client.get("/chat/kestrel01/qr.svg?download=true")
    assert "attachment" in download.headers.get("content-disposition", "")


@pytest.mark.asyncio
async def test_hosted_chat_rejects_unknown_or_odd_site_ids(client):
    assert (await client.get("/chat/does-not-exist")).status_code == 404
    assert (await client.get("/chat/bad%22id")).status_code == 404
    assert (await client.get("/chat/does-not-exist/qr.svg")).status_code == 404


def test_chat_button_can_sit_in_any_corner():
    for corner in ("bottom-right", "bottom-left", "top-right", "top-left"):
        assert SiteAppearanceConfig(position=corner).position == corner
    with pytest.raises(ValidationError):
        SiteAppearanceConfig(position="middle")


def test_qr_link_matches_the_address_the_dashboard_shows():
    """Bug: the QR code used SITE_URL (often localhost) while the dashboard showed the real address."""
    from starlette.requests import Request
    from app.main import _chat_link
    scope = {"type": "http", "scheme": "http", "server": ("10.0.0.5", 8000), "path": "/", "query_string": b"",
             "headers": [(b"host", b"webchat.example.com"), (b"x-forwarded-proto", b"https")]}
    assert _chat_link("kestrel01", Request(scope)) == "https://webchat.example.com/chat/kestrel01"


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["http://localhost:5173", "https://kestrel-physio.co.uk"])
async def test_widget_works_from_any_website(client, origin):
    """Bug: the widget got 400 Bad Request on customers' sites because CORS only allowed localhost ports."""
    pre = await client.options("/api/chat", headers={
        "Origin": origin, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"})
    assert pre.status_code == 204
    assert pre.headers["access-control-allow-origin"] == "*"
    for path in ("/api/sites/kestrel01/config", "/api/handoff/abc123/messages", "/api/sites/kestrel01/handoff/availability"):
        res = await client.get(path, headers={"Origin": origin})
        assert res.headers.get("access-control-allow-origin") == "*", path


@pytest.mark.asyncio
async def test_dashboard_api_stays_closed_to_other_websites(client):
    pre = await client.options("/api/auth/users", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert pre.status_code == 400
    assert "access-control-allow-origin" not in pre.headers


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/widget/chatbot.js", "/js/app.js", "/css/styles.css"])
async def test_browsers_recheck_the_widget_and_dashboard_files(client, path):
    """Bug: browsers kept an old widget for hours after an update, because no Cache-Control was sent."""
    res = await client.get(path)
    assert res.status_code == 200
    assert res.headers["cache-control"] == "no-cache"
    again = await client.get(path, headers={"If-None-Match": res.headers["etag"]})
    assert again.status_code == 304
