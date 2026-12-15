"""Comprehensive integration tests for Fiao Phase 1."""

from __future__ import annotations

import base64
import json
import logging
import math
import re
import sqlite3
import time
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from standardwebhooks.webhooks import Webhook
from starlette.requests import Request

from app.config import BASE_DIR, Settings
from app.db import immediate_tx, init_db, open_db
from app.main import create_app
from app.pey_client import PeyClient, parse_date_paid, sanitize_concept
from app.rate_limit import SlidingWindowRateLimiter

TEST_WEBHOOK_SECRET = "whsec_" + base64.b64encode(b"fiao-test-secret-32-bytes-key!!!").decode("ascii")


def _make_settings(tmp_path: Path, *, demo_mode: bool = True) -> Settings:
    data_dir = tmp_path / "data"
    return Settings(
        pey_api_key="pey_test_dummy_key",
        pey_webhook_secret=TEST_WEBHOOK_SECRET,
        pey_base_url="https://api.pey.mx",
        demo_mode=demo_mode,
        cobro_expiration_seconds=600,
        data_dir=data_dir,
        db_path=data_dir / "fiao.db",
        uploads_dir=data_dir / "uploads",
        cv_model_path=tmp_path / "models" / "missing.onnx",
    )


def _sign_webhook(payload: dict, *, msg_id: str) -> tuple[bytes, dict[str, str]]:
    raw_str = json.dumps(payload, separators=(",", ":"))
    now = datetime.now(timezone.utc)
    wh = Webhook(TEST_WEBHOOK_SECRET)
    signature = wh.sign(msg_id, now, raw_str)
    headers = {
        "webhook-id": msg_id,
        "webhook-timestamp": str(int(now.timestamp())),
        "webhook-signature": signature,
        "content-type": "application/json",
    }
    return raw_str.encode("utf-8"), headers


def _make_jpeg_bytes(width: int, height: int, *, exif_orientation: int | None = None) -> bytes:
    img = Image.new("RGB", (width, height), (120, 180, 90))
    buf = BytesIO()
    if exif_orientation is not None:
        exif = img.getexif()
        exif[0x0112] = exif_orientation
        img.save(buf, format="JPEG", exif=exif)
    else:
        img.save(buf, format="JPEG")
    return buf.getvalue()


def test_health_and_seeded_puestos(tmp_path: Path) -> None:
    app = create_app(settings=_make_settings(tmp_path))
    with TestClient(app) as client:
        r_health = client.get("/health")
        assert r_health.status_code == 200
        h = r_health.json()
        assert h["status"] == "ok"
        assert h["sqlite"]["journal_mode"] == "wal"
        assert h["cv"]["mode"] == "stub"
        assert h["demo_mode"] is True

        r_list = client.get("/api/puestos")
        assert r_list.status_code == 200
        puestos = r_list.json()["puestos"]
        ids = {p["id"] for p in puestos}
        assert ids == {"taller-ceramica", "vivero-suculentas", "barra-mezcal"}

        details_by_id: dict[str, dict] = {}
        for p in puestos:
            assert "edit_token" not in p
            r_img = client.get(p["imagen_url"])
            assert r_img.status_code == 200
            assert r_img.headers["content-type"].startswith("image/jpeg")

            r_detail = client.get(f"/api/puestos/{p['id']}")
            assert r_detail.status_code == 200
            detail = r_detail.json()
            assert "edit_token" not in detail
            for it in detail["items"]:
                assert len(it["polygon"]) >= 3
            details_by_id[p["id"]] = detail

        ceramica_items = details_by_id["taller-ceramica"]["items"]
        assert len(ceramica_items) == 6
        assert all(len(it["polygon"]) >= 8 for it in ceramica_items)

        suculentas_items = details_by_id["vivero-suculentas"]["items"]
        assert len(suculentas_items) == 4
        assert all(len(it["polygon"]) >= 8 for it in suculentas_items)

        mezcal_items = details_by_id["barra-mezcal"]["items"]
        assert len(mezcal_items) == 6
        assert all(len(it["polygon"]) >= 8 for it in mezcal_items)

        assert client.get("/").status_code == 200
        assert client.get("/p/taller-ceramica").status_code == 200
        assert client.get("/v/taller-ceramica").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/static/styles.css").status_code == 200


