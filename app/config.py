"""Configuration loaded from environment variables (and optional local .env)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def read_dotenv_values(env_path: Path | None = None) -> dict[str, str]:
    """Read key=value pairs from a .env file without mutating os.environ."""
    target = env_path or (BASE_DIR / ".env")
    if not target.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            values[key] = val
    return values


def _load_dotenv_if_present(env_path: Path) -> None:
    """Load key=value pairs from .env without overriding existing environment vars."""
    for key, val in read_dotenv_values(env_path).items():
        if key not in os.environ:
            os.environ[key] = val


def is_placeholder_secret(value: str) -> bool:
    """Return True when a credential is empty or still uses the .env.example placeholder."""
    cleaned = (value or "").strip()
    if not cleaned:
        return True
    lowered = cleaned.lower()
    return (
        "xxxxxxxx" in lowered
        or "reemplaza_con_" in lowered
        or lowered in ("pey_test_", "whsec_")
    )


@dataclass(frozen=True)
class Settings:
    """Immutable runtime settings for Fiao."""

    pey_api_key: str
    pey_webhook_secret: str
    pey_base_url: str
    demo_mode: bool
    cobro_expiration_seconds: int
    data_dir: Path
    db_path: Path
    uploads_dir: Path
    cv_model_path: Path
    max_upload_bytes: int = 10 * 1024 * 1024

    @property
    def has_valid_pey_key(self) -> bool:
        return not is_placeholder_secret(self.pey_api_key)

    @property
    def has_valid_webhook_secret(self) -> bool:
        return not is_placeholder_secret(self.pey_webhook_secret)


def load_settings() -> Settings:
    """Build Settings from environment variables."""
    _load_dotenv_if_present(BASE_DIR / ".env")

    data_dir = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data"))).resolve()
    expiration = max(360, int(os.getenv("COBRO_EXPIRATION_SECONDS", "600")))
    raw_model = os.getenv("CV_MODEL_PATH", "models/yolo-seg.onnx").strip() or "models/yolo-seg.onnx"
    model_path = Path(raw_model)
    if not model_path.is_absolute():
        model_path = (BASE_DIR / model_path).resolve()

    raw_api_key = os.getenv("PEY_API_KEY", "").strip()
    raw_webhook_secret = os.getenv("PEY_WEBHOOK_SECRET", "").strip()

    return Settings(
        pey_api_key="" if is_placeholder_secret(raw_api_key) else raw_api_key,
        pey_webhook_secret="" if is_placeholder_secret(raw_webhook_secret) else raw_webhook_secret,
        pey_base_url=os.getenv("PEY_BASE_URL", "https://api.pey.mx").strip().rstrip("/"),
        demo_mode=os.getenv("DEMO_MODE", "true").strip().lower() in ("1", "true", "yes", "on"),
        cobro_expiration_seconds=expiration,
        data_dir=data_dir,
        db_path=data_dir / "fiao.db",
        uploads_dir=data_dir / "uploads",
        cv_model_path=model_path,
    )
