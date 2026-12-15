"""FastAPI application for Fiao (single-service monolith for Railway Hobby)."""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import BASE_DIR, Settings, is_placeholder_secret, load_settings, read_dotenv_values
from app.cv_engine import CVEngine, InvalidBoxError, box_to_4vertex_polygon, validate_polygon
from app.db import (
    ForbiddenEditError,
    InvalidAmountError,
    ItemNotFoundError,
    ItemUnavailableError,
    PhotoLimitError,
    PuestoNotFoundError,
    add_foto_to_puesto,
    add_item_to_puesto,
    apply_verified_payment,
    check_db_health,
    create_puesto,
    get_cobro_status,
    get_cobros_pending_qr_reconcile,
    get_puesto_public,
    get_puesto_ventas,
    init_db,
    list_example_puestos,
    mark_reconcile_attempt,
    release_expired_if_needed,
    reset_example_puestos,
    tx1_reserve_and_create_cobro,
    tx2_confirm_cobro,
    tx2_fail_and_release_cobro,
    update_or_delete_item,
    update_puesto,
    verify_puesto_edit_access,
)
from app.image_utils import ImageTooLargeError, InvalidImageError, process_and_save_image, read_upload_limited
from app.pey_client import PHONE_RE, PeyClient, PeyError
from app.rate_limit import SlidingWindowRateLimiter
from app.seed import seed_example_puestos
from app.webhooks import InvalidWebhookSignatureError, process_pey_webhook

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)
logger = logging.getLogger("fiao.api")

STATIC_DIR = BASE_DIR / "static"
SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class UpdatePuestoRequest(BaseModel):
    nombre: str | None = Field(default=None, min_length=1, max_length=80)
    publicado: bool | None = None


class CreateItemRequest(BaseModel):
    nombre: str = Field(min_length=1, max_length=60)
    precio_centavos: int = Field(ge=1, le=800_000)
    box: list[float] | None = Field(default=None, min_length=4, max_length=4)
    polygon: list[list[float]] | None = None
    foto_id: int | None = None


class UpdateItemRequest(BaseModel):
    nombre: str | None = Field(default=None, min_length=1, max_length=60)
    precio_centavos: int | None = Field(default=None, ge=1, le=800_000)
    eliminar: bool = False


class CreateCobroRequest(BaseModel):
    puesto_id: str = Field(min_length=1, max_length=64)
    item_ids: list[int] = Field(min_length=1, max_length=50)
    metodo: Literal["qr", "pn"]
    telefono: str | None = None


class ResetExamplesRequest(BaseModel):
    puesto_id: str | None = Field(default=None, max_length=64)


def _resolve_edit_token(header_token: str | None, query_token: str | None) -> str:
    token = (header_token or query_token or "").strip()
    if not token:
        raise HTTPException(status_code=403, detail="Falta edit_token")
    return token