def test_upload_exif_resize_limit_and_manual_4vertex_items(tmp_path: Path) -> None:
    app = create_app(settings=_make_settings(tmp_path))
    with TestClient(app) as client:
        # Reject > 10 MB upload
        oversized = b"x" * (10 * 1024 * 1024 + 64)
        r_big = client.post(
            "/api/puestos",
            data={"nombre": "Demasiado grande"},
            files={"imagen": ("big.jpg", oversized, "image/jpeg")},
        )
        assert r_big.status_code == 413

        # 1600x1000 with EXIF orientation 6 (rotate 270) -> 1000x1600 -> resized to 800x1280
        raw_jpg = _make_jpeg_bytes(1600, 1000, exif_orientation=6)
        r_create = client.post(
            "/api/puestos",
            data={"nombre": "Mesa Prueba EXIF"},
            files={"imagen": ("mesa.jpg", raw_jpg, "image/jpeg")},
        )
        assert r_create.status_code == 201
        created = r_create.json()
        assert created["imagen_width"] == 800
        assert created["imagen_height"] == 1280
        assert created["cv_mode"] == "stub"
        assert created["items"] == []
        puesto_id = created["id"]
        token = created["edit_token"]

        # Auth required for adding/editing items
        r_unauth = client.post(
            f"/api/puestos/{puesto_id}/items",
            json={"nombre": "Sin token", "precio_centavos": 5000, "box": [0.1, 0.1, 0.4, 0.4]},
        )
        assert r_unauth.status_code == 403

        # Manual 4-vertex box
        r_item = client.post(
            f"/api/puestos/{puesto_id}/items",
            headers={"X-Edit-Token": token},
            json={"nombre": "Taza Roja", "precio_centavos": 15000, "box": [0.4, 0.5, 0.1, 0.2]},
        )
        assert r_item.status_code == 201
        item = r_item.json()
        assert item["stock"] == 1
        assert item["polygon"] == [
            [0.1, 0.2],
            [0.4, 0.2],
            [0.4, 0.5],
            [0.1, 0.5],
        ]

        # Update item + publish puesto
        r_upd = client.put(
            f"/api/items/{item['id']}",
            headers={"X-Edit-Token": token},
            json={"nombre": "Taza Roja Grande", "precio_centavos": 17500},
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["nombre"] == "Taza Roja Grande"
        assert r_upd.json()["precio_centavos"] == 17500

        r_pub = client.put(
            f"/api/puestos/{puesto_id}",
            headers={"X-Edit-Token": token},
            json={"publicado": True},
        )
        assert r_pub.status_code == 200
        assert r_pub.json()["publicado"] is True


def test_cobro_qr_flow_concurrency_and_webhooks(tmp_path: Path) -> None:
    captured_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        captured_requests.append({"method": request.method, "path": request.url.path, "json": body})
        if request.method == "POST" and request.url.path == "/codi/qr":
            return httpx.Response(
                201,
                json={"id": "356b24cc58", "qrString": "CODI_QR_PAYLOAD_DEMO_001"},
            )
        raise AssertionError(f"Unexpected request: {request.method} {request.url.path}")

    settings = _make_settings(tmp_path, demo_mode=True)
    pey = PeyClient(
        api_key="pey_test_dummy",
        base_url="https://api.pey.mx",
        transport=httpx.MockTransport(handler),
    )
    app = create_app(settings=settings, pey_client=pey)

    with TestClient(app) as client:
        puesto = client.get("/api/puestos/taller-ceramica").json()
        item1, item2 = puesto["items"][0], puesto["items"][1]

        r_cobro = client.post(
            "/api/cobros",
            json={"puesto_id": "taller-ceramica", "item_ids": [item1["id"], item2["id"]], "metodo": "qr"},
        )
        assert r_cobro.status_code == 201
        cobro = r_cobro.json()
        assert cobro["estado"] == "pendiente"
        assert cobro["pey_id"] == "356b24cc58"
        assert cobro["qr_string"] == "CODI_QR_PAYLOAD_DEMO_001"
        assert cobro["monto_visual_centavos"] == item1["precio_centavos"] + item2["precio_centavos"]
        assert cobro["monto_cobrado_centavos"] == 1

        # Verify exact Pey /codi/qr contract
        assert len(captured_requests) == 1
        req_json = captured_requests[0]["json"]
        assert req_json["amount"] == 0.01
        assert req_json["expiration"] >= 360
        assert isinstance(req_json["numRef"], str) and re.fullmatch(r"^[0-9]{1,7}$", req_json["numRef"])
        assert len(req_json["concept"]) <= 40
        assert req_json["concept"].isascii()
        assert req_json["metadata"] == {"cobro_id": str(cobro["id"])}
        assert "generateImage" not in req_json

        # Concurrent second buyer must get HTTP 409
        r_conflict = client.post(
            "/api/cobros",
            json={"puesto_id": "taller-ceramica", "item_ids": [item1["id"]], "metodo": "qr"},
        )
        assert r_conflict.status_code == 409

        # Invalid webhook signature -> HTTP 400
        bad_raw = json.dumps({"type": "codi.qr.payment_received"}).encode("utf-8")
        r_bad_sig = client.post(
            "/webhooks/pey",
            content=bad_raw,
            headers={
                "webhook-id": "wh_bad",
                "webhook-timestamp": str(int(time.time())),
                "webhook-signature": "v1,invalidsig",
            },
        )
        assert r_bad_sig.status_code == 400

        # Webhook with invalid amount (0.02 != 0.01) -> monto_invalido, items stay apartado
        bad_amt_payload = {
            "type": "codi.qr.payment_received",
            "transactionId": "TX_BAD_AMT",
            "codiQrId": "356b24cc58",
            "amount": 0.02,
            "numRef": cobro["num_ref"],
            "datePaid": int(time.time()),
            "metadata": {"externalMetadata": {"cobro_id": str(cobro["id"])}},
        }
        raw_ba, hdr_ba = _sign_webhook(bad_amt_payload, msg_id="msg_bad_amt")
        r_ba = client.post("/webhooks/pey", content=raw_ba, headers=hdr_ba)
        assert r_ba.status_code == 200
        assert r_ba.json()["resultado"] == "monto_invalido"
        assert client.get(f"/api/cobros/{cobro['id']}").json()["estado"] == "pendiente"

        # Valid signed webhook -> marks cobro pagado & items vendido
        ok_payload = {
            "type": "codi.qr.payment_received",
            "transactionId": "TX_VALID_001",
            "codiQrId": "356b24cc58",
            "amount": 0.01,
            "numRef": cobro["num_ref"],
            "datePaid": int(time.time()),
            "metadata": {
                "externalMetadata": {"cobro_id": str(cobro["id"])},
                "clabe": "012180001234567890",
            },
        }
        raw_ok, hdr_ok = _sign_webhook(ok_payload, msg_id="msg_ok_001")
        r_ok = client.post("/webhooks/pey", content=raw_ok, headers=hdr_ok)
        assert r_ok.status_code == 200
        assert r_ok.json()["resultado"] == "aplicado"

        cobro_after = client.get(f"/api/cobros/{cobro['id']}").json()
        assert cobro_after["estado"] == "pagado"
        assert all(i["estado"] == "vendido" for i in cobro_after["items"])

        # Idempotent replay of exact same webhook
        r_replay = client.post("/webhooks/pey", content=raw_ok, headers=hdr_ok)
        assert r_replay.status_code == 200
        assert r_replay.json()["idempotent"] is True

        # Second payment on same QR (different transactionId) -> duplicado_qr
        dup_payload = {
            "type": "codi.qr.payment_received",
            "transactionId": "TX_SECOND_QR_002",
            "codiQrId": "356b24cc58",
            "amount": 0.01,
            "numRef": cobro["num_ref"],
            "datePaid": int(time.time()),
            "metadata": {"externalMetadata": {"cobro_id": str(cobro["id"])}},
        }
        raw_dup, hdr_dup = _sign_webhook(dup_payload, msg_id="msg_dup_002")
        r_dup = client.post("/webhooks/pey", content=raw_dup, headers=hdr_dup)
        assert r_dup.status_code == 200
        assert r_dup.json()["resultado"] == "duplicado_qr"

        # Verify alerts in seller dashboard using edit_token directly from DB
        with open_db(settings.db_path) as conn:
            token = conn.execute("SELECT edit_token FROM puestos WHERE id='taller-ceramica';").fetchone()[0]
        ventas_resp = client.get("/api/puestos/taller-ceramica/ventas", headers={"X-Edit-Token": token})
        assert ventas_resp.status_code == 200
        ventas_data = ventas_resp.json()
        assert ventas_data["resumen"]["ventas_confirmadas"] == 1
        assert ventas_data["resumen"]["alertas_count"] == 2
        alert_results = {a["resultado"] for a in ventas_data["alertas"]}
        assert alert_results == {"duplicado_qr", "monto_invalido"}


def test_tx2_rollback_on_pey_failure(tmp_path: Path) -> None:
    def failing_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "upstream error"})

    settings = _make_settings(tmp_path)
    pey = PeyClient(
        api_key="pey_test_dummy",
        base_url="https://api.pey.mx",
        transport=httpx.MockTransport(failing_handler),
    )
    app = create_app(settings=settings, pey_client=pey)

    with TestClient(app) as client:
        puesto = client.get("/api/puestos/vivero-suculentas").json()
        item = puesto["items"][0]

        r_fail = client.post(
            "/api/cobros",
            json={"puesto_id": "vivero-suculentas", "item_ids": [item["id"]], "metodo": "qr"},
        )
        assert r_fail.status_code == 502

        # Item must be released back to disponible
        puesto_after = client.get("/api/puestos/vivero-suculentas").json()
        item_after = next(i for i in puesto_after["items"] if i["id"] == item["id"])
        assert item_after["estado"] == "disponible"

        with open_db(settings.db_path) as conn:
            cobro_row = conn.execute("SELECT estado FROM cobros ORDER BY id DESC LIMIT 1;").fetchone()
            assert cobro_row["estado"] == "fallido"


