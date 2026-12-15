"""
WebSocket endpoints for live chats between visitors and the team.

  /ws/handoff/{handoff_id}?session=<visitor session>   the visitor's widget
  /ws/handoff/{handoff_id}?token=<dashboard token>     an agent with the chat open
  /ws/handoffs?token=<dashboard token>                 the dashboard queue and badge

Sending still goes through the REST endpoints (they validate, rate-limit and
save to PostgreSQL); the sockets push what was saved to everyone watching.
"""
import asyncio
from typing import List, Optional

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from loguru import logger

from app.core.site_access import assigned_site_ids, can_access_handoff_session, is_admin, is_agent
from app.database import get_database
from app.services.auth import AuthService, decode_token
from app.services.realtime import hub, to_json

router = APIRouter(tags=["realtime"])

PING_SECONDS = 25
# Close codes in the 4000 range are free for applications
CLOSE_UNAUTHORIZED = 4401
CLOSE_FORBIDDEN = 4403
CLOSE_NOT_FOUND = 4404


async def _user_from_token(token: Optional[str]) -> Optional[dict]:
    if not token:
        return None
    data = decode_token(token)
    if not data or not data.user_id:
        return None
    db = await get_database()
    return await AuthService(db).get_user_by_id(data.user_id)


async def _pump(websocket: WebSocket, channels: List[str], hello: dict) -> None:
    """Send `hello`, then every event on `channels`, until the client goes away."""
    queue = hub.subscribe(channels)
    try:
        await websocket.send_text(to_json(hello))

        async def reader():
            # Clients only listen; reading lets us notice a closed socket at once.
            while True:
                await websocket.receive_text()

        reader_task = asyncio.create_task(reader())
        try:
            while True:
                getter = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait({getter, reader_task}, timeout=PING_SECONDS, return_when=asyncio.FIRST_COMPLETED)
                if reader_task in done:
                    getter.cancel()
                    break
                if getter in done:
                    await websocket.send_text(to_json(getter.result()))
                else:
                    getter.cancel()
                    await websocket.send_text('{"type":"ping"}')
        finally:
            reader_task.cancel()
    except (WebSocketDisconnect, RuntimeError):
        pass
    except Exception as e:  # never let one socket take the server down
        logger.warning(f"WebSocket closed with error: {e}")
    finally:
        hub.unsubscribe(queue, channels)


@router.websocket("/ws/handoff/{handoff_id}")
async def handoff_socket(websocket: WebSocket, handoff_id: str):
    session = websocket.query_params.get("session")
    token = websocket.query_params.get("token")
    await websocket.accept()

    db = await get_database()
    handoff = await db.get_handoff_session(handoff_id)
    if not handoff:
        await websocket.close(code=CLOSE_NOT_FOUND)
        return

    if token:
        user = await _user_from_token(token)
        if not user:
            await websocket.close(code=CLOSE_UNAUTHORIZED)
            return
        site = await db.get_site(handoff["site_id"])
        if not can_access_handoff_session(user, handoff["site_id"], site):
            await websocket.close(code=CLOSE_FORBIDDEN)
            return
    elif not session or session != handoff.get("session_id"):
        # A visitor may only follow their own chat
        await websocket.close(code=CLOSE_FORBIDDEN)
        return

    await _pump(websocket, [f"handoff:{handoff_id}"], {
        "type": "hello",
        "handoff_id": handoff_id,
        "status": handoff.get("status"),
        "agent_name": handoff.get("assigned_agent_name"),
    })


@router.websocket("/ws/handoffs")
async def queue_socket(websocket: WebSocket):
    token = websocket.query_params.get("token")
    await websocket.accept()
    user = await _user_from_token(token)
    if not user:
        await websocket.close(code=CLOSE_UNAUTHORIZED)
        return

    if is_admin(user):
        channels = ["sites:all"]
    elif is_agent(user):
        channels = [f"site:{sid}" for sid in assigned_site_ids(user)]
    else:
        db = await get_database()
        sites = await db.list_sites(user_id=str(user["_id"]))
        channels = [f"site:{s['site_id']}" for s in sites]

    await _pump(websocket, channels, {"type": "hello", "channels": len(channels)})
