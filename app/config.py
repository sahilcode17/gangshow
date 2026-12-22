"""All configuration comes from environment variables (optionally loaded from .env)."""
from __future__ import annotations

import os
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except Exception:  # pragma: no cover
    pass

TZ_NAME = "Asia/Kolkata"
BASE_DIR = Path(__file__).resolve().parent


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


class Settings:
    def __init__(self) -> None:
        self.reload()

    def reload(self) -> None:
        e = os.environ.get
        url = e("DATABASE_URL", "sqlite:///./gangshow.db")
        # Hosts like Render/Heroku hand out postgres:// URLs; SQLAlchemy wants a dialect name.
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                url = "postgresql+psycopg2://" + url[len(prefix):]
        self.database_url: str = url
        self.secret_key: str = e("SECRET_KEY", "dev-secret-change-me")
        self.base_url: str = (e("BASE_URL") or e("RENDER_EXTERNAL_URL") or "http://localhost:8000").rstrip("/")
        self.admin_email: str = e("ADMIN_EMAIL", "admin@example.com").lower()
        # bcrypt hash. Default is the hash of "admin" (dev only!).
        self.admin_password_hash: str = e(
            "ADMIN_PASSWORD_HASH",
            "$2b$12$Ce4nhQify9vkWJoJPh1oQOn3R5BehoS4T2bpm6jLH2n4gYEKgdsiu",
        )
        # Alternative for hosts where generating a bcrypt hash is awkward: a plain password
        # in a secret env var, hashed once at startup.
        plain = e("ADMIN_PASSWORD")
        if plain:
            import bcrypt

            self.admin_password_hash = bcrypt.hashpw(plain.encode(), bcrypt.gensalt()).decode()
        self.cookie_secure: bool = _bool("COOKIE_SECURE", False)

        # LLM
        self.llm_mode: str = e("LLM_MODE", "anthropic")  # anthropic | groq | fake
        groq = self.llm_mode == "groq"
        self.llm_model: str = e("LLM_MODEL") or ("openai/gpt-oss-120b" if groq else "claude-sonnet-5-5")
        self.llm_effort: str = e("LLM_EFFORT", "medium")
        self.llm_max_tokens: int = int(e("LLM_MAX_TOKENS", "16000"))
        self.llm_fallbacks: bool = _bool("LLM_FALLBACKS", True)
        self.llm_cost_input_per_mtok: float = _float("LLM_COST_INPUT_PER_MTOK", 0.0 if groq else 2.0)
        self.llm_cost_output_per_mtok: float = _float("LLM_COST_OUTPUT_PER_MTOK", 0.0 if groq else 10.0)
        # Groq (OpenAI-compatible API). Free tier = $0 cost but rate-limited.
        self.groq_api_key: str = e("GROQ_API_KEY", "")
        self.groq_base_url: str = e("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
        self.groq_max_tokens: int = int(e("GROQ_MAX_TOKENS", "8192"))
        self.groq_reasoning_effort: str = e("GROQ_REASONING_EFFORT", "medium")  # gpt-oss models only

        # Storage
        self.storage_backend: str = e("STORAGE_BACKEND", "local")  # local | s3
        self.upload_dir: str = e("UPLOAD_DIR", str(BASE_DIR.parent / "uploads"))
        self.s3_bucket: str = e("S3_BUCKET", "")
        self.s3_endpoint_url: str | None = e("S3_ENDPOINT_URL") or None
        self.s3_region: str | None = e("S3_REGION") or None
        self.s3_access_key_id: str | None = e("S3_ACCESS_KEY_ID") or None
        self.s3_secret_access_key: str | None = e("S3_SECRET_ACCESS_KEY") or None

        # Behaviour
        self.scheduler_enabled: bool = _bool("SCHEDULER_ENABLED", True)
        self.prompt_open_hour: int = 17
        self.prompt_close: tuple[int, int] = (23, 30)
        self.generate_hour: int = 1
        self.publish_hour: int = 8
        self.dev_always_open: bool = _bool("DEV_ALWAYS_OPEN", False)
        self.season_length_days: int = int(e("SEASON_LENGTH_DAYS", "42"))
        self.max_group_size: int = int(e("MAX_GROUP_SIZE", "8"))


settings = Settings()