def test_push_privacy_no_phone_or_clabe_in_sqlite_or_logs(tmp_path: Path, caplog) -> None:
    secret_phone = "5512345678"
    secret_clabe = "012180001234567890"
    seen_phone: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert request.url.path == "/codi/pn"
        seen_phone.append(body["phoneNumber"])
        return httpx.Response(200, json={"transactionId": "01M9PUSH", "codiId": "codi_pn_999"})

    settings = _make_settings(tmp_path)
    pey = PeyClient(
        api_key="pey_test_dummy",
        base_url="https://api.pey.mx",
        transport=httpx.MockTransport(handler),
    )
    app = create_app(settings=settings, pey_client=pey)

    with caplog.at_level(logging.DEBUG):
        with TestClient(app) as client:
            puesto = client.get("/api/puestos/vivero-suculentas").json()
            item = puesto["items"][0]

            r_push = client.post(
                "/api/cobros",
                json={
                    "puesto_id": "vivero-suculentas",
                    "item_ids": [item["id"]],
                    "metodo": "pn",
                    "telefono": secret_phone,
                },
            )
            assert r_push.status_code == 201
            cobro = r_push.json()
            assert seen_phone == [secret_phone]
            assert cobro["metodo"] == "pn"
            assert cobro["pey_id"] == "codi_pn_999"

            pn_webhook = {
                "type": "codi.pn.payment_received",
                "transactionId": "TX_PN_001",
                "codiId": "codi_pn_999",
                "amount": 0.01,
                "numRef": cobro["num_ref"],
                "datePaid": int(time.time()),
                "metadata": {
                    "externalMetadata": {"cobro_id": str(cobro["id"])},
                    "clabe": secret_clabe,
                },
            }
            raw_pn, hdr_pn = _sign_webhook(pn_webhook, msg_id="msg_pn_001")
            r_wh = client.post("/webhooks/pey", content=raw_pn, headers=hdr_pn)
            assert r_wh.status_code == 200
            assert r_wh.json()["resultado"] == "aplicado"

    # Strict privacy check across SQLite file bytes and all captured log records
    db_bytes = settings.db_path.read_bytes()
    wal_path = Path(str(settings.db_path) + "-wal")
    wal_bytes = wal_path.read_bytes() if wal_path.is_file() else b""
    all_bytes = db_bytes + wal_bytes
    assert secret_phone.encode("utf-8") not in all_bytes
    assert secret_clabe.encode("utf-8") not in all_bytes

    log_blob = "\n".join(rec.getMessage() for rec in caplog.records)
    assert secret_phone not in log_blob
    assert secret_clabe not in log_blob


def test_active_qr_reconciliation_and_late_conflict(tmp_path: Path) -> None:
    qr_counter = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/codi/qr":
            qr_counter["n"] += 1
            return httpx.Response(201, json={"id": f"qr_reconcile_{qr_counter['n']}", "qrString": "QR_REC_1"})
        if request.method == "GET" and request.url.path == "/transaction/codi/qr/qr_reconcile_1":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "TX_RECONCILED_1",
                            "status": "PAID",
                            "amount": 0.01,
                            "datePaid": int(time.time()),
                            "metadata": {
                                "externalMetadata": {"cobro_id": "1"},
                                "trackingKey": "TRACK123",
                            },
                        }
                    ],
                    "nextToken": None,
                },
            )
        if request.method == "GET" and request.url.path == "/transaction/codi/qr/qr_reconcile_2":
            return httpx.Response(200, json={"items": [], "nextToken": None})
        raise AssertionError(f"Unexpected request: {request.method} {request.url.path}")

    settings = _make_settings(tmp_path)
    pey = PeyClient(
        api_key="pey_test_dummy",
        base_url="https://api.pey.mx",
        transport=httpx.MockTransport(handler),
    )
    app = create_app(settings=settings, pey_client=pey)

    with TestClient(app) as client:
        puesto = client.get("/api/puestos/taller-ceramica").json()
        item1, item2 = puesto["items"][0], puesto["items"][1]

        r_cobro = client.post(
            "/api/cobros",
            json={"puesto_id": "taller-ceramica", "item_ids": [item1["id"]], "metodo": "qr"},
        )
        assert r_cobro.status_code == 201
        cobro_id = r_cobro.json()["id"]

        # Backdate created_at by 10s so GET /api/cobros/{id} triggers active reconciliation
        with open_db(settings.db_path) as conn:
            with immediate_tx(conn):
                conn.execute("UPDATE cobros SET created_at = created_at - 10 WHERE id = ?;", (cobro_id,))

        r_poll = client.get(f"/api/cobros/{cobro_id}")
        assert r_poll.status_code == 200
        polled = r_poll.json()
        assert polled["estado"] == "pagado"
        assert polled["items"][0]["estado"] == "vendido"

        # Now test late conflict on an expired cobro
        r_cobro2 = client.post(
            "/api/cobros",
            json={"puesto_id": "taller-ceramica", "item_ids": [item2["id"]], "metodo": "qr"},
        )
        assert r_cobro2.status_code == 201
        cobro2 = r_cobro2.json()

        with open_db(settings.db_path) as conn:
            with immediate_tx(conn):
                past = int(time.time()) - 5
                conn.execute("UPDATE cobros SET expira_en = ? WHERE id = ?;", (past, cobro2["id"]))
                conn.execute("UPDATE items SET apartado_hasta = ? WHERE id = ?;", (past, item2["id"]))

        late_wh = {
            "type": "codi.qr.payment_received",
            "transactionId": "TX_LATE_001",
            "codiQrId": cobro2["pey_id"],
            "amount": 0.01,
            "numRef": cobro2["num_ref"],
            "datePaid": int(time.time()),
            "metadata": {"externalMetadata": {"cobro_id": str(cobro2["id"])}},
        }
        raw_late, hdr_late = _sign_webhook(late_wh, msg_id="msg_late_001")
        # Release expired hold first via GET puesto, then late webhook arrives
        assert client.get("/api/puestos/taller-ceramica").status_code == 200
        r_late = client.post("/webhooks/pey", content=raw_late, headers=hdr_late)
        assert r_late.status_code == 200
        assert r_late.json()["resultado"] == "tardio_conflicto"


