"""Async HTTP client for Pey CoDi API (https://api.pey.mx)."""

from __future__ import annotations

import logging
import math
import re
import unicodedata
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

import httpx

# Guarantee httpx/httpcore never log request payloads (such as phoneNumber) or auth headers.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

logger = logging.getLogger("fiao.pey")

NUM_REF_RE = re.compile(r"^[0-9]{1,7}$")
PHONE_RE = re.compile(r"^\d{10}$")


class PeyError(Exception):
    """Raised when Pey API rejects a request or times out."""


def sanitize_concept(raw: str) -> str:
    """Normalize text to clean ASCII <= 40 chars without emojis for CoDi bank compatibility."""
    normalized = unicodedata.normalize("NFKD", raw or "")
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^A-Za-z0-9 .-]", " ", ascii_text)
    collapsed = re.sub(r"\s+", " ", cleaned).strip()
    if not collapsed:
        return "Compra Fiao"
    return collapsed[:40].strip()


def amount_to_centavos(value: int | float | str | Decimal) -> int:
    """Convert MXN decimal amount to integer centavos safely."""
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Monto inválido") from exc
    return int((dec * Decimal(100)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def centavos_to_pey_amount(centavos: int) -> float:
    """Convert integer centavos to MXN float with 2 decimal places."""
    return float((Decimal(centavos) / Decimal(100)).quantize(Decimal("0.01")))


def parse_date_paid(value: Any) -> int | None:
    """Parse Pey datePaid (epoch s, epoch ms, or ISO-8601 string) safely to Unix seconds."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            return None
        ts = int(value)
        return ts // 1000 if ts > 10_000_000_000 else ts
    raw = str(value).strip()
    if not raw:
        return None
    if re.fullmatch(r"-?\d+(?:\.\d+)?", raw):
        ts = int(float(raw))
        return ts // 1000 if ts > 10_000_000_000 else ts
    iso = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


class PeyClient:
    """Async client wrapping live-verified Pey endpoints."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.pey.mx",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._transport = transport

    def _build_client(self, timeout_seconds: float) -> httpx.AsyncClient:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "Fiao/0.1",
        }
        return httpx.AsyncClient(
            base_url=self._base_url,
            headers=headers,
            timeout=httpx.Timeout(timeout_seconds),
            transport=self._transport,
        )

    async def create_qr(
        self,
        *,
        cobro_id: int,
        num_ref: str,
        amount_centavos: int,
        concept: str,
        expiration: int,
    ) -> dict[str, str]:
        """POST /codi/qr -> HTTP 201 -> {"id": "...", "qrString": "..."}."""
        if expiration < 360:
            raise ValueError("expiration debe ser >= 360 segundos")
        if not NUM_REF_RE.fullmatch(num_ref):
            raise ValueError("numRef debe cumplir ^[0-9]{1,7}$")

        payload = {
            "amount": centavos_to_pey_amount(amount_centavos),
            "concept": sanitize_concept(concept),
            "expiration": int(expiration),
            "numRef": num_ref,
            "metadata": {"cobro_id": str(cobro_id)},
        }

        try:
            async with self._build_client(10.0) as client:
                resp = await client.post("/codi/qr", json=payload)
        except httpx.HTTPError as exc:
            logger.warning("Pey create_qr network error for cobro_id=%s: %s", cobro_id, type(exc).__name__)
            raise PeyError("Error de conexión al crear QR CoDi") from exc

        if resp.status_code in (401, 403):
            logger.warning("Pey create_qr auth error cobro_id=%s status=%s", cobro_id, resp.status_code)
            raise PeyError(
                f"Pey rechazó la autenticación (HTTP {resp.status_code}). Verifica que PEY_API_KEY en .env sea tu API Key real y esté activa."
            )

        if resp.status_code not in (200, 201):
            logger.warning("Pey create_qr rejected cobro_id=%s status=%s", cobro_id, resp.status_code)
            raise PeyError(f"Pey rechazó creación de QR (HTTP {resp.status_code})")

        data = resp.json()
        pey_id = data.get("id")
        qr_string = data.get("qrString")
        if not pey_id or not qr_string:
            raise PeyError("Respuesta incompleta de Pey al crear QR")
        return {"pey_id": str(pey_id), "qr_string": str(qr_string)}

    async def create_push(
        self,
        *,
        cobro_id: int,
        num_ref: str,
        amount_centavos: int,
        phone_number: str,
        concept: str,
        expiration: int,
    ) -> dict[str, str]:
        """POST /codi/pn -> HTTP 200 -> {"transactionId": "...", "codiId": "..."}."""
        if expiration < 360:
            raise ValueError("expiration debe ser >= 360 segundos")
        if not NUM_REF_RE.fullmatch(num_ref):
            raise ValueError("numRef debe cumplir ^[0-9]{1,7}$")
        if not PHONE_RE.fullmatch(phone_number):
            raise ValueError("phoneNumber debe tener 10 dígitos")

        payload = {
            "amount": centavos_to_pey_amount(amount_centavos),
            "phoneNumber": phone_number,
            "concept": sanitize_concept(concept),
            "expiration": int(expiration),
            "numRef": num_ref,
            "metadata": {"cobro_id": str(cobro_id)},
        }

        try:
            async with self._build_client(10.0) as client:
                resp = await client.post("/codi/pn", json=payload)
        except httpx.HTTPError as exc:
            # Never log or embed phone_number in exception messages.
            logger.warning("Pey create_push network error for cobro_id=%s: %s", cobro_id, type(exc).__name__)
            raise PeyError("Error de conexión al enviar CoDi Push") from exc

        if resp.status_code in (401, 403):
            logger.warning("Pey create_push auth error cobro_id=%s status=%s", cobro_id, resp.status_code)
            raise PeyError(
                f"Pey rechazó la autenticación (HTTP {resp.status_code}). Verifica que PEY_API_KEY en .env sea tu API Key real y esté activa."
            )

        if resp.status_code not in (200, 201):
            logger.warning("Pey create_push rejected cobro_id=%s status=%s", cobro_id, resp.status_code)
            raise PeyError(f"Pey rechazó CoDi Push (HTTP {resp.status_code})")

        data = resp.json()
        pey_id = data.get("codiId") or data.get("transactionId") or data.get("id")
        if not pey_id:
            raise PeyError("Respuesta incompleta de Pey al enviar CoDi Push")
        return {"pey_id": str(pey_id)}

    async def reconcile_qr(self, *, qr_id: str) -> list[dict[str, Any]]:
        """GET /transaction/codi/qr/{id} -> HTTP 200 -> paid transactions."""
        try:
            async with self._build_client(6.0) as client:
                resp = await client.get(f"/transaction/codi/qr/{qr_id}")
        except httpx.HTTPError as exc:
            logger.warning("Pey reconcile_qr network error for qr_id=%s: %s", qr_id, type(exc).__name__)
            return []

        if resp.status_code != 200:
            logger.warning("Pey reconcile_qr status=%s for qr_id=%s", resp.status_code, qr_id)
            return []

        data = resp.json()
        items = data.get("items") or []
        paid_entries: list[dict[str, Any]] = []
        for item in items:
            if str(item.get("status", "")).upper() != "PAID":
                continue
            tx_id = item.get("id") or item.get("transactionId")
            if not tx_id or item.get("amount") is None:
                continue
            metadata = item.get("metadata") or {}
            ext_meta = metadata.get("externalMetadata") or {}
            # Explicitly ignore metadata.clabe or any bank account fields.
            paid_entries.append(
                {
                    "transaction_id": str(tx_id),
                    "amount_centavos": amount_to_centavos(item["amount"]),
                    "date_paid": parse_date_paid(item.get("datePaid")),
                    "cobro_id_hint": ext_meta.get("cobro_id"),
                }
            )
        return paid_entries
