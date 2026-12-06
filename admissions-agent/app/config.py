"""Application configuration loaded from environment variables (100% zero-cost defaults)."""

from __future__ import annotations

from functools import lru_cache
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized settings for the Admissions Agent."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application & Institute identity
    APP_NAME: str = "Admissions Agent"
    APP_ENV: str = "development"
    DEBUG: bool = False
    INSTITUTE_NAME: str = "PakTech Skills Institute"
    ASSISTANT_NAME: str = "Aisha"
    INSTITUTE_TIMEZONE: str = "Asia/Karachi"
    INSTITUTE_SUPPORT_HOURS: str = "Mon-Sat, 9:00 AM - 6:00 PM PKT"
    INSTITUTE_EMERGENCY_CONTACT: str = "+92-300-0000000 / studentcare@paktech.edu.pk"

    # Database & Cache
    DATABASE_URL: str = "sqlite+aiosqlite:///./admissions_agent.db"
    REDIS_URL: str = "redis://localhost:6379/0"

    # Zero-cost LLM configuration (Gemini Free -> Groq Free -> Ollama Local -> Mock)
    LLM_PROVIDER: str = "gemini"
    LLM_FALLBACK_CHAIN: str = "gemini,groq,ollama"

    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"
    GEMINI_STRONG_MODEL: str = "gemini-3.5-flash-lite"
    GEMINI_BASE_URL: str = "https://generativelanguage.googleapis.com/v1beta/openai"

    GROQ_API_KEY: str = ""
    GROQ_MODEL: str = "openai/gpt-oss-120b"
    GROQ_STRONG_MODEL: str = "openai/gpt-oss-120b"
    GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"

    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "qwen2.5:7b"
    OLLAMA_STRONG_MODEL: str = "qwen2.5:14b"

    # Local zero-cost multilingual embeddings (384-dim)
    EMBEDDING_MODEL: str = "intfloat/multilingual-e5-small"
    EMBEDDING_DIM: int = 384

    # Free WhatsApp (Self-hosted WAHA Core)
    WAHA_URL: str = "http://localhost:3000"
    WAHA_API_KEY: str = ""
    WAHA_SESSION: str = "default"

    # Optional self-hosted Chatwoot CE
    CHATWOOT_URL: str = ""
    CHATWOOT_BOT_TOKEN: str = ""
    CHATWOOT_ACCOUNT_ID: int = 1
    WEBHOOK_SECRET: str = "dev-webhook-secret"

    # Free Email / OTP delivery (Gmail SMTP App Password)
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASS: str = ""
    SMTP_FROM: str = ""

    # Free Demo Meeting Links (Jitsi Meet)
    JITSI_BASE_URL: str = "https://meet.jit.si"

    # Admin Panel & Staff Inbox Authentication
    # Each role has its own password; counsellor/viewer accounts are disabled
    # until their password is set.
    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str = "changeme123"
    COUNSELLOR_USERNAME: str = "counsellor"
    COUNSELLOR_PASSWORD: str = ""
    VIEWER_USERNAME: str = "viewer"
    VIEWER_PASSWORD: str = ""
    ADMIN_SECRET_KEY: str = "dev-admin-secret-key-change-in-production"
    # Use X-Forwarded-Host/Proto from a reverse proxy (Codespaces, Cloudflare
    # Tunnel) so redirects point at the public URL instead of localhost.
    TRUST_FORWARDED_HEADERS: bool = True

    # Gateway, Reminders & Quotas
    DEBOUNCE_SECONDS: float = 3.0
    QUIET_HOURS_START: int = Field(default=22, ge=0, le=23)
    QUIET_HOURS_END: int = Field(default=8, ge=0, le=23)
    MAX_FOLLOWUPS_PER_CONTACT: int = 3
    DAILY_LLM_CALL_LIMIT: int = 1000
    RATE_LIMIT_PER_MINUTE: int = 20

    # OTP Verification Policy
    OTP_EXPIRY_MINUTES: int = 10
    OTP_MAX_ATTEMPTS: int = 5
    OTP_MAX_PER_HOUR: int = 3

    # Knowledge base inline budget
    FAQ_INLINE_TOKEN_BUDGET: int = 20000

    @property
    def llm_fallback_list(self) -> list[str]:
        """Ordered list of fallback LLM providers."""
        return [p.strip().lower() for p in self.LLM_FALLBACK_CHAIN.split(",") if p.strip()]

    @property
    def is_sqlite(self) -> bool:
        return self.DATABASE_URL.lower().startswith("sqlite")

    @property
    def is_postgres(self) -> bool:
        return self.DATABASE_URL.lower().startswith("postgresql")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()


settings = get_settings()