def test_placeholder_credentials_detected_and_concept_sanitized(tmp_path: Path) -> None:
    assert sanitize_concept("Zine Risografia #04") == "Zine Risografia 04"

    placeholder_settings = Settings(
        pey_api_key="pey_test_" + ("x" * 25),
        pey_webhook_secret="REEMPLAZA_CON_TU_WEBHOOK_SECRET",
        pey_base_url="https://api.pey.mx",
        demo_mode=True,
        cobro_expiration_seconds=600,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "fiao.db",
        uploads_dir=tmp_path / "data" / "uploads",
        cv_model_path=tmp_path / "models" / "missing.onnx",
    )
    app = create_app(settings=placeholder_settings)
    with TestClient(app) as client:
        h = client.get("/health").json()
        assert h["pey_configured"] is False
        assert h["webhook_configured"] is False

        puesto = client.get("/api/puestos/taller-ceramica").json()
        item = puesto["items"][0]
        r_cobro = client.post(
            "/api/cobros",
            json={"puesto_id": "taller-ceramica", "item_ids": [item["id"]], "metodo": "qr"},
        )
        assert r_cobro.status_code == 503
        assert "PEY_API_KEY real" in r_cobro.json()["detail"]

    whsec_placeholder = Settings(
        pey_api_key="REEMPLAZA_CON_TU_API_KEY",
        pey_webhook_secret="whsec_" + ("x" * 25),
        pey_base_url="https://api.pey.mx",
        demo_mode=True,
        cobro_expiration_seconds=600,
        data_dir=tmp_path / "data2",
        db_path=tmp_path / "data2" / "fiao.db",
        uploads_dir=tmp_path / "data2" / "uploads",
        cv_model_path=tmp_path / "models" / "missing.onnx",
    )
    assert whsec_placeholder.has_valid_pey_key is False
    assert whsec_placeholder.has_valid_webhook_secret is False


def test_puesto_poll_reconciles_qr_when_modal_closed(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/codi/qr":
            return httpx.Response(201, json={"id": "qr_closed_modal", "qrString": "QR_CLOSED_1"})
        if request.method == "GET" and request.url.path == "/transaction/codi/qr/qr_closed_modal":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "transactionId": "TX_CLOSED_MODAL_1",
                            "status": "PAID",
                            "amount": 0.01,
                            "datePaid": int(time.time()),
                            "metadata": {"externalMetadata": {"cobro_id": "1"}},
                        }
                    ],
                    "nextToken": None,
                },
            )
        raise AssertionError(f"Unexpected request: {request.method} {request.url.path}")

    settings = _make_settings(tmp_path)
    pey = PeyClient(
        api_key="pey_test_dummy",
        base_url="https://api.pey.mx",
        transport=httpx.MockTransport(handler),
    )
    app = create_app(settings=settings, pey_client=pey)

    with TestClient(app) as client:
        puesto = client.get("/api/puestos/taller-ceramica").json()
        item1, item2 = puesto["items"][0], puesto["items"][1]

        r_cobro = client.post(
            "/api/cobros",
            json={"puesto_id": "taller-ceramica", "item_ids": [item1["id"], item2["id"]], "metodo": "qr"},
        )
        assert r_cobro.status_code == 201
        cobro_id = r_cobro.json()["id"]

        # Simulate elapsed time past expiration before GET /api/puestos/{id}
        with open_db(settings.db_path) as conn:
            with immediate_tx(conn):
                past = int(time.time()) - 10
                conn.execute(
                    "UPDATE cobros SET created_at = ?, expira_en = ? WHERE id = ?;",
                    (past - 600, past, cobro_id),
                )
                conn.execute("UPDATE items SET apartado_hasta = ? WHERE apartado_cobro_id = ?;", (past, cobro_id))

        puesto_after = client.get("/api/puestos/taller-ceramica").json()
        states = {i["id"]: i["estado"] for i in puesto_after["items"]}
        assert states[item1["id"]] == "vendido"
        assert states[item2["id"]] == "vendido"

        cobro_after = client.get(f"/api/cobros/{cobro_id}").json()
        assert cobro_after["estado"] == "pagado"


