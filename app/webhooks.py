"""Standard Webhooks signature verification and Pey webhook processing."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from standardwebhooks.webhooks import Webhook, WebhookVerificationError

from app.db import apply_verified_payment
from app.pey_client import amount_to_centavos

logger = logging.getLogger("fiao.webhooks")

SUPPORTED_PAYMENT_EVENTS = {
    "codi.qr.payment_received",
    "codi.pn.payment_received",
}


class InvalidWebhookSignatureError(Exception):
    """Raised when standardwebhooks verification fails."""


def verify_and_parse_pey_webhook(
    raw_body: bytes,
    headers: Mapping[str, str],
    secret: str,
) -> tuple[dict[str, Any], str | None]:
    """Verify Standard Webhooks signature against raw bytes and parse JSON payload."""
    if not secret:
        raise ValueError("PEY_WEBHOOK_SECRET no configurado")

    normalized_headers = {str(k).lower(): str(v) for k, v in headers.items()}
    wh = Webhook(secret)
    try:
        wh.verify(raw_body, normalized_headers)
    except WebhookVerificationError as exc:
        raise InvalidWebhookSignatureError("Firma de webhook inválida") from exc

    payload = json.loads(raw_body.decode("utf-8"))
    webhook_id = normalized_headers.get("webhook-id") or normalized_headers.get("svix-id")
    return payload, webhook_id


def process_pey_webhook(
    db_path: Path,
    *,
    raw_body: bytes,
    headers: Mapping[str, str],
    secret: str,
) -> dict[str, Any]:
    """Verify signature and idempotently apply payment event without logging sensitive fields."""
    payload, webhook_id = verify_and_parse_pey_webhook(raw_body, headers, secret)
    event_type = str(payload.get("type", ""))
    if event_type not in SUPPORTED_PAYMENT_EVENTS:
        logger.info("Ignored Pey webhook event type=%s", event_type)
        return {"ok": True, "ignored": True, "type": event_type}

    tx_id = payload.get("transactionId")
    amount = payload.get("amount")
    if not tx_id or amount is None:
        raise ValueError("Payload de webhook incompleto")

    metadata = payload.get("metadata") or {}
    ext_meta = metadata.get("externalMetadata") or {}
    cobro_id_hint = ext_meta.get("cobro_id")
    pey_id_hint = payload.get("codiQrId") or payload.get("codiId")
    num_ref_hint = payload.get("numRef")
    date_paid = payload.get("datePaid")

    result = apply_verified_payment(
        db_path,
        transaction_id=str(tx_id),
        webhook_id=webhook_id,
        amount_centavos=amount_to_centavos(amount),
        date_paid=int(date_paid) if date_paid is not None else None,
        cobro_id_hint=cobro_id_hint,
        pey_id_hint=str(pey_id_hint) if pey_id_hint else None,
        num_ref_hint=str(num_ref_hint) if num_ref_hint else None,
    )
    logger.info(
        "Processed Pey webhook type=%s cobro_id=%s resultado=%s idempotent=%s",
        event_type,
        result.get("cobro_id"),
        result.get("resultado"),
        result.get("idempotent"),
    )
    return {"ok": True, "type": event_type, **result}
