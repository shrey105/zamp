from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


BACKEND_DIR = Path(__file__).resolve().parents[1]
REPOSITORY_DIR = BACKEND_DIR.parent


def _load_local_env() -> None:
    env_path = BACKEND_DIR / ".env"
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


_load_local_env()


def _path_setting(name: str, default: str) -> Path:
    path = Path(os.getenv(name, default)).expanduser()
    return path if path.is_absolute() else REPOSITORY_DIR / path


@dataclass(frozen=True)
class Settings:
    mock_mode: bool
    gemini_review_enabled: bool
    gemini_api_key: str
    gemini_model: str
    database_path: Path
    upload_dir: Path
    max_upload_bytes: int
    max_pdf_pages: int
    max_image_pixels: int
    public_app_url: str = "http://localhost:5173"
    email_delivery: str = "outbox"
    check_contact_domain: bool = True
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    operations_email: str = ""
    reviewer_password: str = ""
    reviewer_cookie_secure: bool = False
    reviewer_demo_mode: bool = False
    onboarding_demo_mode: bool = False
    allow_duplicate_demo_submissions: bool = False

    @classmethod
    def from_env(cls) -> Settings:
        try:
            smtp_port = int(os.getenv("SMTP_PORT", "587"))
        except ValueError:
            smtp_port = 0  # Report a configuration error in the outbox, not at startup.
        return cls(
            mock_mode=os.getenv("MOCK_MODE", "true").strip().lower() in {"1", "true", "yes", "on"},
            gemini_review_enabled=os.getenv("ENABLE_GEMINI_REVIEW", "true").strip().lower() in {"1", "true", "yes", "on"},
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-flash-latest").strip(),
            database_path=_path_setting("DATABASE_PATH", "backend/data/onboarding.sqlite3"),
            upload_dir=_path_setting("UPLOAD_DIR", "backend/uploads"),
            max_upload_bytes=max(1, int(os.getenv("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))),
            max_pdf_pages=max(1, int(os.getenv("MAX_PDF_PAGES", "100"))),
            max_image_pixels=max(1, int(os.getenv("MAX_IMAGE_PIXELS", "20000000"))),
            public_app_url=(os.getenv("PUBLIC_APP_URL") or os.getenv("RENDER_EXTERNAL_URL") or "http://localhost:5173").strip().rstrip("/"),
            email_delivery="outbox" if os.getenv("SUPABASE_DEPLOYMENT", "").lower() == "true" else os.getenv("EMAIL_DELIVERY", "outbox").strip().lower(),
            smtp_host=os.getenv("SMTP_HOST", "").strip(),
            smtp_port=smtp_port,
            smtp_username=os.getenv("SMTP_USERNAME", ""),
            smtp_password=os.getenv("SMTP_PASSWORD", ""),
            smtp_from=os.getenv("SMTP_FROM", "").strip() or os.getenv("SMTP_USERNAME", "").strip(),
            operations_email=os.getenv("OPERATIONS_EMAIL", "").strip(),
            allow_duplicate_demo_submissions=os.getenv("ALLOW_DUPLICATE_DEMO_SUBMISSIONS", "").strip().lower() == "true",
            onboarding_demo_mode=os.getenv("ONBOARDING_DEMO_MODE", "").strip().lower() == "true",
            reviewer_demo_mode=os.getenv("REVIEWER_DEMO_MODE", "").strip().lower() == "true",
            reviewer_password=os.getenv("REVIEWER_PASSWORD", "").strip(),
            reviewer_cookie_secure=os.getenv("REVIEWER_COOKIE_SECURE", "false").lower() in {"true", "1", "yes"},
        )
