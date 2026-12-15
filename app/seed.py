"""Preload 2 ready-to-test example puestos with crisp Pillow illustrations and aligned polygons."""

from __future__ import annotations

import json
import secrets
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from app.config import Settings
from app.db import immediate_tx, open_db

W = 1200
H = 900


def _load_font(size: int) -> ImageFont.ImageFont:
    for candidate in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    ):
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size=size)
    return ImageFont.load_default()


def _draw_table_background(draw: ImageDraw.ImageDraw, top_color: tuple[int, int, int], wood_a: tuple[int, int, int], wood_b: tuple[int, int, int]) -> None:
    draw.rectangle([0, 0, W, 210], fill=top_color)
    draw.rectangle([0, 210, W, H], fill=wood_a)
    for y in range(225, H, 58):
        draw.line([(0, y), (W, y)], fill=wood_b, width=4)
    # Soft vignette/table edge
    draw.rectangle([0, 206, W, 216], fill=wood_b)


def _norm_poly(points_px: list[tuple[int, int]]) -> list[list[float]]:
    return [[round(x / W, 4), round(y / H, 4)] for x, y in points_px]


def _build_bazar_diseno(uploads_dir: Path) -> tuple[str, list[dict]]:
    img = Image.new("RGB", (W, H), (244, 236, 224))
    draw = ImageDraw.Draw(img)
    _draw_table_background(draw, (242, 231, 217), (218, 185, 148), (198, 162, 124))
    font_title = _load_font(34)
    font_label = _load_font(22)

    draw.text((48, 52), "Ceramica y Diseno - Mesa Bazar CU", fill=(58, 42, 30), font=font_title)
    draw.text((48, 102), "Toca cualquier objeto para apartar y pagar con CoDi", fill=(112, 85, 64), font=font_label)

    # 1. Taza artesanal (terracotta mug + handle)
    draw.ellipse([105, 315, 295, 375], fill=(162, 82, 54), outline=(92, 42, 26), width=4)
    draw.rectangle([105, 345, 295, 535], fill=(196, 104, 72))
    draw.ellipse([105, 505, 295, 565], fill=(196, 104, 72), outline=(92, 42, 26), width=4)
    draw.arc([268, 372, 342, 495], start=-90, end=90, fill=(176, 90, 60), width=18)
    draw.text((140, 420), "TAZA", fill=(255, 245, 235), font=font_label)
    taza_poly = _norm_poly([(100, 315), (298, 315), (344, 372), (344, 495), (295, 565), (100, 565)])

    # 2. Vela de soya en frasco ambar
    draw.rounded_rectangle([420, 325, 565, 545], radius=24, fill=(176, 118, 42), outline=(98, 62, 18), width=4)
    draw.rectangle([442, 292, 543, 332], fill=(64, 52, 44))
    draw.rectangle([444, 390, 541, 470], fill=(247, 239, 224))
    draw.text((462, 418), "VELA", fill=(64, 52, 44), font=font_label)
    vela_poly = _norm_poly([(418, 290), (568, 290), (568, 548), (418, 548)])

    # 3. Totebag serigrafiada
    draw.polygon([(645, 340), (885, 340), (905, 635), (625, 635)], fill=(240, 234, 218), outline=(120, 110, 92), width=4)
    draw.arc([695, 235, 835, 390], start=180, end=360, fill=(214, 198, 172), width=16)
    draw.ellipse([705, 420, 825, 540], fill=(42, 118, 96))
    draw.text((696, 560), "TOTEBAG", fill=(54, 48, 40), font=font_label)
    tote_poly = _norm_poly([(695, 235), (835, 235), (888, 340), (908, 638), (622, 638), (642, 340)])

    # 4. Libreta cosida (4 vertices exactos)
    draw.rounded_rectangle([948, 295, 1125, 560], radius=14, fill=(48, 86, 128), outline=(28, 48, 76), width=4)
    draw.rectangle([948, 295, 978, 560], fill=(28, 52, 82))
    draw.rectangle([995, 360, 1098, 425], fill=(245, 240, 225))
    draw.text((1002, 380), "NOTAS", fill=(28, 48, 76), font=font_label)
    libreta_poly = _norm_poly([(946, 293), (1127, 293), (1127, 562), (946, 562)])

    # 5. Maceta mini con suculenta
    draw.polygon([(220, 690), (390, 690), (362, 835), (248, 835)], fill=(224, 142, 92), outline=(126, 68, 38), width=4)
    draw.ellipse([240, 610, 315, 700], fill=(72, 146, 88), outline=(38, 88, 48), width=3)
    draw.ellipse([295, 605, 370, 695], fill=(86, 162, 98), outline=(38, 88, 48), width=3)
    draw.ellipse([268, 588, 342, 678], fill=(98, 178, 108), outline=(38, 88, 48), width=3)
    maceta_poly = _norm_poly([(218, 688), (248, 588), (362, 588), (392, 688), (364, 838), (246, 838)])

    filename = "bazar-diseno.jpg"
    img.save(uploads_dir / filename, format="JPEG", quality=88)

    items = [
        {"nombre": "Taza barro esmaltada", "precio_centavos": 18000, "polygon": taza_poly},
        {"nombre": "Vela soya lavanda", "precio_centavos": 14500, "polygon": vela_poly},
        {"nombre": "Totebag serigrafia CU", "precio_centavos": 22000, "polygon": tote_poly},
        {"nombre": "Libreta cosida A5", "precio_centavos": 9500, "polygon": libreta_poly},
        {"nombre": "Maceta mini suculenta", "precio_centavos": 6500, "polygon": maceta_poly},
    ]
    return filename, items


