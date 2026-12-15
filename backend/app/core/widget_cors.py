"""
CORS for the public widget endpoints.

The chat widget runs on customers' own websites, so its endpoints must answer
requests from any origin. They need no cookies (the widget never sends
credentials), so "Access-Control-Allow-Origin: *" is safe here. Everything else
(the dashboard API) keeps the strict CORS_ORIGINS list.
"""
import re
from typing import Iterable

WIDGET_PATHS = re.compile(
    r"^/api/("
    r"chat(/feedback|/stream)?"
    r"|handoff"
    r"|handoff/[^/]+/(messages|abandon)"
    r"|sites/[^/]+/(config|handoff/availability)"
    r"|widget/[^/]+(/.*)?"
    r")/?$"
)

ALLOW_METHODS = "GET, POST, OPTIONS"
ALLOW_HEADERS = "Content-Type, Accept"


def is_widget_path(path: str) -> bool:
    return bool(WIDGET_PATHS.match(path or ""))


def _without_cors(headers: Iterable) -> list:
    return [(k, v) for k, v in headers if not k.lower().startswith(b"access-control-")]


class WidgetCORSMiddleware:
    """Answer CORS for widget endpoints from any website; leave other paths alone."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not is_widget_path(scope.get("path", "")):
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers") or [])
        if b"origin" not in headers:
            await self.app(scope, receive, send)
            return

        # Preflight: answer here so the strict dashboard CORS list never rejects it
        if scope["method"] == "OPTIONS" and b"access-control-request-method" in headers:
            await send({
                "type": "http.response.start",
                "status": 204,
                "headers": [
                    (b"access-control-allow-origin", b"*"),
                    (b"access-control-allow-methods", ALLOW_METHODS.encode()),
                    (b"access-control-allow-headers", ALLOW_HEADERS.encode()),
                    (b"access-control-max-age", b"600"),
                    (b"content-length", b"0"),
                ],
            })
            await send({"type": "http.response.body", "body": b""})
            return

        async def send_with_cors(message):
            if message["type"] == "http.response.start":
                message = dict(message)
                message["headers"] = _without_cors(message.get("headers") or []) + [
                    (b"access-control-allow-origin", b"*"),
                ]
            await send(message)

        await self.app(scope, receive, send_with_cors)
