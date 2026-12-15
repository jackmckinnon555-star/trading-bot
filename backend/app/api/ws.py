"""WebSocket endpoint at /ws.

Wire protocol:
- Client connects → server adds client + starts writer task
- Client sends {"type":"subscribe","topics":[...]} OR {"type":"unsubscribe","topics":[...]}
- Server sends {"topic":"PING","ts":...} every 15s; client replies {"type":"PONG"}
- On disconnect, broadcaster prunes the client + cancels writer task

Optional bearer auth: WS_TOKEN env var; sent as ?token=... query param. Rejected with 4001 close code.
"""
import asyncio
import contextlib

import orjson
import structlog
from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect

from app.deps import get_broadcaster, get_settings
from app.ws.messages import utcnow_iso

log = structlog.get_logger("api.ws")
router = APIRouter(tags=["ws"])


@router.websocket("/ws")
async def ws_endpoint(
    websocket: WebSocket,
    broadcaster=Depends(get_broadcaster),
    settings=Depends(get_settings),
):
    # P.55 — dashboard-password auth (cloud deploys). The HTTP
    # middleware never sees websocket scopes, so the check lives here:
    # the browser sends the session cookie on a same-origin WS upgrade
    # (no frontend change needed); scripts may pass ?token=<password>
    # or ?token=<ws_token>. With no password set, behavior is
    # unchanged (optional ws_token below).
    # P.103 (G2) — a page on another web site (or a DNS-rebinding name) may
    # not open the app's websocket; the same rule as the HTTP origin guard.
    from app.middleware.origin_guard import refusal_reason

    _why = refusal_reason(websocket.scope, settings)
    if _why is not None:
        await websocket.close(code=1008)
        log.warning("ws.origin_refused", reason=_why)
        return
    dashboard_password = getattr(settings, "dashboard_password", "") or ""
    if dashboard_password:
        from app.middleware.auth import request_is_authenticated

        token = websocket.query_params.get("token") or ""
        token_ok = bool(token) and (
            token == dashboard_password
            or (settings.ws_token and token == settings.ws_token)
        )
        if not token_ok and not request_is_authenticated(
            websocket.scope, dashboard_password
        ):
            await websocket.close(code=4001)
            log.warning("ws.auth_rejected", reason="dashboard_password")
            return
    # Optional bearer-token auth
    elif settings.ws_token:
        token = websocket.query_params.get("token")
        if token != settings.ws_token:
            await websocket.close(code=4001)
            log.warning("ws.auth_rejected")
            return

    await websocket.accept()
    client_addr = websocket.client.host if websocket.client else "unknown"
    log.info("ws.connected", client=client_addr)

    # Register client + start writer task
    await broadcaster.add_client(websocket)

    # Heartbeat task
    heartbeat_task = asyncio.create_task(_heartbeat(websocket, broadcaster))

    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = orjson.loads(raw)
            except orjson.JSONDecodeError:
                log.warning("ws.malformed_json", raw=raw[:200])
                continue
            mtype = msg.get("type")
            if mtype == "subscribe":
                topics = msg.get("topics", [])
                if isinstance(topics, list):
                    await broadcaster.subscribe(websocket, topics)
                    log.debug("ws.subscribed", client=client_addr, topics=topics)
            elif mtype == "unsubscribe":
                topics = msg.get("topics")
                await broadcaster.unsubscribe(websocket, topics)
            elif mtype == "PONG":
                pass  # heartbeat reply; nothing to do
            elif mtype == "PING":
                # Client-initiated PING — respond directly
                await websocket.send_text(orjson.dumps({
                    "topic": "PONG",
                    "ts": utcnow_iso(),
                    "seq": 0,
                    "payload": {},
                }).decode())
            else:
                log.warning("ws.unknown_type", type=mtype)
    except WebSocketDisconnect:
        log.info("ws.disconnected", client=client_addr)
    except Exception:
        log.exception("ws.error", client=client_addr)
    finally:
        heartbeat_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await heartbeat_task
        await broadcaster.remove_client(websocket)


async def _heartbeat(ws: WebSocket, broadcaster) -> None:
    """Send PING every 15s. Client must respond with PONG within 45s or socket drops."""
    try:
        while True:
            await asyncio.sleep(15)
            await ws.send_text(orjson.dumps({
                "topic": "PING",
                "ts": utcnow_iso(),
                "seq": 0,
                "payload": {},
            }).decode())
    except (asyncio.CancelledError, WebSocketDisconnect):
        pass
    except Exception:
        log.exception("ws.heartbeat_error")