def _make_clock_table_jpeg(width: int, height: int) -> bytes:
    """Create a deterministic non-square tabletop image with an analog clock in [0.58..0.86, 0.16..0.64]."""
    img = Image.new("RGB", (width, height), (218, 198, 174))
    draw = ImageDraw.Draw(img)
    for y in range(0, height, 40):
        draw.line([(0, y), (width, y)], fill=(208, 188, 162), width=2)

    cx = int(round(0.72 * width))
    cy = int(round(0.40 * height))
    r = int(round(0.24 * min(width, height)))

    draw.ellipse([cx - r + 10, cy - r + 14, cx + r + 10, cy + r + 14], fill=(150, 134, 114))
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(32, 36, 44), outline=(15, 18, 24), width=6)
    inner_r = int(r * 0.86)
    draw.ellipse(
        [cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r],
        fill=(248, 248, 244),
        outline=(190, 190, 185),
        width=3,
    )
    for h in range(12):
        ang = math.radians(h * 30.0 - 90.0)
        r1 = inner_r * (0.76 if h % 3 == 0 else 0.83)
        r2 = inner_r * 0.93
        w = 6 if h % 3 == 0 else 3
        draw.line(
            [(cx + r1 * math.cos(ang), cy + r1 * math.sin(ang)), (cx + r2 * math.cos(ang), cy + r2 * math.sin(ang))],
            fill=(24, 24, 28),
            width=w,
        )
    draw.line([(cx, cy), (cx - inner_r * 0.45, cy - inner_r * 0.28)], fill=(20, 20, 24), width=9)
    draw.line([(cx, cy), (cx + inner_r * 0.62, cy - inner_r * 0.36)], fill=(20, 20, 24), width=6)
    draw.line([(cx, cy), (cx + inner_r * 0.15, cy + inner_r * 0.72)], fill=(195, 36, 36), width=3)
    draw.ellipse([cx - 8, cy - 8, cx + 8, cy + 8], fill=(20, 20, 24))

    buf = BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def test_real_onnx_inference_and_manual_4vertex_combo(tmp_path: Path) -> None:
    model_path = BASE_DIR / "models" / "yolo-seg.onnx"
    assert model_path.is_file(), f"Missing ONNX model at {model_path}"

    data_dir = tmp_path / "data"
    settings = Settings(
        pey_api_key="pey_test_dummy_key",
        pey_webhook_secret=TEST_WEBHOOK_SECRET,
        pey_base_url="https://api.pey.mx",
        demo_mode=True,
        cobro_expiration_seconds=600,
        data_dir=data_dir,
        db_path=data_dir / "fiao.db",
        uploads_dir=data_dir / "uploads",
        cv_model_path=model_path,
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        r_health = client.get("/health")
        assert r_health.status_code == 200
        cv_info = r_health.json()["cv"]
        assert cv_info["mode"] == "onnx"
        assert cv_info["onnx_loaded"] is True

        raw_jpg = _make_clock_table_jpeg(1280, 720)
        r_create = client.post(
            "/api/puestos",
            data={"nombre": "Mesa ONNX Real"},
            files={"imagen": ("mesa_clock.jpg", raw_jpg, "image/jpeg")},
        )
        assert r_create.status_code == 201
        created = r_create.json()
        assert created["cv_mode"] == "onnx"
        assert created["imagen_width"] == 1280
        assert created["imagen_height"] == 720
        assert len(created["items"]) >= 1

        matched_clock = False
        for it in created["items"]:
            poly = it["polygon"]
            assert 3 <= len(poly) <= 64
            xs = [pt[0] for pt in poly]
            ys = [pt[1] for pt in poly]
            assert all(0.0 <= x <= 1.0 for x in xs)
            assert all(0.0 <= y <= 1.0 for y in ys)
            assert (max(xs) - min(xs)) >= 0.015
            assert (max(ys) - min(ys)) >= 0.015
            cx = (min(xs) + max(xs)) / 2.0
            cy = (min(ys) + max(ys)) / 2.0
            if 0.55 <= cx <= 0.90 and 0.12 <= cy <= 0.68:
                matched_clock = True
        assert matched_clock, f"Expected ONNX polygon center near (0.72, 0.40), got {created['items']}"

        puesto_id = created["id"]
        token = created["edit_token"]
        auto_item_id = created["items"][0]["id"]

        # Rename & price auto-detected polygon
        r_upd = client.put(
            f"/api/items/{auto_item_id}",
            headers={"X-Edit-Token": token},
            json={"nombre": "Reloj Vintage", "precio_centavos": 35000},
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["nombre"] == "Reloj Vintage"

        # Add manual 4-vertex box on the left side
        r_manual = client.post(
            f"/api/puestos/{puesto_id}/items",
            headers={"X-Edit-Token": token},
            json={"nombre": "Cartera Manual", "precio_centavos": 18000, "box": [0.08, 0.30, 0.30, 0.70]},
        )
        assert r_manual.status_code == 201
        manual_item = r_manual.json()
        assert len(manual_item["polygon"]) == 4

        # Add & 1-tap discard a temporary box
        r_tmp = client.post(
            f"/api/puestos/{puesto_id}/items",
            headers={"X-Edit-Token": token},
            json={"nombre": "Descartable", "precio_centavos": 5000, "box": [0.35, 0.70, 0.48, 0.88]},
        )
        assert r_tmp.status_code == 201
        tmp_id = r_tmp.json()["id"]
        r_del = client.delete(f"/api/items/{tmp_id}", headers={"X-Edit-Token": token})
        assert r_del.status_code == 200
        assert r_del.json()["deleted"] is True

        # Publish and verify public buyer endpoint has both auto polygon and 4-vertex manual box
        r_pub = client.put(
            f"/api/puestos/{puesto_id}",
            headers={"X-Edit-Token": token},
            json={"publicado": True},
        )
        assert r_pub.status_code == 200
        public = client.get(f"/api/puestos/{puesto_id}").json()
        assert public["publicado"] is True
        names = {it["nombre"]: it for it in public["items"]}
        assert "Reloj Vintage" in names
        assert "Cartera Manual" in names
        assert "Descartable" not in names
        assert len(names["Cartera Manual"]["polygon"]) == 4


def test_frontend_dom_ids_and_xss_invariants() -> None:
    html_text = (BASE_DIR / "static" / "index.html").read_text(encoding="utf-8")
    js_text = (BASE_DIR / "static" / "app.js").read_text(encoding="utf-8")

    html_ids = set(re.findall(r'id="([^"]+)"', html_text))
    referenced_ids = set(re.findall(r'\bel\("([^"]+)"\)', js_text))
    missing_ids = referenced_ids - html_ids
    assert not missing_ids, f"JS references missing DOM IDs: {missing_ids}"
    assert "innerHTML" not in js_text


def test_example_puestos_manual_and_soldout_auto_reset(tmp_path: Path) -> None:
    qr_seq = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/codi/qr":
            qr_seq["n"] += 1
            return httpx.Response(201, json={"id": f"qr_ex_{qr_seq['n']}", "qrString": f"QR_EX_{qr_seq['n']}"})
        if request.method == "GET" and request.url.path.startswith("/transaction/codi/qr/"):
            return httpx.Response(200, json={"items": [], "nextToken": None})
        raise AssertionError(f"Unexpected request: {request.method} {request.url.path}")

    settings = _make_settings(tmp_path, demo_mode=True)
    pey = PeyClient(
        api_key="pey_test_dummy",
        base_url="https://api.pey.mx",
        transport=httpx.MockTransport(handler),
    )
    app = create_app(settings=settings, pey_client=pey)

    with TestClient(app) as client:
        # 1. Buy all items of vivero-suculentas so every item becomes vendido
        mesa = client.get("/api/puestos/vivero-suculentas").json()
        all_ids = [it["id"] for it in mesa["items"]]
        r_cobro = client.post(
            "/api/cobros",
            json={"puesto_id": "vivero-suculentas", "item_ids": all_ids, "metodo": "qr"},
        )
        assert r_cobro.status_code == 201
        cobro1 = r_cobro.json()

        wh1 = {
            "type": "codi.qr.payment_received",
            "transactionId": "TX_RESET_ALL_1",
            "codiQrId": cobro1["pey_id"],
            "amount": 0.01,
            "numRef": cobro1["num_ref"],
            "datePaid": int(time.time()),
            "metadata": {"externalMetadata": {"cobro_id": str(cobro1["id"])}},
        }
        raw1, hdr1 = _sign_webhook(wh1, msg_id="msg_reset_all_1")
        assert client.post("/webhooks/pey", content=raw1, headers=hdr1).status_code == 200

        # Within 30s grace window, items stay vendido so the buyer sees VENDIDO
        mesa_after = client.get("/api/puestos/vivero-suculentas").json()
        assert all(it["estado"] == "vendido" for it in mesa_after["items"])
        list_now = client.get("/api/puestos").json()["puestos"]
        mesa_summary_now = next(p for p in list_now if p["id"] == "vivero-suculentas")
        assert mesa_summary_now["vendidos"] == len(all_ids)

        # Backdate pagos_webhook.created_at by 35s -> auto-resets to disponible on next query
        with open_db(settings.db_path) as conn:
            with immediate_tx(conn):
                conn.execute(
                    "UPDATE pagos_webhook SET created_at = created_at - 35 WHERE transaction_id = ?;",
                    ("TX_RESET_ALL_1",),
                )

        list_after_grace = client.get("/api/puestos").json()["puestos"]
        mesa_summary_restored = next(p for p in list_after_grace if p["id"] == "vivero-suculentas")
        assert mesa_summary_restored["disponibles"] == len(all_ids)
        assert mesa_summary_restored["vendidos"] == 0

        # Audit/idempotency row in pagos_webhook must still be preserved
        with open_db(settings.db_path) as conn:
            row = conn.execute(
                "SELECT resultado FROM pagos_webhook WHERE transaction_id = ?;",
                ("TX_RESET_ALL_1",),
            ).fetchone()
            assert row is not None and row["resultado"] == "aplicado"

        # 2. Partial sale on taller-ceramica + manual discreet reset button
        bazar = client.get("/api/puestos/taller-ceramica").json()
        first_id = bazar["items"][0]["id"]
        r_cobro2 = client.post(
            "/api/cobros",
            json={"puesto_id": "taller-ceramica", "item_ids": [first_id], "metodo": "qr"},
        )
        assert r_cobro2.status_code == 201
        cobro2 = r_cobro2.json()

        wh2 = {
            "type": "codi.qr.payment_received",
            "transactionId": "TX_RESET_PARTIAL_2",
            "codiQrId": cobro2["pey_id"],
            "amount": 0.01,
            "numRef": cobro2["num_ref"],
            "datePaid": int(time.time()),
            "metadata": {"externalMetadata": {"cobro_id": str(cobro2["id"])}},
        }
        raw2, hdr2 = _sign_webhook(wh2, msg_id="msg_reset_partial_2")
        assert client.post("/webhooks/pey", content=raw2, headers=hdr2).status_code == 200

        r_reset = client.post("/api/puestos/ejemplos/reset", json={"puesto_id": "taller-ceramica"})
        assert r_reset.status_code == 200
        assert r_reset.json()["restored_items"] == 1
        bazar_restored = client.get("/api/puestos/taller-ceramica").json()
        assert all(it["estado"] == "disponible" for it in bazar_restored["items"])

        # Non-example puesto cannot be reset via /api/puestos/ejemplos/reset -> 404
        raw_jpg = _make_jpeg_bytes(400, 300)
        custom = client.post(
            "/api/puestos",
            data={"nombre": "Puesto Propio"},
            files={"imagen": ("propio.jpg", raw_jpg, "image/jpeg")},
        ).json()
        r_404 = client.post("/api/puestos/ejemplos/reset", json={"puesto_id": custom["id"]})
        assert r_404.status_code == 404


def test_legacy_example_puestos_retired_without_fk_violation(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    init_db(settings.db_path)

    now = int(time.time())
    with open_db(settings.db_path) as conn:
        with immediate_tx(conn):
            conn.execute(
                """
                INSERT INTO puestos (
                    id, nombre, imagen_path, imagen_width, imagen_height,
                    edit_token, publicado, es_ejemplo, created_at
                ) VALUES ('bazar-diseno', 'Legacy Bazar', 'bazar-diseno.jpg', 1200, 900, 'tok', 1, 1, ?);
                """,
                (now,),
            )
            cur_item = conn.execute(
                """
                INSERT INTO items (puesto_id, nombre, precio_centavos, stock, polygon_json, estado)
                VALUES ('bazar-diseno', 'Taza Legacy', 18000, 1, '[[0.1,0.1],[0.3,0.1],[0.3,0.3],[0.1,0.3]]', 'vendido');
                """
            )
            item_id = int(cur_item.lastrowid)
            cur_cobro = conn.execute(
                """
                INSERT INTO cobros (
                    puesto_id, num_ref, pey_id, qr_string, monto_visual_centavos, monto_cobrado_centavos,
                    metodo, estado, expira_en, created_at
                ) VALUES ('bazar-diseno', '1', 'qr_legacy', 'QR', 18000, 1, 'qr', 'pagado', ?, ?);
                """,
                (now + 600, now),
            )
            cobro_id = int(cur_cobro.lastrowid)
            conn.execute(
                "INSERT INTO cobro_items (cobro_id, item_id, precio_centavos) VALUES (?, ?, 18000);",
                (cobro_id, item_id),
            )
            conn.execute(
                """
                INSERT INTO pagos_webhook (
                    transaction_id, webhook_id, cobro_id, amount_centavos, date_paid, resultado, created_at
                ) VALUES ('TX_LEGACY_1', 'wh_legacy_1', ?, 1, ?, 'aplicado', ?);
                """,
                (cobro_id, now, now),
            )

    app = create_app(settings=settings)
    with TestClient(app) as client:
        puestos = client.get("/api/puestos").json()["puestos"]
        assert {p["id"] for p in puestos} == {"taller-ceramica", "vivero-suculentas", "barra-mezcal"}

    with open_db(settings.db_path) as conn:
        legacy = conn.execute(
            "SELECT es_ejemplo, publicado FROM puestos WHERE id = 'bazar-diseno';"
        ).fetchone()
        assert legacy is not None
        assert int(legacy["es_ejemplo"]) == 0
        assert int(legacy["publicado"]) == 0
        wh_row = conn.execute(
            "SELECT resultado FROM pagos_webhook WHERE transaction_id = 'TX_LEGACY_1';"
        ).fetchone()
        assert wh_row is not None and wh_row["resultado"] == "aplicado"


def test_multi_photo_puesto_cross_photo_cart_and_legacy_migration(tmp_path: Path) -> None:
    # Part A: Legacy DB without puesto_fotos table or items.foto_id migrates cleanly
    legacy_db = tmp_path / "legacy.db"
    now = int(time.time())
    conn_legacy = sqlite3.connect(str(legacy_db))
    conn_legacy.executescript(
        """
        CREATE TABLE puestos (
            id TEXT PRIMARY KEY,
            nombre TEXT NOT NULL,
            imagen_path TEXT NOT NULL,
            imagen_width INTEGER NOT NULL DEFAULT 1200,
            imagen_height INTEGER NOT NULL DEFAULT 900,
            edit_token TEXT NOT NULL,
            publicado INTEGER NOT NULL DEFAULT 0,
            es_ejemplo INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            puesto_id TEXT NOT NULL REFERENCES puestos(id) ON DELETE CASCADE,
            nombre TEXT NOT NULL,
            precio_centavos INTEGER NOT NULL,
            stock INTEGER NOT NULL DEFAULT 1,
            polygon_json TEXT NOT NULL,
            estado TEXT NOT NULL DEFAULT 'disponible',
            apartado_hasta INTEGER,
            apartado_cobro_id INTEGER
        );
        """
    )
    conn_legacy.execute(
        "INSERT INTO puestos (id, nombre, imagen_path, imagen_width, imagen_height, edit_token, publicado, es_ejemplo, created_at) VALUES ('p-old', 'Viejo', 'p-old.jpg', 800, 600, 'tok', 1, 0, ?);",
        (now,),
    )
    conn_legacy.execute(
        "INSERT INTO items (puesto_id, nombre, precio_centavos, stock, polygon_json, estado) VALUES ('p-old', 'Taza', 10000, 1, '[[0.1,0.1],[0.3,0.1],[0.3,0.3],[0.1,0.3]]', 'disponible');"
    )
    conn_legacy.commit()
    conn_legacy.close()

    init_db(legacy_db)
    with open_db(legacy_db) as conn:
        foto_row = conn.execute("SELECT * FROM puesto_fotos WHERE puesto_id = 'p-old';").fetchone()
        assert foto_row is not None
        assert foto_row["imagen_path"] == "p-old.jpg"
        item_row = conn.execute("SELECT foto_id FROM items WHERE puesto_id = 'p-old';").fetchone()
        assert item_row is not None and int(item_row["foto_id"]) == int(foto_row["id"])

    # Part B: Multi-photo seller uploads, cross-photo cart checkout, and 6-photo limit
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/codi/qr":
            return httpx.Response(201, json={"id": "qr_multifoto_1", "qrString": "QR_MULTI_1"})
        raise AssertionError(f"Unexpected request: {request.method} {request.url.path}")

    settings = _make_settings(tmp_path, demo_mode=True)
    pey = PeyClient(
        api_key="pey_test_dummy",
        base_url="https://api.pey.mx",
        transport=httpx.MockTransport(handler),
    )
    app = create_app(settings=settings, pey_client=pey)

    with TestClient(app) as client:
        raw_jpg1 = _make_jpeg_bytes(800, 600)
        created = client.post(
            "/api/puestos",
            data={"nombre": "Mesa Multi Foto"},
            files={"imagen": ("foto1.jpg", raw_jpg1, "image/jpeg")},
        ).json()
        puesto_id = created["id"]
        token = created["edit_token"]
        assert len(created["fotos"]) == 1
        foto1_id = created["fotos"][0]["id"]

        item1 = client.post(
            f"/api/puestos/{puesto_id}/items",
            headers={"X-Edit-Token": token},
            json={"nombre": "Objeto Foto 1", "precio_centavos": 12000, "box": [0.1, 0.1, 0.3, 0.3]},
        ).json()
        assert item1["foto_id"] == foto1_id

        # Unauthorized photo upload -> 403 and no extra file saved
        before_files = set(settings.uploads_dir.iterdir())
        raw_jpg2 = _make_jpeg_bytes(600, 800)
        r_unauth = client.post(
            f"/api/puestos/{puesto_id}/fotos",
            headers={"X-Edit-Token": "wrong-token"},
            files={"imagen": ("foto2.jpg", raw_jpg2, "image/jpeg")},
        )
        assert r_unauth.status_code == 403
        assert set(settings.uploads_dir.iterdir()) == before_files

        # Authorized upload of Photo 2 -> 201
        r_foto2 = client.post(
            f"/api/puestos/{puesto_id}/fotos",
            headers={"X-Edit-Token": token},
            files={"imagen": ("foto2.jpg", raw_jpg2, "image/jpeg")},
        )
        assert r_foto2.status_code == 201
        foto2 = r_foto2.json()["foto"]
        assert foto2["orden"] == 1
        assert foto2["imagen_url"] != created["fotos"][0]["imagen_url"]
        r_img2 = client.get(foto2["imagen_url"])
        assert r_img2.status_code == 200
        assert r_img2.headers["content-type"].startswith("image/jpeg")

        # Add manual 4-vertex item on Photo 2
        item2 = client.post(
            f"/api/puestos/{puesto_id}/items",
            headers={"X-Edit-Token": token},
            json={
                "nombre": "Objeto Foto 2",
                "precio_centavos": 8500,
                "box": [0.4, 0.4, 0.7, 0.7],
                "foto_id": foto2["id"],
            },
        ).json()
        assert item2["foto_id"] == foto2["id"]
        assert item1["foto_id"] != item2["foto_id"]

        public = client.get(f"/api/puestos/{puesto_id}").json()
        assert len(public["fotos"]) == 2

        # Cross-photo cart checkout in 1 CoDi QR + signed webhook
        r_cobro = client.post(
            "/api/cobros",
            json={"puesto_id": puesto_id, "item_ids": [item1["id"], item2["id"]], "metodo": "qr"},
        )
        assert r_cobro.status_code == 201
        cobro = r_cobro.json()

        wh = {
            "type": "codi.qr.payment_received",
            "transactionId": "TX_MULTI_PHOTO_1",
            "codiQrId": cobro["pey_id"],
            "amount": 0.01,
            "numRef": cobro["num_ref"],
            "datePaid": int(time.time()),
            "metadata": {"externalMetadata": {"cobro_id": str(cobro["id"])}},
        }
        raw_wh, hdr_wh = _sign_webhook(wh, msg_id="msg_multi_photo_1")
        assert client.post("/webhooks/pey", content=raw_wh, headers=hdr_wh).status_code == 200

        after = client.get(f"/api/puestos/{puesto_id}").json()
        states = {it["id"]: it["estado"] for it in after["items"]}
        assert states[item1["id"]] == "vendido"
        assert states[item2["id"]] == "vendido"

        # Upload Photos 3..6 -> 201, then Photo 7 -> 400 limit
        for n in range(3, 7):
            r_extra = client.post(
                f"/api/puestos/{puesto_id}/fotos",
                headers={"X-Edit-Token": token},
                files={"imagen": (f"foto{n}.jpg", raw_jpg1, "image/jpeg")},
            )
            assert r_extra.status_code == 201

        r_limit = client.post(
            f"/api/puestos/{puesto_id}/fotos",
            headers={"X-Edit-Token": token},
            files={"imagen": ("foto7.jpg", raw_jpg1, "image/jpeg")},
        )
        assert r_limit.status_code == 400
        assert "Máximo 6 fotos" in r_limit.json()["detail"]


def test_webhook_iso8601_and_ms_date_paid_parsing(tmp_path: Path) -> None:
    assert parse_date_paid(1797300000) == 1797300000
    assert parse_date_paid(1797300000123) == 1797300000
    assert parse_date_paid("2026-12-15T01:58:54.123Z") == int(
        datetime(2026, 12, 15, 1, 58, 54, tzinfo=timezone.utc).timestamp()
    )
    assert parse_date_paid("") is None
    assert parse_date_paid("not-a-date") is None

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/codi/qr":
            return httpx.Response(201, json={"id": "qr_iso_1", "qrString": "QR_ISO_1"})
        raise AssertionError(f"Unexpected request: {request.method} {request.url.path}")

    settings = _make_settings(tmp_path, demo_mode=True)
    pey = PeyClient(
        api_key="pey_test_dummy",
        base_url="https://api.pey.mx",
        transport=httpx.MockTransport(handler),
    )
    app = create_app(settings=settings, pey_client=pey)

    with TestClient(app) as client:
        puesto = client.get("/api/puestos/taller-ceramica").json()
        item_id = puesto["items"][0]["id"]
        cobro = client.post(
            "/api/cobros",
            json={"puesto_id": "taller-ceramica", "item_ids": [item_id], "metodo": "qr"},
        ).json()

        wh = {
            "type": "codi.qr.payment_received",
            "transactionId": "TX_ISO_DATE_1",
            "codiQrId": cobro["pey_id"],
            "amount": 0.01,
            "numRef": cobro["num_ref"],
            "datePaid": "2026-12-15T01:58:54.123Z",
            "metadata": {"externalMetadata": {"cobro_id": str(cobro["id"])}},
        }
        raw_wh, hdr_wh = _sign_webhook(wh, msg_id="msg_iso_date_1")
        r_wh = client.post("/webhooks/pey", content=raw_wh, headers=hdr_wh)
        assert r_wh.status_code == 200
        assert r_wh.json()["resultado"] == "aplicado"

        with open_db(settings.db_path) as conn:
            row = conn.execute(
                "SELECT date_paid FROM pagos_webhook WHERE transaction_id = 'TX_ISO_DATE_1';"
            ).fetchone()
            assert row is not None
            assert int(row["date_paid"]) == int(
                datetime(2026, 12, 15, 1, 58, 54, tzinfo=timezone.utc).timestamp()
            )


def test_example_reset_reconciles_qr_and_preserves_active_hold(tmp_path: Path) -> None:
    paid_state = {"paid": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/codi/qr":
            return httpx.Response(201, json={"id": "qr_reset_rec_1", "qrString": "QR_REC_RESET"})
        if request.method == "GET" and request.url.path == "/transaction/codi/qr/qr_reset_rec_1":
            if not paid_state["paid"]:
                return httpx.Response(200, json={"items": [], "nextToken": None})
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "TX_RECON_BEFORE_RESET",
                            "status": "PAID",
                            "amount": 0.01,
                            "datePaid": "2026-12-15T02:00:00Z",
                            "metadata": {"externalMetadata": {"cobro_id": "1"}},
                        }
                    ],
                    "nextToken": None,
                },
            )
        raise AssertionError(f"Unexpected request: {request.method} {request.url.path}")

    settings = _make_settings(tmp_path, demo_mode=True)
    pey = PeyClient(
        api_key="pey_test_dummy",
        base_url="https://api.pey.mx",
        transport=httpx.MockTransport(handler),
    )
    app = create_app(settings=settings, pey_client=pey)

    with TestClient(app) as client:
        puesto = client.get("/api/puestos/taller-ceramica").json()
        item_id = puesto["items"][0]["id"]
        cobro = client.post(
            "/api/cobros",
            json={"puesto_id": "taller-ceramica", "item_ids": [item_id], "metodo": "qr"},
        ).json()

        # Backdate created_at by 120s (still well inside 600s expira_en)
        with open_db(settings.db_path) as conn:
            with immediate_tx(conn):
                conn.execute(
                    "UPDATE cobros SET created_at = created_at - 120 WHERE id = ?;",
                    (cobro["id"],),
                )

        # Manual reset while cobro is still active & unpaid must NOT expire the other judge's hold
        r_reset1 = client.post("/api/puestos/ejemplos/reset", json={"puesto_id": "taller-ceramica"})
        assert r_reset1.status_code == 200
        assert r_reset1.json()["restored_items"] == 0
        assert client.get(f"/api/cobros/{cobro['id']}").json()["estado"] == "pendiente"
        item_state = next(
            it["estado"] for it in client.get("/api/puestos/taller-ceramica").json()["items"] if it["id"] == item_id
        )
        assert item_state == "apartado"

        # Now Pey reports the QR as PAID (webhook not yet received) after throttle window: reset reconciles QR FIRST, then restores item
        paid_state["paid"] = True
        with open_db(settings.db_path) as conn:
            with immediate_tx(conn):
                conn.execute("UPDATE cobros SET last_reconcile_at = 0 WHERE id = ?;", (cobro["id"],))
        r_reset2 = client.post("/api/puestos/ejemplos/reset", json={"puesto_id": "taller-ceramica"})
        assert r_reset2.status_code == 200
        assert r_reset2.json()["restored_items"] == 1

        assert client.get(f"/api/cobros/{cobro['id']}").json()["estado"] == "pagado"
        item_state_after = next(
            it["estado"] for it in client.get("/api/puestos/taller-ceramica").json()["items"] if it["id"] == item_id
        )
        assert item_state_after == "disponible"

        with open_db(settings.db_path) as conn:
            pw = conn.execute(
                "SELECT resultado FROM pagos_webhook WHERE transaction_id = 'TX_RECON_BEFORE_RESET';"
            ).fetchone()
            assert pw is not None and pw["resultado"] == "aplicado"


