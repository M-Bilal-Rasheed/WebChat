"""
Live chat over WebSockets: messages and status changes reach the visitor and the
dashboard as soon as they are saved, and nobody can follow a chat that is not theirs.
"""
import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.services.auth import AuthService, UserCreate, UserRole, create_access_token
from app.services.realtime import RealtimeHub


async def _admin_token(mock_db) -> str:
    user = await AuthService(mock_db).create_user(
        UserCreate(email="amira@example.com", password="WebChat#2026", name="Amira Khan"), role=UserRole.ADMIN
    )
    await mock_db.create_site({"site_id": "kestrel", "url": "https://kestrel.example", "name": "Kestrel Physio",
                               "user_id": str(user["_id"])})
    return create_access_token({"sub": str(user["_id"]), "email": user["email"], "role": "admin"})


def _receive_until(ws, wanted_type, limit=5):
    for _ in range(limit):
        event = ws.receive_json()
        if event.get("type") == wanted_type:
            return event
    raise AssertionError(f"no {wanted_type} event")


@pytest.mark.asyncio
async def test_visitor_gets_the_agent_reply_and_status_live(app, mock_db):
    client = TestClient(app)
    token = await _admin_token(mock_db)
    created = client.post("/api/handoff", json={"session_id": "visitor-1", "site_id": "kestrel", "reason": "user_request"})
    handoff_id = created.json()["handoff_id"]

    with client.websocket_connect(f"/ws/handoff/{handoff_id}?session=visitor-1") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and hello["status"] == "pending"

        sent = client.post(f"/api/handoff/{handoff_id}/agent-message", json={"content": "At the end of November"},
                           headers={"Authorization": f"Bearer {token}"})
        assert sent.status_code == 200

        status = _receive_until(ws, "status")
        assert status["status"] == "active" and status["agent_name"] == "Amira Khan"
        message = _receive_until(ws, "message")
        assert message["message"]["content"] == "At the end of November"
        assert message["message"]["role"] == "agent"
        assert message["message"]["id"] == sent.json()["message"]["id"]  # same id, so clients can drop repeats


@pytest.mark.asyncio
async def test_agent_sees_the_visitor_message_live(app, mock_db):
    client = TestClient(app)
    token = await _admin_token(mock_db)
    handoff_id = client.post("/api/handoff", json={"session_id": "visitor-2", "site_id": "kestrel", "reason": "user_request"}).json()["handoff_id"]

    with client.websocket_connect(f"/ws/handoff/{handoff_id}?token={token}") as ws:
        ws.receive_json()  # hello
        client.post(f"/api/handoff/{handoff_id}/messages", json={"content": "Is there parking?", "sender_name": "Claire"})
        message = _receive_until(ws, "message")
        assert message["message"]["content"] == "Is there parking?"
        assert message["message"]["role"] == "visitor"


@pytest.mark.asyncio
async def test_nobody_can_follow_someone_elses_chat(app, mock_db):
    client = TestClient(app)
    handoff_id = client.post("/api/handoff", json={"session_id": "visitor-3", "site_id": "kestrel", "reason": "user_request"}).json()["handoff_id"]

    for url in (f"/ws/handoff/{handoff_id}", f"/ws/handoff/{handoff_id}?session=someone-else",
                f"/ws/handoff/{handoff_id}?token=not-a-token", "/ws/handoff/no-such-chat?session=visitor-3"):
        with client.websocket_connect(url) as ws:
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_json()
            assert closed.value.code in (4401, 4403, 4404), url


@pytest.mark.asyncio
async def test_dashboard_hears_about_new_requests_without_message_text(app, mock_db):
    client = TestClient(app)
    token = await _admin_token(mock_db)
    with client.websocket_connect(f"/ws/handoffs?token={token}") as ws:
        assert ws.receive_json()["type"] == "hello"
        handoff_id = client.post("/api/handoff", json={"session_id": "visitor-4", "site_id": "kestrel", "reason": "user_request"}).json()["handoff_id"]
        created = _receive_until(ws, "handoff_created")
        assert created["handoff_id"] == handoff_id and created["site_id"] == "kestrel"

        client.post(f"/api/handoff/{handoff_id}/messages", json={"content": "My card number is private"})
        updated = _receive_until(ws, "handoff_updated")
        assert "message" not in updated and "private" not in str(updated)


@pytest.mark.asyncio
async def test_dashboard_socket_needs_a_valid_token(app):
    client = TestClient(app)
    with client.websocket_connect("/ws/handoffs?token=bad") as ws:
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == 4401


def test_hub_delivers_only_to_subscribers_of_a_channel():
    hub = RealtimeHub()
    a = hub.subscribe(["handoff:a"])
    b = hub.subscribe(["handoff:b"])
    assert hub.publish("handoff:a", {"type": "message"}) == 1
    assert a.qsize() == 1 and b.qsize() == 0
    hub.unsubscribe(a, ["handoff:a"])
    assert hub.subscriber_count("handoff:a") == 0
