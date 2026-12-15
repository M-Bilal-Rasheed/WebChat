"""
In-process publish/subscribe hub for live chat updates over WebSockets.

Channels:
  handoff:<handoff_id>  every message and status change of one live chat
                        (the visitor's widget and the agent who has it open)
  site:<site_id>        "something changed" notices for the dashboard queue
  sites:all             the same notices for admins, who see every site

Site notices carry only ids and the event type, never message text, so a
dashboard learns *that* something changed and reloads the queue through the
normal API, which applies each user's access rules.

Events travel through PostgreSQL LISTEN/NOTIFY when the app is connected to
PostgreSQL, so every server process (several workers, or several servers on the
same database) hears every event and passes it to its own sockets. Without a
listener (tests, or while the connection is being re-opened) events are
delivered inside this process only.
"""
import asyncio
import json
from collections import defaultdict
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from loguru import logger

QUEUE_SIZE = 200


def _default(obj: Any):
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    return str(obj)


def to_json(event: Dict) -> str:
    return json.dumps(event, default=_default)


class RealtimeHub:
    def __init__(self) -> None:
        self._subscribers: Dict[str, Set[asyncio.Queue]] = defaultdict(set)

    def subscribe(self, channels: Iterable[str]) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_SIZE)
        for channel in channels:
            self._subscribers[channel].add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue, channels: Iterable[str]) -> None:
        for channel in channels:
            subs = self._subscribers.get(channel)
            if subs is None:
                continue
            subs.discard(queue)
            if not subs:
                self._subscribers.pop(channel, None)

    def publish(self, channel: str, event: Dict) -> int:
        delivered = 0
        for queue in list(self._subscribers.get(channel, ())):
            try:
                queue.put_nowait(event)
                delivered += 1
            except asyncio.QueueFull:
                logger.warning(f"Realtime subscriber on {channel} is too slow; dropping an update")
        return delivered

    def subscriber_count(self, channel: str) -> int:
        return len(self._subscribers.get(channel, ()))


hub = RealtimeHub()


NOTIFY_LIMIT = 7900  # PostgreSQL rejects NOTIFY payloads of 8000 bytes or more


class PostgresBridge:
    """Carries hub events between server processes with LISTEN/NOTIFY."""

    def __init__(self, local_hub: RealtimeHub) -> None:
        self.hub = local_hub
        self.db = None
        self.conn = None
        self.active = False
        self._retry: Optional[asyncio.Task] = None
        self._stopping = False

    async def start(self, db) -> None:
        if not hasattr(db, "open_listener"):
            return  # not PostgreSQL (tests use an in-memory database)
        self.db = db
        self._stopping = False
        await self._connect()

    async def _connect(self) -> None:
        try:
            self.conn = await self.db.open_listener(self._on_notify, self._on_lost)
            self.active = True
            logger.info(f"Live chat events use PostgreSQL LISTEN/NOTIFY ({self.db.live_channel})")
        except Exception as e:
            self.active = False
            logger.warning(f"Live chat LISTEN failed ({e}); delivering events in this process and retrying")
            self._schedule_retry()

    def _schedule_retry(self, delay: float = 5.0) -> None:
        if self._stopping or (self._retry and not self._retry.done()):
            return

        async def retry():
            await asyncio.sleep(delay)
            if not self._stopping and not self.active:
                await self._connect()

        self._retry = asyncio.create_task(retry())

    def _on_notify(self, conn, pid, channel, payload) -> None:
        try:
            for item in json.loads(payload)["items"]:
                self.hub.publish(item["channel"], item["event"])
        except Exception as e:
            logger.warning(f"Ignoring a malformed live event: {e}")

    def _on_lost(self, conn) -> None:
        self.active = False
        self.conn = None
        if not self._stopping:
            logger.warning("Live chat LISTEN connection lost; reconnecting")
            self._schedule_retry(1.0)

    async def emit(self, items: List[Tuple[str, Dict]]) -> None:
        """Deliver (channel, event) pairs everywhere with a single NOTIFY round trip."""
        if self.active and self.db is not None:
            payload = _payload(items)
            if len(payload.encode("utf-8")) > NOTIFY_LIMIT:
                # Too long for NOTIFY: send message ids only; clients fetch the text through the API
                payload = _payload([(c, _slim(e)) for c, e in items])
            if len(payload.encode("utf-8")) <= NOTIFY_LIMIT:
                try:
                    await self.db.notify(payload)
                    return
                except Exception as e:
                    logger.warning(f"NOTIFY failed ({e}); delivering in this process")
        for channel, event in items:
            self.hub.publish(channel, event)

    async def stop(self) -> None:
        self._stopping = True
        self.active = False
        if self._retry and not self._retry.done():
            self._retry.cancel()
        if self.conn is not None:
            try:
                await self.conn.close()
            except Exception:
                pass
            self.conn = None


def _payload(items: List[Tuple[str, Dict]]) -> str:
    return to_json({"items": [{"channel": c, "event": e} for c, e in items]})


def _slim(event: Dict) -> Dict:
    if event.get("type") != "message" or not isinstance(event.get("message"), dict):
        return event
    message = {k: event["message"].get(k) for k in ("id", "role", "sender_name", "timestamp")}
    message["truncated"] = True
    return {**event, "message": message}


bridge = PostgresBridge(hub)


def _site_items(site_id: Optional[str], event: Dict) -> List[Tuple[str, Dict]]:
    event = {**event, "site_id": site_id}
    items = [(f"site:{site_id}", event)] if site_id else []
    return items + [("sites:all", event)]


async def publish_handoff_message(handoff_id: str, site_id: Optional[str], message: Optional[Dict]) -> None:
    """A visitor or agent message was saved."""
    if not message:
        return
    await bridge.emit([(f"handoff:{handoff_id}", {"type": "message", "handoff_id": handoff_id, "message": message})]
                      + _site_items(site_id, {"type": "handoff_updated", "handoff_id": handoff_id}))


async def publish_handoff_status(handoff_id: str, site_id: Optional[str], status: str, agent_name: Optional[str] = None) -> None:
    """A chat was claimed, assigned, resolved or abandoned."""
    await bridge.emit([(f"handoff:{handoff_id}", {"type": "status", "handoff_id": handoff_id, "status": status, "agent_name": agent_name})]
                      + _site_items(site_id, {"type": "handoff_updated", "handoff_id": handoff_id, "status": status}))


async def publish_handoff_created(handoff_id: str, site_id: Optional[str], visitor_name: Optional[str] = None) -> None:
    """A visitor asked for a person (or asked again while waiting)."""
    await bridge.emit(_site_items(site_id, {"type": "handoff_created", "handoff_id": handoff_id, "visitor_name": visitor_name}))
