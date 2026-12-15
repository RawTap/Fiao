"""Preload 3 real-photo example puestos with YOLO11s-seg ONNX polygons."""

from __future__ import annotations

import json
import secrets
import shutil
import time
from pathlib import Path
from typing import Any

from app.config import Settings
from app.db import immediate_tx, open_db

SEED_ASSETS_DIR = Path(__file__).resolve().parent / "seed_assets"

EXAMPLE_PUESTOS: tuple[dict[str, Any], ...] = (
    {
        "id": "taller-ceramica",
        "nombre": "Cerámica de Taller · Tazas y Platos",
        "filename": "taller-ceramica.jpg",
        "width": 1200,
        "height": 800,
        "items": [
            {
                "nombre": "Taza cerámica rosa arena",
                "precio_centavos": 22000,
                "polygon": [[0.0703, 0.5316], [0.0703, 0.63], [0.1078, 0.6604], [0.1656, 0.6628], [0.1594, 0.6557], [0.2, 0.637], [0.2359, 0.5831], [0.2359, 0.5621], [0.2031, 0.5433], [0.1922, 0.5059], [0.1734, 0.4895], [0.1094, 0.4918], [0.0797, 0.5105]],
            },
            {
                "nombre": "Taza cerámica azul cielo",
                "precio_centavos": 24000,
                "polygon": [[0.25, 0.4848], [0.2469, 0.5878], [0.2734, 0.6112], [0.3516, 0.5995], [0.4016, 0.5457], [0.3984, 0.5129], [0.3656, 0.5059], [0.35, 0.4637], [0.2828, 0.459]],
            },
            {
                "nombre": "Taza cerámica terracota",
                "precio_centavos": 24000,
                "polygon": [[0.3984, 0.5691], [0.4219, 0.5831], [0.4766, 0.5831], [0.5078, 0.5667], [0.5453, 0.5152], [0.5469, 0.4848], [0.5344, 0.466], [0.5109, 0.4707], [0.5047, 0.4473], [0.4844, 0.4309], [0.4172, 0.4333], [0.4, 0.4543]],
            },
            {
                "nombre": "Taza cerámica crema verde",
                "precio_centavos": 25000,
                "polygon": [[0.5453, 0.4356], [0.5453, 0.4824], [0.5547, 0.4824], [0.5625, 0.5012], [0.5563, 0.5246], [0.5828, 0.5433], [0.6391, 0.5363], [0.6922, 0.4801], [0.6922, 0.4614], [0.6813, 0.4473], [0.6578, 0.4473], [0.6484, 0.4215], [0.6297, 0.4052], [0.5687, 0.4052]],
            },
            {
                "nombre": "Taza cerámica azul marino",
                "precio_centavos": 26000,
                "polygon": [[0.6813, 0.3934], [0.6766, 0.459], [0.6828, 0.4567], [0.7125, 0.5059], [0.7688, 0.5059], [0.8187, 0.4496], [0.8172, 0.4262], [0.7844, 0.4169], [0.775, 0.3888], [0.7562, 0.377], [0.6984, 0.377]],
            },
            {
                "nombre": "Taza cerámica verde bosque",
                "precio_centavos": 26000,
                "polygon": [[0.8063, 0.4169], [0.8172, 0.4496], [0.8391, 0.4778], [0.9078, 0.4707], [0.9469, 0.4239], [0.9406, 0.3981], [0.9156, 0.3911], [0.8922, 0.3536], [0.8156, 0.3607]],
            },
        ],
    },
    {
        "id": "vivero-suculentas",
        "nombre": "Vivero de Barro · Suculentas",
        "filename": "vivero-suculentas.jpg",
        "width": 1200,
        "height": 800,
        "items": [
            {
                "nombre": "Maceta barro crásula",
                "precio_centavos": 11000,
                "polygon": [[0.3563, 0.3279], [0.3031, 0.3888], [0.3156, 0.4333], [0.2828, 0.4614], [0.3187, 0.6721], [0.3844, 0.6862], [0.4094, 0.6628], [0.4422, 0.4848], [0.4094, 0.4356], [0.4203, 0.3583]],
            },
            {
                "nombre": "Maceta barro siempreviva",
                "precio_centavos": 12500,
                "polygon": [[0.4984, 0.4005], [0.4797, 0.4473], [0.4469, 0.4778], [0.4813, 0.74], [0.5062, 0.7681], [0.5641, 0.7681], [0.5781, 0.7166], [0.5656, 0.4473], [0.5813, 0.4309], [0.5406, 0.4005]],
            },
            {
                "nombre": "Maceta barro sedum",
                "precio_centavos": 12000,
                "polygon": [[0.8047, 0.356], [0.7156, 0.3724], [0.675, 0.4052], [0.675, 0.4239], [0.7609, 0.5246], [0.7453, 0.6347], [0.7578, 0.6651], [0.8172, 0.6464], [0.8531, 0.4895], [0.8484, 0.3958]],
            },
            {
                "nombre": "Maceta barro echeveria",
                "precio_centavos": 13500,
                "polygon": [[0.625, 0.3934], [0.5875, 0.4145], [0.5641, 0.5059], [0.5828, 0.7845], [0.6094, 0.8361], [0.6844, 0.8478], [0.7188, 0.8033], [0.7578, 0.5269], [0.7125, 0.4543]],
            },
        ],
    },
    {
        "id": "barra-mezcal",
        "nombre": "Mezcal Artesanal · Barra Oaxaca",
        "filename": "barra-mezcal.jpg",
        "width": 800,
        "height": 1200,
        "items": [
            {
                "nombre": "Mezcal San Andrés (750 ml)",
                "precio_centavos": 68000,
                "polygon": [[0.2646, 0.1969], [0.2037, 0.2172], [0.2014, 0.3844], [0.1335, 0.4828], [0.1358, 0.8719], [0.185, 0.9047], [0.3326, 0.8797], [0.3513, 0.4703], [0.2927, 0.3875], [0.2998, 0.2328]],
            },
            {
                "nombre": "Mezcal Santa Ana (750 ml)",
                "precio_centavos": 65000,
                "polygon": [[0.5059, 0.2484], [0.4754, 0.4078], [0.4262, 0.4609], [0.4309, 0.8016], [0.5457, 0.8391], [0.5972, 0.8203], [0.6019, 0.4688], [0.5527, 0.4109], [0.5527, 0.2609]],
            },
            {
                "nombre": "Mezcal San Juan (750 ml)",
                "precio_centavos": 65000,
                "polygon": [[0.7447, 0.2781], [0.6792, 0.2891], [0.6792, 0.4234], [0.6417, 0.4688], [0.644, 0.7891], [0.6792, 0.7562], [0.7424, 0.7562], [0.7822, 0.7828], [0.7986, 0.4766], [0.7518, 0.4219]],
            },
            {
                "nombre": "Vasito mezcalero clásico",
                "precio_centavos": 8500,
                "polygon": [[0.8267, 0.725], [0.815, 0.7344], [0.8314, 0.825], [0.8595, 0.8375], [0.9133, 0.8344], [0.9297, 0.8219], [0.9391, 0.7406], [0.9087, 0.725]],
            },
            {
                "nombre": "Vasito mezcalero grande",
                "precio_centavos": 9500,
                "polygon": [[0.4754, 0.8031], [0.4075, 0.8031], [0.3466, 0.8234], [0.3607, 0.9359], [0.3981, 0.9719], [0.452, 0.9688], [0.4918, 0.9406], [0.5082, 0.8234]],
            },
            {
                "nombre": "Vasito mezcalero tallado",
                "precio_centavos": 9000,
                "polygon": [[0.6721, 0.7531], [0.6417, 0.7719], [0.6534, 0.875], [0.6721, 0.8969], [0.733, 0.9047], [0.7705, 0.8797], [0.7799, 0.7781], [0.7541, 0.7531]],
            },
        ],
    },
)


