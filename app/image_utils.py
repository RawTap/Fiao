"""Safe image upload reading, EXIF orientation fix, resize to 1280px, and JPEG saving."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from fastapi import UploadFile
from PIL import Image, ImageOps, UnidentifiedImageError

# Anti decompression-bomb limit (~25 MP)
Image.MAX_IMAGE_PIXELS = 25_000_000

MAX_SIDE_PX = 1280


class ImageTooLargeError(Exception):
    """Raised when uploaded file exceeds max_upload_bytes."""


class InvalidImageError(Exception):
    """Raised when uploaded bytes cannot be decoded as a valid image."""


async def read_upload_limited(upload: UploadFile, max_bytes: int) -> bytes:
    """Read an UploadFile in chunks without buffering unbounded payloads."""
    chunks: list[bytes] = []
    total = 0
    chunk_size = 256 * 1024
    while True:
        chunk = await upload.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ImageTooLargeError("La imagen supera el límite de 10 MB")
        chunks.append(chunk)
    if total == 0:
        raise InvalidImageError("El archivo de imagen está vacío")
    return b"".join(chunks)


def process_and_save_image(
    raw_bytes: bytes,
    *,
    uploads_dir: Path,
    puesto_id: str,
    file_stem: str | None = None,
) -> tuple[Image.Image, int, int, str]:
    """Decode image, apply EXIF transpose, resize max side <= 1280px, and save JPEG."""
    uploads_dir.mkdir(parents=True, exist_ok=True)
    try:
        with Image.open(BytesIO(raw_bytes)) as img:
            img.verify()
        with Image.open(BytesIO(raw_bytes)) as img2:
            transposed = ImageOps.exif_transpose(img2)
            rgb = transposed.convert("RGB")
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise InvalidImageError("Archivo de imagen inválido o corrupto") from exc

    width, height = rgb.size
    max_dim = max(width, height)
    if max_dim > MAX_SIDE_PX:
        scale = MAX_SIDE_PX / float(max_dim)
        new_w = max(1, int(round(width * scale)))
        new_h = max(1, int(round(height * scale)))
        rgb = rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)
        width, height = rgb.size

    stem = file_stem or puesto_id
    filename = f"{stem}.jpg"
    out_path = uploads_dir / filename
    rgb.save(out_path, format="JPEG", quality=85, optimize=True)
    return rgb, width, height, filename
