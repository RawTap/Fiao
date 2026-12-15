"""Preload 2 real-photo example puestos with YOLO11s-seg ONNX polygons (plus 1 manual 4-vertex fallback)."""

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
        "id": "bazar-osos",
        "nombre": "Osos Escandalosos · Bazar Ciencias",
        "filename": "bazar-osos.jpg",
        "width": 1200,
        "height": 626,
        "items": [
            {
                "nombre": "Pardo clasico (izq.)",
                "precio_centavos": 13000,
                "polygon": [[0.2219, 0.1078], [0.0875, 0.0749], [0.0422, 0.2994], [0.0, 0.3563], [0.0, 0.4371], [0.0437, 0.4401], [0.0531, 0.6946], [0.1203, 0.6916], [0.1156, 0.5599], [0.075, 0.5509], [0.1094, 0.506], [0.125, 0.2096], [0.2313, 0.1677]],
            },
            {
                "nombre": "Polar abrazable",
                "precio_centavos": 14500,
                "polygon": [[0.125, 0.1946], [0.1078, 0.5509], [0.1328, 0.8503], [0.1922, 0.8802], [0.2406, 0.7874], [0.275, 0.8892], [0.325, 0.8862], [0.3422, 0.7665], [0.3094, 0.2066]],
            },
            {
                "nombre": "Panda curioso",
                "precio_centavos": 13000,
                "polygon": [[0.4406, 0.0898], [0.3563, 0.0898], [0.2891, 0.1467], [0.3125, 0.2186], [0.3391, 0.7515], [0.3719, 0.7246], [0.3969, 0.6377], [0.4016, 0.5599], [0.3578, 0.5808], [0.3484, 0.5509], [0.4047, 0.4341], [0.4219, 0.2695], [0.45, 0.2036]],
            },
            {
                "nombre": "Panda clasico",
                "precio_centavos": 15000,
                "polygon": [[0.4938, 0.1647], [0.4234, 0.2754], [0.4078, 0.4311], [0.35, 0.5689], [0.4031, 0.5659], [0.3969, 0.7964], [0.4188, 0.8952], [0.4547, 0.9012], [0.5094, 0.8144], [0.5719, 0.9012], [0.6078, 0.8024], [0.6094, 0.3263], [0.5609, 0.1946]],
            },
            {
                "nombre": "Panda timido",
                "precio_centavos": 13000,
                "polygon": [[0.5813, 0.1228], [0.5656, 0.2036], [0.6125, 0.3353], [0.6172, 0.6377], [0.6359, 0.7096], [0.6766, 0.7246], [0.6891, 0.6108], [0.6562, 0.6108], [0.6469, 0.5719], [0.6953, 0.4491], [0.7328, 0.2395], [0.7063, 0.1437]],
            },
            {
                "nombre": "Pardo sonriente",
                "precio_centavos": 14500,
                "polygon": [[0.7438, 0.2156], [0.6984, 0.4551], [0.65, 0.5479], [0.6516, 0.6018], [0.6953, 0.5958], [0.6766, 0.8383], [0.6922, 0.8952], [0.7328, 0.9072], [0.7859, 0.8114], [0.8109, 0.8982], [0.8594, 0.9162], [0.9062, 0.6228], [0.9469, 0.6138], [0.8953, 0.2545]],
            },
            {
                "nombre": "Polar clasico (der.)",
                "precio_centavos": 13000,
                "polygon": [[0.8281, 0.1257], [0.8063, 0.2216], [0.8922, 0.2545], [0.9203, 0.506], [0.9469, 0.5629], [0.9563, 0.509], [0.9844, 0.4671], [0.9672, 0.1138], [0.8641, 0.0988]],
            },
        ],
    },
    {
        "id": "llaveros-geek",
        "nombre": "Llaveros y Peluches · Mesa Bazar",
        "filename": "llaveros-geek.jpg",
        "width": 1200,
        "height": 900,
        "items": [
            {
                "nombre": "Llavero Chucky",
                "precio_centavos": 8500,
                "polygon": [[0.125, 0.1083], [0.0344, 0.2021], [0.075, 0.2625], [0.025, 0.3667], [0.0453, 0.3708], [0.0766, 0.3312], [0.0938, 0.4583], [0.1688, 0.4708], [0.1953, 0.3521], [0.2203, 0.3354], [0.2422, 0.2542], [0.2094, 0.1667], [0.1578, 0.1083]],
            },
            {
                "nombre": "Monedero Labubu morado",
                "precio_centavos": 9500,
                "polygon": [[0.232, 0.1141], [0.443, 0.1141], [0.443, 0.3982], [0.232, 0.3982]],
            },
            {
                "nombre": "Capibara con lentes",
                "precio_centavos": 11000,
                "polygon": [[0.5813, 0.1187], [0.5062, 0.1021], [0.475, 0.1437], [0.4531, 0.2146], [0.4328, 0.225], [0.4516, 0.2729], [0.4344, 0.3542], [0.4531, 0.3812], [0.575, 0.3708], [0.6266, 0.3208], [0.6312, 0.2875], [0.6125, 0.2583], [0.6234, 0.1729]],
            },
            {
                "nombre": "Peluche Envidia",
                "precio_centavos": 9000,
                "polygon": [[0.6438, 0.1104], [0.6188, 0.1375], [0.6156, 0.2104], [0.6328, 0.2854], [0.6344, 0.4542], [0.6594, 0.4792], [0.7156, 0.4813], [0.7344, 0.4583], [0.7391, 0.3125], [0.7984, 0.3396], [0.8031, 0.2479], [0.7531, 0.1667]],
            },
            {
                "nombre": "Peluche Kuromi",
                "precio_centavos": 11500,
                "polygon": [[0.8047, 0.2229], [0.8078, 0.2687], [0.8359, 0.3104], [0.8297, 0.3875], [0.8641, 0.4417], [0.9219, 0.4646], [0.9984, 0.4229], [0.9984, 0.2104], [0.9297, 0.1708], [0.8969, 0.1708]],
            },
            {
                "nombre": "Llavero Luigi",
                "precio_centavos": 12000,
                "polygon": [[0.275, 0.4104], [0.2, 0.4292], [0.1766, 0.5312], [0.1938, 0.5958], [0.1172, 0.6583], [0.1328, 0.6896], [0.1797, 0.6854], [0.1812, 0.7875], [0.1562, 0.8354], [0.1812, 0.8667], [0.2953, 0.8542], [0.3063, 0.6604], [0.3672, 0.6312], [0.3047, 0.5875], [0.3219, 0.4708]],
            },
            {
                "nombre": "Llavero Wolverine",
                "precio_centavos": 12500,
                "polygon": [[0.5969, 0.5021], [0.4703, 0.5021], [0.3969, 0.5708], [0.4031, 0.6625], [0.3688, 0.7], [0.3688, 0.7396], [0.4672, 0.7271], [0.4234, 0.8313], [0.4391, 0.8708], [0.5125, 0.8333], [0.5469, 0.8583], [0.5906, 0.8396], [0.5531, 0.7542], [0.6297, 0.7375], [0.6203, 0.6687], [0.6391, 0.6333]],
            },
            {
                "nombre": "Llavero Cinnamoroll",
                "precio_centavos": 13000,
                "polygon": [[0.7281, 0.4938], [0.7094, 0.5146], [0.7063, 0.65], [0.7422, 0.7583], [0.7453, 0.8729], [0.7766, 0.9229], [0.8656, 0.9271], [0.9016, 0.85], [0.9766, 0.8167], [0.9719, 0.7646], [0.9031, 0.6708], [0.8969, 0.6021], [0.8469, 0.5], [0.7812, 0.5167]],
            },
        ],
    },
)


def seed_example_puestos(settings: Settings) -> None:
    """Ensure the 2 real-photo example puestos exist and safely retire any legacy example rows."""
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