def seed_example_puestos(settings: Settings) -> None:
    """Ensure the 3 real-photo example puestos exist and safely retire any legacy example rows."""
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)
    active_ids = tuple(spec["id"] for spec in EXAMPLE_PUESTOS)
    placeholders = ",".join("?" for _ in active_ids)

    with open_db(settings.db_path) as conn:
        # Retire legacy example puestos softly without deleting rows referenced by cobros/pagos_webhook
        with immediate_tx(conn):
            conn.execute(
                f"""
                UPDATE puestos
                SET es_ejemplo = 0, publicado = 0
                WHERE es_ejemplo = 1 AND id NOT IN ({placeholders});
                """,
                active_ids,
            )

        for idx, spec in enumerate(EXAMPLE_PUESTOS):
            puesto_id = spec["id"]
            filename = spec["filename"]
            src_img = SEED_ASSETS_DIR / filename
            dst_img = settings.uploads_dir / filename
            if src_img.is_file() and not dst_img.is_file():
                shutil.copyfile(src_img, dst_img)

            exists = conn.execute("SELECT 1 FROM puestos WHERE id = ?;", (puesto_id,)).fetchone()
            if exists:
                continue

            now = int(time.time()) + idx
            token = secrets.token_urlsafe(18)
            with immediate_tx(conn):
                conn.execute(
                    """
                    INSERT INTO puestos (
                        id, nombre, imagen_path, imagen_width, imagen_height,
                        edit_token, publicado, es_ejemplo, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 1, 1, ?);
                    """,
                    (puesto_id, spec["nombre"], filename, spec["width"], spec["height"], token, now),
                )
                cur_foto = conn.execute(
                    """
                    INSERT INTO puesto_fotos (
                        puesto_id, imagen_path, imagen_width, imagen_height, orden, created_at
                    ) VALUES (?, ?, ?, ?, 0, ?);
                    """,
                    (puesto_id, filename, spec["width"], spec["height"], now),
                )
                foto_id = int(cur_foto.lastrowid)
                for item in spec["items"]:
                    conn.execute(
                        """
                        INSERT INTO items (puesto_id, foto_id, nombre, precio_centavos, stock, polygon_json, estado)
                        VALUES (?, ?, ?, ?, 1, ?, 'disponible');
                        """,
                        (puesto_id, foto_id, item["nombre"], item["precio_centavos"], json.dumps(item["polygon"])),
                    )
