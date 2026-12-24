"""Application configuration loaded from environment variables."""

from __future__ import annotations

from functools import lru_cache
from urllib.parse import parse_qsl, urlencode

from pydantic import Field, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_JWT_SECRET_WARNING = (
    "JWT_SECRET_KEY is not set; using an ephemeral development secret. "
    "Tokens will not survive a restart. Set JWT_SECRET_KEY in production."
)

# public OpenAI-compatible endpoint — never a secret; override with LLM_BASE_URL
# to target any other OpenAI-compatible server (local or self-hosted).
DEFAULT_LLM_BASE_URL = "https://api.openai.com/v1"


def _strip_paste_artifacts(value: str, *, var_prefix: str = "") -> str:
    """Remove accidental quotes, whitespace or ``VAR=`` prefixes from dashboard copies."""
    cleaned = (value or "").strip()
    for _ in range(2):
        if var_prefix and cleaned[: len(var_prefix)].upper() == var_prefix:
            cleaned = cleaned.split("=", 1)[1].strip()
        if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {'"', "'"}:
            cleaned = cleaned[1:-1].strip()
    return cleaned


class Settings(BaseSettings):
    """Environment-driven settings.

    Every field can be overridden through an environment variable of the same
    name (case-insensitive) or a local ``.env`` file. Real secrets are never
    committed to git — see ``.env.example`` for the variable list.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # runtime
    app_env: str = "development"
    debug: bool = False
    project_name: str = "SecureRAG API"
    api_v1_prefix: str = "/api/v1"
    log_level: str = "INFO"

    # database / cache
    database_url: str = "postgresql+asyncpg://securerag:securerag@localhost:5432/securerag"
    redis_url: str = ""

    # authentication
    jwt_secret_key: str = Field(default="", repr=False)
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = Field(default=30, ge=1)
    refresh_token_expire_days: int = Field(default=14, ge=1)
    password_reset_token_expire_minutes: int = Field(default=30, ge=5, le=1440)
    # Optional SMTP for password-reset email delivery (free; user provides server).
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: str = Field(default="", repr=False)
    smtp_from: str = ""
    smtp_use_tls: bool = True

    # cookies
    cookie_secure: bool = False
    cookie_samesite: str = "lax"
    frontend_url: str = ""
    # OAuth (optional; leave blank to disable)
    google_client_id: str = ""
    google_client_secret: str = Field(default="", repr=False)
    google_redirect_uri: str = ""
    github_client_id: str = ""
    github_client_secret: str = Field(default="", repr=False)
    github_redirect_uri: str = ""

    # cors
    cors_origins: str = "http://localhost:3000"

    # rag providers (modular)
    qdrant_url: str = ""
    qdrant_api_key: str = Field(default="", repr=False)
    qdrant_collection: str = "securerag"
    qdrant_timeout_seconds: float = Field(default=15.0, ge=1, le=120)
    embedding_provider: str = "hashing"
    embedding_model: str = ""
    embedding_dim: int = Field(default=384, ge=8, le=8192)
    embedding_cache_dir: str = ""
    chunk_size: int = Field(default=800, ge=100)
    chunk_overlap: int = Field(default=120, ge=0)
    storage_dir: str = "data/uploads"
    storage_provider: str = "local"
    storage_bucket: str = ""
    storage_endpoint_url: str = ""
    storage_region: str = ""
    storage_access_key_id: str = Field(default="", repr=False)
    storage_secret_access_key: str = Field(default="", repr=False)
    storage_timeout_seconds: float = Field(default=30.0, ge=1, le=300)
    ingestion_timeout_seconds: float = Field(default=90.0, ge=5, le=600)
    max_upload_bytes: int = Field(default=10 * 1024 * 1024, ge=1024)
    llm_provider: str = ""
    llm_api_key: str = Field(default="", repr=False)
    llm_model: str = ""
    llm_base_url: str = DEFAULT_LLM_BASE_URL
    llm_timeout_seconds: float = Field(default=30.0, ge=1, le=300)

    # reranker
    reranker_provider: str = "heuristic"
    reranker_model: str = ""
    reranker_top_k: int = Field(default=5, ge=1)
    reranker_max_candidates: int = Field(default=40, ge=1)

    # retrieval mode (server-side only — never accepted from clients)
    retrieval_mode: str = "vector"

    # KBPDE — Knowledge Base Poisoning Detection and Defense Engine
    kbpde_enabled: bool = True
    kbpde_medium_risk_threshold: int = Field(default=20, ge=1, le=99)
    kbpde_high_risk_threshold: int = Field(default=50, ge=1, le=99)
    kbpde_critical_risk_threshold: int = Field(default=80, ge=1, le=100)
    kbpde_near_duplicate_similarity: float = Field(default=0.85, ge=0.5, le=0.999)
    kbpde_burst_upload_threshold: int = Field(default=6, ge=2, le=100)

    # CLEVE — Claim-Level Evidence Verification Engine
    cleve_enabled: bool = True
    cleve_max_regenerations: int = Field(default=1, ge=0, le=3)
    cleve_support_threshold: float = Field(default=0.65, ge=0.1, le=0.95)

    # DDVE — Distributed Data Deletion Verification Engine
    ddve_enabled: bool = True
    ddve_max_retries: int = Field(default=5, ge=1, le=20)

    # CTILD — Cross-Tenant Information Leakage Detection and Prevention
    ctild_enabled: bool = True
    ctild_alert_threshold: int = Field(default=3, ge=2, le=50)
    ctild_alert_window_minutes: int = Field(default=15, ge=1, le=1440)
    platform_admin_emails: str = ""

    # rate limiting
    rate_limit_login_attempts: int = Field(default=5, ge=1)
    rate_limit_login_window_seconds: int = Field(default=60, ge=1)

    @model_validator(mode="after")
    def _validate_chunking(self) -> Settings:
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("CHUNK_OVERLAP must be smaller than CHUNK_SIZE")
        return self

    @model_validator(mode="after")
    def _validate_reranker(self) -> Settings:
        if self.reranker_top_k > self.reranker_max_candidates:
            raise ValueError("RERANKER_TOP_K must not exceed RERANKER_MAX_CANDIDATES")
        return self

    @model_validator(mode="after")
    def _validate_production_hardening(self) -> Settings:
        if not self.is_production:
            return self
        if self.debug:
            raise ValueError("DEBUG must be false when APP_ENV=production")
        if "*" in self.cors_origins_list:
            raise ValueError(
                "CORS_ORIGINS must not contain '*' when APP_ENV=production "
                "(credentialed requests require explicit origins)"
            )
        return self

    @field_validator("database_url")
    @classmethod
    def _normalize_database_url(cls, value: str) -> str:
        """Accept the URL shapes copied from Render / Neon dashboards.

        Dashboards hand out ``postgresql://…?sslmode=require`` (and users
        sometimes paste the whole ``DATABASE_URL=…`` line, quotes included).
        SQLAlchemy's asyncpg driver expects ``postgresql+asyncpg://`` and an
        ``ssl`` query parameter, so normalise those here.  The error message
        never includes the value.
        """
        url = (value or "").strip()
        # Accept both ``DATABASE_URL="…"`` and ``"DATABASE_URL=…"`` paste shapes.
        for _ in range(2):
            if url[:13].lower() == "database_url=":
                url = url.split("=", 1)[1].strip()
            if len(url) >= 2 and url[0] == url[-1] and url[0] in {'"', "'"}:
                url = url[1:-1].strip()
        if not url:
            raise ValueError(
                "DATABASE_URL is empty; set it to a PostgreSQL connection URL"
            )
        if url.startswith("postgres://"):
            url = "postgresql+asyncpg://" + url[len("postgres://") :]
        elif url.startswith("postgresql://"):
            url = "postgresql+asyncpg://" + url[len("postgresql://") :]
        if url.startswith("postgresql+asyncpg://"):
            base, _, query = url.partition("?")
            params: dict[str, str] = {}
            for key, query_value in parse_qsl(query, keep_blank_values=True):
                lowered = key.lower()
                if lowered == "channel_binding":
                    continue
                params["ssl" if lowered == "sslmode" else key] = query_value
            # Neon's pooled endpoint is PgBouncer in transaction mode, which
            # cannot reuse asyncpg's server-side prepared statements.
            if "-pooler" in base.rsplit("@", 1)[-1] and (
                "prepared_statement_cache_size" not in params
            ):
                params["prepared_statement_cache_size"] = "0"
            url = base + (("?" + urlencode(params)) if params else "")
        return url

    @field_validator("embedding_provider")
    @classmethod
    def _normalize_embedding_provider(cls, value: str) -> str:
        normalized = (value or "").strip().lower()
        if not normalized:
            raise ValueError("EMBEDDING_PROVIDER must not be empty")
        return normalized

    @field_validator("embedding_model", "embedding_cache_dir")
    @classmethod
    def _strip_embedding_option(cls, value: str) -> str:
        return (value or "").strip()

    @field_validator("cookie_samesite")
    @classmethod
    def _validate_samesite(cls, value: str) -> str:
        normalized = value.lower()
        if normalized not in {"lax", "strict", "none"}:
            raise ValueError("cookie_samesite must be lax, strict or none")
        return normalized

    @field_validator("retrieval_mode")
    @classmethod
    def _validate_retrieval_mode(cls, value: str) -> str:
        normalized = (value or "").strip().lower()
        if normalized not in {"vector", "hybrid"}:
            raise ValueError("RETRIEVAL_MODE must be vector or hybrid")
        return normalized

    @field_validator("storage_provider")
    @classmethod
    def _validate_storage_provider(cls, value: str) -> str:
        normalized = (value or "").strip().lower()
        if normalized not in {"local", "s3"}:
            raise ValueError("STORAGE_PROVIDER must be local or s3")
        return normalized

    @field_validator("qdrant_url")
    @classmethod
    def _normalize_qdrant_url(cls, value: str) -> str:
        url = _strip_paste_artifacts(value, var_prefix="QDRANT_URL=").rstrip("/")
        if not url or url == ":memory:":
            return url
        if "://" not in url:
            url = f"https://{url}"
        return url

    @field_validator("qdrant_api_key")
    @classmethod
    def _normalize_qdrant_api_key(cls, value: str) -> str:
        return _strip_paste_artifacts(value, var_prefix="QDRANT_API_KEY=")

    @field_validator("qdrant_collection")
    @classmethod
    def _normalize_qdrant_collection(cls, value: str) -> str:
        return _strip_paste_artifacts(value) or "securerag"

    @field_validator("llm_api_key")
    @classmethod
    def _normalize_llm_api_key(cls, value: str) -> str:
        return _strip_paste_artifacts(value, var_prefix="LLM_API_KEY=")

    @field_validator("llm_model")
    @classmethod
    def _normalize_llm_model(cls, value: str) -> str:
        return _strip_paste_artifacts(value, var_prefix="LLM_MODEL=")

    @field_validator("llm_base_url")
    @classmethod
    def _normalize_llm_base_url(cls, value: str) -> str:
        return _strip_paste_artifacts(value, var_prefix="LLM_BASE_URL=").rstrip("/")

    @field_validator(
        "storage_bucket",
        "storage_endpoint_url",
        "storage_region",
        "storage_access_key_id",
        "storage_secret_access_key",
    )
    @classmethod
    def _strip_storage_option(cls, value: str, info: ValidationInfo) -> str:
        prefix = f"{info.field_name.upper()}=" if info.field_name else ""
        cleaned = _strip_paste_artifacts(value, var_prefix=prefix)
        if info.field_name == "storage_endpoint_url":
            return cleaned.rstrip("/")
        return cleaned

    @property
    def cors_origins_list(self) -> list[str]:
        """Parse the comma-separated CORS_ORIGINS value."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def platform_admin_email_set(self) -> set[str]:
        """Return normalized platform-admin emails allowed cross-tenant telemetry access."""
        return {
            item.strip().lower()
            for item in self.platform_admin_emails.split(",")
            if item.strip()
        }

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() in {"production", "prod"}

    @property
    def uses_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings instance (env is read once)."""
    return Settings()
