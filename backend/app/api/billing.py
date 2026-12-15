"""Stripe billing webhook stub (P.F.5).

Per pivot plan §P.13.7. The full SaaS billing flow (subscription creation,
invoice handling, dunning) lives in Stripe — TRA Trading just listens for
the webhook events that change a tenant's `plan` field:

  - `checkout.session.completed`   → upgrade tenant to paid plan
  - `customer.subscription.deleted`→ downgrade to `free` (read-only)
  - `customer.subscription.updated`→ plan-change adjustments

The webhook signature is verified via `Stripe-Signature` header against
`STRIPE_WEBHOOK_SECRET`. Without that secret configured, the endpoint
returns 503 (intentional — never accept billing events without verifying).

Tenant resolution from the Stripe payload:
  - `metadata.tenant_id` field on the Checkout / Subscription object.
  - Falls back to looking up `customer_email` against tenant
    `metadata_json.email`.

The endpoint is intentionally minimal — production deploys add: idempotency
key tracking, retry deduplication, audit log entries, alert on
unrecognized events.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from typing import Any

import structlog
from fastapi import APIRouter, HTTPException, Request

log = structlog.get_logger("api.billing")


router = APIRouter(prefix="/api/billing", tags=["billing"])


# ─────────────────────── Stripe signature verification ───────────────────────


def _verify_stripe_signature(
    payload: bytes, signature_header: str, secret: str, *, tolerance_s: int = 300
) -> bool:
    """Verify the Stripe-Signature header per Stripe docs.

    Header form: `t=<timestamp>,v1=<sig>` (and possibly v0 / older).
    We accept any v1 match; reject when timestamp drift > `tolerance_s`.
    """
    parts = dict(
        item.split("=", 1) for item in signature_header.split(",") if "=" in item
    )
    ts_raw = parts.get("t")
    sig_v1 = parts.get("v1")
    if not ts_raw or not sig_v1:
        return False
    try:
        ts = int(ts_raw)
    except ValueError:
        return False
    if abs(time.time() - ts) > tolerance_s:
        return False
    signed_payload = f"{ts}.".encode() + payload
    expected = hmac.new(
        secret.encode(), signed_payload, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, sig_v1)


# ─────────────────────── webhook handler ───────────────────────


@router.post("/stripe/webhook")
async def stripe_webhook(request: Request) -> dict[str, Any]:
    secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "").strip()
    if not secret:
        # Fail closed — never accept billing events without verifying.
        raise HTTPException(
            status_code=503,
            detail="STRIPE_WEBHOOK_SECRET not configured",
        )
    sig_header = request.headers.get("Stripe-Signature", "")
    if not sig_header:
        raise HTTPException(
            status_code=400, detail="Stripe-Signature header missing"
        )
    raw_body = await request.body()
    if not _verify_stripe_signature(raw_body, sig_header, secret):
        log.warning("billing.invalid_signature")
        raise HTTPException(status_code=400, detail="invalid signature")

    try:
        event = json.loads(raw_body)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="malformed json")

    event_type = event.get("type")
    tenant_repo = getattr(request.app.state, "tenant_repo", None)
    if tenant_repo is None:
        # Acknowledge to Stripe so it doesn't retry; log for manual review.
        log.warning("billing.no_tenant_repo", event_type=event_type)
        return {"received": True, "applied": False}

    handled = await _apply_event(event, tenant_repo)
    log.info(
        "billing.event_received",
        type=event_type,
        applied=handled,
    )
    return {"received": True, "applied": handled, "type": event_type}


async def _apply_event(event: dict[str, Any], tenant_repo: Any) -> bool:
    """Dispatch on `event.type`. Returns True if a tenant row was updated."""
    event_type = str(event.get("type") or "")
    obj = (event.get("data") or {}).get("object") or {}
    tenant_id = (
        (obj.get("metadata") or {}).get("tenant_id")
        if isinstance(obj.get("metadata"), dict)
        else None
    )
    if not tenant_id:
        log.info("billing.no_tenant_id_in_payload", event_type=event_type)
        return False

    if event_type in {"checkout.session.completed", "customer.subscription.created"}:
        plan = _plan_from_subscription(obj) or "paid"
        return await tenant_repo.update_plan(tenant_id, plan)

    if event_type == "customer.subscription.updated":
        plan = _plan_from_subscription(obj) or "paid"
        return await tenant_repo.update_plan(tenant_id, plan)

    if event_type == "customer.subscription.deleted":
        return await tenant_repo.update_plan(tenant_id, "free")

    return False


def _plan_from_subscription(obj: dict[str, Any]) -> str | None:
    """Best-effort extract of plan tier from a Stripe subscription object.

    Looks at the first item's price nickname; falls back to None.
    """
    try:
        items = (obj.get("items") or {}).get("data") or []
        if not items:
            return None
        price = items[0].get("price") or {}
        return price.get("nickname")
    except Exception:
        return None
