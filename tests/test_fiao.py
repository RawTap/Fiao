"""Comprehensive integration tests for Fiao Phase 1."""

from __future__ import annotations

import base64
import json
import logging
import re
import time
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from PIL import Image
from standardwebhooks.webhooks import Webhook

from app.config import Settings
from app.db import immediate_tx, open_db
from app.main import create_app
from app.pey_client import PeyClient, sanitize_concept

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
        assert {"bazar-diseno", "mesa-geek"} <= ids

        for p in puestos:
            assert "edit_token" not in p
            r_img = client.get(p["imagen_url"])
            assert r_img.status_code == 200
            assert r_img.headers["content-type"].startswith("image/jpeg")

            r_detail = client.get(f"/api/puestos/{p['id']}")
            assert r_detail.status_code == 200
            detail = r_detail.json()
            assert "edit_token" not in detail
            assert len(detail["items"]) >= 4
            for it in detail["items"]:
                assert len(it["polygon"]) >= 3

        assert client.get("/").status_code == 200
        assert client.get("/p/bazar-diseno").status_code == 200
        assert client.get("/v/bazar-diseno").status_code == 200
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
        puesto = client.get("/api/puestos/bazar-diseno").json()
        item1, item2 = puesto["items"][0], puesto["items"][1]

        r_cobro = client.post(
            "/api/cobros",
            json={"puesto_id": "bazar-diseno", "item_ids": [item1["id"], item2["id"]], "metodo": "qr"},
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
            json={"puesto_id": "bazar-diseno", "item_ids": [item1["id"]], "metodo": "qr"},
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
            token = conn.execute("SELECT edit_token FROM puestos WHERE id='bazar-diseno';").fetchone()[0]
        ventas_resp = client.get("/api/puestos/bazar-diseno/ventas", headers={"X-Edit-Token": token})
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
        puesto = client.get("/api/puestos/mesa-geek").json()
        item = puesto["items"][0]

        r_fail = client.post(
            "/api/cobros",
            json={"puesto_id": "mesa-geek", "item_ids": [item["id"]], "metodo": "qr"},
        )
        assert r_fail.status_code == 502

        # Item must be released back to disponible
        puesto_after = client.get("/api/puestos/mesa-geek").json()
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
            puesto = client.get("/api/puestos/mesa-geek").json()
            item = puesto["items"][0]

            r_push = client.post(
                "/api/cobros",
                json={
                    "puesto_id": "mesa-geek",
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
        puesto = client.get("/api/puestos/bazar-diseno").json()
        item1, item2 = puesto["items"][0], puesto["items"][1]

        r_cobro = client.post(
            "/api/cobros",
            json={"puesto_id": "bazar-diseno", "item_ids": [item1["id"]], "metodo": "qr"},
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
            json={"puesto_id": "bazar-diseno", "item_ids": [item2["id"]], "metodo": "qr"},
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
        assert client.get("/api/puestos/bazar-diseno").status_code == 200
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

        puesto = client.get("/api/puestos/bazar-diseno").json()
        item = puesto["items"][0]
        r_cobro = client.post(
            "/api/cobros",
            json={"puesto_id": "bazar-diseno", "item_ids": [item["id"]], "metodo": "qr"},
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
        puesto = client.get("/api/puestos/bazar-diseno").json()
        item1, item2 = puesto["items"][0], puesto["items"][1]

        r_cobro = client.post(
            "/api/cobros",
            json={"puesto_id": "bazar-diseno", "item_ids": [item1["id"], item2["id"]], "metodo": "qr"},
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

        puesto_after = client.get("/api/puestos/bazar-diseno").json()
        states = {i["id"]: i["estado"] for i in puesto_after["items"]}
        assert states[item1["id"]] == "vendido"
        assert states[item2["id"]] == "vendido"

        cobro_after = client.get(f"/api/cobros/{cobro_id}").json()
        assert cobro_after["estado"] == "pagado"