def test_rate_limiter_uses_rightmost_forwarded_ip() -> None:
    limiter = SlidingWindowRateLimiter(max_requests=2, window_seconds=60)

    def make_req(xff: str) -> Request:
        return Request(
            {
                "type": "http",
                "headers": [(b"x-forwarded-for", xff.encode("ascii"))],
                "client": ("100.64.0.1", 12345),
            }
        )

    limiter.check(make_req("10.0.0.1, 198.51.100.7"))
    limiter.check(make_req("10.0.0.2, 198.51.100.7"))
    try:
        limiter.check(make_req("10.0.0.3, 198.51.100.7"))
        raise AssertionError("Expected HTTPException 429 when rotating spoofed left IP")
    except HTTPException as exc:
        assert exc.status_code == 429

    # Different real rightmost IP gets its own bucket
    limiter.check(make_req("10.0.0.1, 198.51.100.8"))


def test_privacidad_static_page(tmp_path: Path) -> None:
    app = create_app(settings=_make_settings(tmp_path))
    with TestClient(app) as client:
        resp = client.get("/privacidad")
        assert resp.status_code == 200
        body = resp.text
        assert "Aviso de privacidad de Fiao" in body
        assert "Cesar Cibrian" in body
        assert "Baja California" in body
        assert "cesarcibrian.ai@gmail.com" in body
        assert 'href="/"' in body
        assert "Volver" in body