def _build_mesa_geek(uploads_dir: Path) -> tuple[str, list[dict]]:
    img = Image.new("RGB", (W, H), (232, 238, 245))
    draw = ImageDraw.Draw(img)
    _draw_table_background(draw, (32, 41, 59), (226, 232, 240), (196, 206, 220))
    font_title = _load_font(34)
    font_label = _load_font(22)

    draw.text((48, 52), "Stickers, Pines y Zines - Fac. Ingenieria", fill=(248, 250, 252), font=font_title)
    draw.text((48, 102), "Catalogo interactivo en vivo con liquidacion CoDi", fill=(148, 163, 184), font=font_label)

    # 1. Zine ilustrado
    draw.rectangle([95, 290, 325, 600], fill=(250, 204, 21), outline=(30, 41, 59), width=5)
    draw.rectangle([125, 330, 295, 465], fill=(15, 23, 42))
    draw.text((158, 385), "ZINE", fill=(250, 204, 21), font=font_title)
    zine_poly = _norm_poly([(92, 288), (328, 288), (328, 602), (92, 602)])

    # 2. Pack stickers holograficos
    draw.rounded_rectangle([395, 325, 610, 520], radius=26, fill=(14, 165, 233), outline=(12, 74, 110), width=5)
    draw.ellipse([445, 365, 560, 480], fill=(244, 114, 182), outline=(255, 255, 255), width=4)
    draw.text((442, 410), "PACK", fill=(255, 255, 255), font=font_label)
    stickers_poly = _norm_poly([(392, 322), (612, 322), (612, 522), (392, 522)])

    # 3. Pin esmaltado cohete
    draw.ellipse([685, 315, 865, 495], fill=(16, 185, 129), outline=(6, 78, 59), width=5)
    draw.polygon([(775, 345), (815, 440), (775, 422), (735, 440)], fill=(255, 255, 255))
    pin_poly = _norm_poly([(775, 312), (842, 340), (868, 405), (842, 470), (775, 498), (708, 470), (682, 405), (708, 340)])

    # 4. Gorra bordada
    draw.ellipse([895, 455, 1110, 645], fill=(225, 29, 72), outline=(136, 19, 55), width=5)
    draw.chord([865, 555, 1085, 695], start=0, end=195, fill=(190, 18, 60), outline=(136, 19, 55), width=5)
    draw.text((958, 525), "CAP", fill=(255, 255, 255), font=font_label)
    gorra_poly = _norm_poly([(900, 455), (1090, 455), (1112, 560), (1080, 692), (868, 635), (892, 540)])

    filename = "mesa-geek.jpg"
    img.save(uploads_dir / filename, format="JPEG", quality=88)

    items = [
        {"nombre": "Zine Risografia #04", "precio_centavos": 8500, "polygon": zine_poly},
        {"nombre": "Pack 5 Stickers Holo", "precio_centavos": 5000, "polygon": stickers_poly},
        {"nombre": "Pin Esmaltado Cohete", "precio_centavos": 11000, "polygon": pin_poly},
        {"nombre": "Gorra Bordada Retro", "precio_centavos": 26000, "polygon": gorra_poly},
    ]
    return filename, items


def seed_example_puestos(settings: Settings) -> None:
    """Create the 2 preloaded example puestos if they do not exist yet."""
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)
    builders = [
        ("bazar-diseno", "Ceramica y Diseno · Bazar CU", _build_bazar_diseno),
        ("mesa-geek", "Stickers, Pines y Zines · Fac. Ingenieria", _build_mesa_geek),
    ]

    with open_db(settings.db_path) as conn:
        for idx, (puesto_id, nombre, builder_fn) in enumerate(builders):
            exists = conn.execute("SELECT 1 FROM puestos WHERE id = ?;", (puesto_id,)).fetchone()
            img_file = settings.uploads_dir / f"{puesto_id}.jpg"
            if exists and img_file.is_file():
                continue

            filename, items = builder_fn(settings.uploads_dir)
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
                    (puesto_id, nombre, filename, W, H, token, now),
                )
                for item in items:
                    conn.execute(
                        """
                        INSERT INTO items (puesto_id, nombre, precio_centavos, stock, polygon_json, estado)
                        VALUES (?, ?, ?, 1, ?, 'disponible');
                        """,
                        (puesto_id, item["nombre"], item["precio_centavos"], json.dumps(item["polygon"])),
                    )
