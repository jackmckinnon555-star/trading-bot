"""P.103 round 22 (security#4) — no other web site may frame this app.

Nothing told a browser the dashboard must not be shown inside another
site's frame, so a page could overlay it and trick a click onto KILL or the
mode switch (clickjacking). Every HTTP response now carries
``X-Frame-Options: SAMEORIGIN`` and ``Content-Security-Policy:
frame-ancestors 'self'``. Same-origin framing stays allowed: the Reports
drawer shows the generated reports in an iframe.

A response that already sets either header keeps its own value. Pure ASGI;
websocket and lifespan scopes pass through untouched.
"""
from __future__ import annotations

from starlette.types import ASGIApp, Message, Receive, Scope, Send

_FRAME_HEADERS = (
    (b"x-frame-options", b"SAMEORIGIN"),
    (b"content-security-policy", b"frame-ancestors 'self'"),
)


class FrameGuardMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def _send(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                present = {bytes(k).lower() for k, _v in headers}
                for key, value in _FRAME_HEADERS:
                    if key not in present:
                        headers.append((key, value))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, _send)