def create_app(
    settings: Settings | None = None,
    pey_client: PeyClient | None = None,
) -> FastAPI:
    """Create configured FastAPI app instance."""
    auto_reload_dotenv = settings is None
    cfg = settings or load_settings()
    cv_engine = CVEngine(model_path=cfg.cv_model_path)
    upload_limiter = SlidingWindowRateLimiter(max_requests=12, window_seconds=600)
    cobro_limiter = SlidingWindowRateLimiter(max_requests=15, window_seconds=300)
    reset_limiter = SlidingWindowRateLimiter(max_requests=10, window_seconds=60)

    def current_credentials() -> tuple[str, str]:
        api_key = "" if is_placeholder_secret(cfg.pey_api_key) else cfg.pey_api_key
        webhook_secret = "" if is_placeholder_secret(cfg.pey_webhook_secret) else cfg.pey_webhook_secret
        if auto_reload_dotenv and (not api_key or not webhook_secret):
            dotenv = read_dotenv_values()
            if not api_key:
                cand = dotenv.get("PEY_API_KEY", "").strip()
                if not is_placeholder_secret(cand):
                    api_key = cand
            if not webhook_secret:
                cand_wh = dotenv.get("PEY_WEBHOOK_SECRET", "").strip()
                if not is_placeholder_secret(cand_wh):
                    webhook_secret = cand_wh
        return api_key, webhook_secret

    def get_pey() -> PeyClient:
        if pey_client is not None:
            return pey_client
        api_key, _ = current_credentials()
        return PeyClient(api_key=api_key, base_url=cfg.pey_base_url)

    def has_pey_credentials() -> bool:
        api_key, _ = current_credentials()
        return bool(api_key) or pey_client is not None

    async def reconcile_pending_qr_cobros(
        *,
        puesto_id: str | None = None,
        cobro_id: int | None = None,
    ) -> None:
        if not has_pey_credentials():
            return
        now = int(time.time())
        candidates = get_cobros_pending_qr_reconcile(
            cfg.db_path,
            puesto_id=puesto_id,
            cobro_id=cobro_id,
            now_ts=now,
        )
        if not candidates:
            return
        client = get_pey()
        for cand in candidates:
            mark_reconcile_attempt(cfg.db_path, cand["id"], int(time.time()))
            paid_entries = await client.reconcile_qr(qr_id=str(cand["pey_id"]))
            for entry in paid_entries:
                apply_verified_payment(
                    cfg.db_path,
                    transaction_id=entry["transaction_id"],
                    webhook_id=None,
                    amount_centavos=entry["amount_centavos"],
                    date_paid=entry["date_paid"],
                    cobro_id_hint=entry["cobro_id_hint"] or cand["id"],
                    pey_id_hint=str(cand["pey_id"]),
                    num_ref_hint=cand["num_ref"],
                )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        cfg.uploads_dir.mkdir(parents=True, exist_ok=True)
        init_db(cfg.db_path)
        seed_example_puestos(cfg)
        cv_engine.load()
        yield

    application = FastAPI(title="Fiao", version="0.1.0", lifespan=lifespan)
    application.state.settings = cfg
    application.state.cv_engine = cv_engine

    if STATIC_DIR.is_dir():
        application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @application.get("/uploads/{filename}")
    async def serve_upload(filename: str):
        if not SAFE_FILENAME_RE.fullmatch(filename):
            raise HTTPException(status_code=404, detail="Archivo no encontrado")
        target = (cfg.uploads_dir / filename).resolve()
        if target.parent != cfg.uploads_dir.resolve() or not target.is_file():
            raise HTTPException(status_code=404, detail="Archivo no encontrado")
        return FileResponse(target, headers={"Cache-Control": "public, max-age=3600"})

    @application.get("/health")
    async def health():
        db_info = check_db_health(cfg.db_path)
        _, webhook_secret = current_credentials()
        return {
            "status": "ok",
            "sqlite": db_info,
            "cv": cv_engine.status(),
            "demo_mode": cfg.demo_mode,
            "pey_configured": has_pey_credentials(),
            "webhook_configured": bool(webhook_secret),
        }

    @application.get("/api/puestos")
    async def api_list_puestos():
        await reconcile_pending_qr_cobros()
        return {
            "demo_mode": cfg.demo_mode,
            "puestos": list_example_puestos(cfg.db_path),
        }

    @application.post("/api/puestos/ejemplos/reset")
    async def api_reset_example_puestos(
        request: Request,
        body: ResetExamplesRequest | None = None,
    ):
        reset_limiter.check(request)
        target_id = body.puesto_id if body else None
        await reconcile_pending_qr_cobros(puesto_id=target_id)
        try:
            result = reset_example_puestos(
                cfg.db_path,
                puesto_id=target_id,
                only_if_all_sold=False,
            )
        except PuestoNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            **result,
            "puestos": list_example_puestos(cfg.db_path),
        }

    @application.post("/api/puestos", status_code=201)
    async def api_create_puesto(
        request: Request,
        imagen: UploadFile = File(...),
        nombre: str = Form(default="Mi Puesto de Bazar"),
    ):
        upload_limiter.check(request)
        clean_nombre = (nombre or "").strip()[:80] or "Mi Puesto de Bazar"

        try:
            raw_bytes = await read_upload_limited(imagen, cfg.max_upload_bytes)
        except ImageTooLargeError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except InvalidImageError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        puesto_id = f"p-{secrets.token_urlsafe(6).replace('_', '').replace('-', '')[:8]}"
        edit_token = secrets.token_urlsafe(24)

        try:
            pil_img, width, height, filename = await asyncio.to_thread(
                process_and_save_image,
                raw_bytes,
                uploads_dir=cfg.uploads_dir,
                puesto_id=puesto_id,
            )
        except InvalidImageError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            detections = await cv_engine.segment(pil_img)
            polygons = [d.polygon for d in detections]

            puesto = create_puesto(
                cfg.db_path,
                puesto_id=puesto_id,
                nombre=clean_nombre,
                imagen_path=filename,
                imagen_width=width,
                imagen_height=height,
                edit_token=edit_token,
                initial_polygons=polygons,
                publicado=False,
                es_ejemplo=False,
            )
        except Exception:
            (cfg.uploads_dir / filename).unlink(missing_ok=True)
            raise
        puesto["cv_mode"] = cv_engine.mode
        puesto["demo_mode"] = cfg.demo_mode
        return puesto

    @application.post("/api/puestos/{puesto_id}/fotos", status_code=201)
    async def api_add_foto(
        request: Request,
        puesto_id: str,
        imagen: UploadFile = File(...),
        x_edit_token: str | None = Header(default=None),
        edit_token: str | None = Query(default=None),
    ):
        upload_limiter.check(request)
        token = _resolve_edit_token(x_edit_token, edit_token)

        try:
            verify_puesto_edit_access(
                cfg.db_path,
                puesto_id=puesto_id,
                edit_token=token,
                check_foto_limit=True,
            )
        except PuestoNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ForbiddenEditError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except PhotoLimitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            raw_bytes = await read_upload_limited(imagen, cfg.max_upload_bytes)
        except ImageTooLargeError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except InvalidImageError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            pil_img, width, height, filename = await asyncio.to_thread(
                process_and_save_image,
                raw_bytes,
                uploads_dir=cfg.uploads_dir,
                puesto_id=puesto_id,
                file_stem=f"{puesto_id}-f{secrets.token_hex(4)}",
            )
        except InvalidImageError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            detections = await cv_engine.segment(pil_img)
            polygons = [d.polygon for d in detections]

            result = add_foto_to_puesto(
                cfg.db_path,
                puesto_id=puesto_id,
                edit_token=token,
                imagen_path=filename,
                imagen_width=width,
                imagen_height=height,
                initial_polygons=polygons,
            )
        except PuestoNotFoundError as exc:
            (cfg.uploads_dir / filename).unlink(missing_ok=True)
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ForbiddenEditError as exc:
            (cfg.uploads_dir / filename).unlink(missing_ok=True)
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except PhotoLimitError as exc:
            (cfg.uploads_dir / filename).unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception:
            (cfg.uploads_dir / filename).unlink(missing_ok=True)
            raise

        result["cv_mode"] = cv_engine.mode
        result["demo_mode"] = cfg.demo_mode
        return result

    @application.put("/api/puestos/{puesto_id}")
    async def api_update_puesto(
        puesto_id: str,
        body: UpdatePuestoRequest,
        x_edit_token: str | None = Header(default=None),
        edit_token: str | None = Query(default=None),
    ):
        token = _resolve_edit_token(x_edit_token, edit_token)
        try:
            puesto = update_puesto(
                cfg.db_path,
                puesto_id=puesto_id,
                edit_token=token,
                nombre=body.nombre,
                publicado=body.publicado,
            )
        except PuestoNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ForbiddenEditError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        puesto["demo_mode"] = cfg.demo_mode
        return puesto

    @application.post("/api/puestos/{puesto_id}/items", status_code=201)
    async def api_add_item(
        puesto_id: str,
        body: CreateItemRequest,
        x_edit_token: str | None = Header(default=None),
        edit_token: str | None = Query(default=None),
    ):
        token = _resolve_edit_token(x_edit_token, edit_token)
        try:
            if body.box is not None:
                polygon = box_to_4vertex_polygon(body.box[0], body.box[1], body.box[2], body.box[3])
            elif body.polygon is not None:
                polygon = validate_polygon(body.polygon)
            else:
                raise HTTPException(status_code=400, detail="Debes enviar box o polygon")
        except InvalidBoxError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            item = add_item_to_puesto(
                cfg.db_path,
                puesto_id=puesto_id,
                edit_token=token,
                nombre=body.nombre.strip(),
                precio_centavos=body.precio_centavos,
                polygon=polygon,
                foto_id=body.foto_id,
            )
        except PuestoNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ForbiddenEditError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        return item

    @application.put("/api/items/{item_id}")
    async def api_update_item(
        item_id: int,
        body: UpdateItemRequest,
        x_edit_token: str | None = Header(default=None),
        edit_token: str | None = Query(default=None),
    ):
        token = _resolve_edit_token(x_edit_token, edit_token)
        try:
            return update_or_delete_item(
                cfg.db_path,
                item_id=item_id,
                edit_token=token,
                nombre=body.nombre,
                precio_centavos=body.precio_centavos,
                eliminar=body.eliminar,
            )
        except ItemNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ForbiddenEditError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ItemUnavailableError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @application.delete("/api/items/{item_id}")
    async def api_delete_item(
        item_id: int,
        x_edit_token: str | None = Header(default=None),
        edit_token: str | None = Query(default=None),
    ):
        token = _resolve_edit_token(x_edit_token, edit_token)
        try:
            return update_or_delete_item(
                cfg.db_path,
                item_id=item_id,
                edit_token=token,
                eliminar=True,
            )
        except ItemNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ForbiddenEditError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ItemUnavailableError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @application.get("/api/puestos/{puesto_id}")
    async def api_get_puesto(puesto_id: str):
        await reconcile_pending_qr_cobros(puesto_id=puesto_id)
        try:
            puesto = get_puesto_public(cfg.db_path, puesto_id)
        except PuestoNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        puesto["demo_mode"] = cfg.demo_mode
        return puesto

    @application.post("/api/cobros", status_code=201)
    async def api_create_cobro(request: Request, body: CreateCobroRequest):
        cobro_limiter.check(request)

        clean_phone = (body.telefono or "").strip()
        if body.metodo == "pn":
            if not PHONE_RE.fullmatch(clean_phone):
                raise HTTPException(
                    status_code=400,
                    detail="Para CoDi Push ingresa un número celular válido de 10 dígitos.",
                )

        if not has_pey_credentials():
            raise HTTPException(
                status_code=503,
                detail="Configura tu PEY_API_KEY real en el archivo .env (actualmente está vacía o tiene el valor de ejemplo pey_test_xxxx...).",
            )

        # tx1: BEGIN IMMEDIATE -> release expired -> reserve items -> insert cobro 'creando'
        try:
            reserved = tx1_reserve_and_create_cobro(
                cfg.db_path,
                puesto_id=body.puesto_id,
                item_ids=body.item_ids,
                metodo=body.metodo,
                demo_mode=cfg.demo_mode,
                expiration_seconds=cfg.cobro_expiration_seconds,
            )
        except PuestoNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ItemUnavailableError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except InvalidAmountError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        cobro_id = int(reserved["cobro_id"])
        num_ref = reserved["num_ref"]
        amount_centavos = int(reserved["monto_cobrado_centavos"])
        first_item = reserved["items"][0]["nombre"] if reserved["items"] else "Bazar"
        if len(reserved["items"]) > 1:
            concept = f"Fiao {len(reserved['items'])} arts {reserved['puesto_nombre']}"
        else:
            concept = f"Fiao {first_item}"

        client = get_pey()
        try:
            if body.metodo == "qr":
                pey_resp = await client.create_qr(
                    cobro_id=cobro_id,
                    num_ref=num_ref,
                    amount_centavos=amount_centavos,
                    concept=concept,
                    expiration=cfg.cobro_expiration_seconds,
                )
            else:
                pey_resp = await client.create_push(
                    cobro_id=cobro_id,
                    num_ref=num_ref,
                    amount_centavos=amount_centavos,
                    phone_number=clean_phone,
                    concept=concept,
                    expiration=cfg.cobro_expiration_seconds,
                )
        except (PeyError, ValueError) as exc:
            # tx2 failure path: mark fallido and release items
            tx2_fail_and_release_cobro(cfg.db_path, cobro_id=cobro_id)
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        # tx2 success path: confirm pendiente + store pey_id / qr_string
        cobro = tx2_confirm_cobro(
            cfg.db_path,
            cobro_id=cobro_id,
            pey_id=pey_resp["pey_id"],
            qr_string=pey_resp.get("qr_string"),
        )
        assert cobro is not None
        cobro["demo_mode"] = cfg.demo_mode
        return cobro

    @application.get("/api/cobros/{cobro_id}")
    async def api_get_cobro(cobro_id: int):
        await reconcile_pending_qr_cobros(cobro_id=cobro_id)
        cobro = get_cobro_status(cfg.db_path, cobro_id)
        if cobro is None:
            raise HTTPException(status_code=404, detail="Cobro no encontrado")

        cobro["demo_mode"] = cfg.demo_mode
        return cobro

    @application.get("/api/puestos/{puesto_id}/ventas")
    async def api_get_ventas(
        puesto_id: str,
        x_edit_token: str | None = Header(default=None),
        edit_token: str | None = Query(default=None),
    ):
        token = _resolve_edit_token(x_edit_token, edit_token)
        await reconcile_pending_qr_cobros(puesto_id=puesto_id)
        try:
            data = get_puesto_ventas(cfg.db_path, puesto_id=puesto_id, edit_token=token)
        except PuestoNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ForbiddenEditError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        data["demo_mode"] = cfg.demo_mode
        return data

    @application.post("/webhooks/pey")
    async def webhooks_pey(request: Request):
        _, webhook_secret = current_credentials()
        if not webhook_secret:
            raise HTTPException(status_code=503, detail="PEY_WEBHOOK_SECRET no configurado")

        raw_body = await request.body()
        try:
            result = process_pey_webhook(
                cfg.db_path,
                raw_body=raw_body,
                headers=request.headers,
                secret=webhook_secret,
            )
        except InvalidWebhookSignatureError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(status_code=200, content=result)

    def _serve_spa():
        index_file = STATIC_DIR / "index.html"
        if not index_file.is_file():
            raise HTTPException(status_code=404, detail="Frontend no encontrado")
        return FileResponse(index_file)

    @application.get("/")
    async def spa_home():
        return _serve_spa()

    @application.get("/p/{puesto_id}")
    async def spa_buyer(puesto_id: str):
        return _serve_spa()

    @application.get("/v/{puesto_id}")
    async def spa_seller(puesto_id: str):
        return _serve_spa()

    @application.get("/privacidad")
    async def static_privacidad():
        privacy_file = STATIC_DIR / "privacidad.html"
        if not privacy_file.is_file():
            raise HTTPException(status_code=404, detail="Aviso de privacidad no encontrado")
        return FileResponse(privacy_file)

    return application


app = create_app()
