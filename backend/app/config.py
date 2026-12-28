"""Application configuration.

All settings are read from environment variables prefixed with ``MEDNEXUS_`` (or a
``.env`` file in the backend directory). Paths default to locations relative to the
project so nothing machine-specific is hard-coded.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = BACKEND_DIR.parent
VAR_DIR = PROJECT_DIR / "var"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MEDNEXUS_",
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Databases -----------------------------------------------------------
    # The supplied hospital database. Opened read-only; never written.
    original_db: Path | None = None
    # Working copy derived from the original. Query execution is read-only; only the
    # controlled import workflow writes here (after taking a backup).
    working_db: Path = VAR_DIR / "hospital_working.sqlite"
    # Application database: users, sessions, history, audit trail, import jobs.
    app_db: Path = VAR_DIR / "mednexus_app.sqlite"
    backup_dir: Path = VAR_DIR / "backups"
    upload_dir: Path = VAR_DIR / "uploads"

    # --- Security ------------------------------------------------------------
    session_hours: int = 8
    cookie_secure: bool = False  # set true when served over HTTPS
    cookie_name: str = "mednexus_session"
    # "open": public sign-up creates an active ANALYST account.
    # "approval": public sign-up creates an inactive account an ADMIN must activate.
    # "disabled": public sign-up is turned off.
    # Default "disabled": the Super Admin creates every staff account. Patient portal sign-ups are
    # separate (/register-patient) and always wait for Super Admin identity verification.
    registration_mode: str = "disabled"
    login_max_failures: int = 5
    login_lockout_minutes: int = 5
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    # Interactive API docs (/docs, /redoc, /openapi.json). Turn off on a public deployment.
    api_docs: bool = True
    # Give each doctor account a few existing synthetic patients at startup (idempotent; demo data).
    demo_assignments: bool = True
    # AI Clinical Assistance (doctor-only suggestions from the central Ollama model).
    clinical_assist_max_tokens: int = 1100

    # --- Query execution ------------------------------------------------------
    query_timeout_seconds: float = 8.0
    max_result_rows: int = 1000
    max_question_length: int = 500
    # Relative dates in questions ("today", "last month") are resolved in this timezone.
    timezone: str = "Asia/Kolkata"
    # Queries slower than this are logged as slow (and flagged in the audit details).
    slow_query_ms: int = 1500

    # --- Natural language model --------------------------------------------------
    # "hybrid": deterministic rule engine when it fully covers the question, else local model,
    #           else low-confidence rules. "auto": local model first, rules fallback.
    # "llm": model only. "rules": rule engine only (model disabled).
    nl_engine: str = "hybrid"
    # Central hospital AI server. Ollama + Qwen run on ONE server on the private network; every user
    # reaches it only through this backend, so no browser or workstation needs Ollama installed.
    # Set to that server's private address, e.g. http://10.0.5.20:11434 (never a public endpoint).
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5:3b"
    ollama_timeout_seconds: float = 90.0
    # Optional bearer token, for a reverse proxy in front of the central Ollama server.
    ollama_api_key: str | None = None
    # Requests sent to the central model at the same time (others wait their turn, up to the timeout).
    ollama_max_concurrency: int = 2
    # Seconds a request waits for a free model slot before it is answered by the rule engine instead.
    ollama_queue_timeout_seconds: float = 30.0
    # Retries while the model is still loading on the central server (HTTP 503 / "loading").
    ollama_load_retries: int = 3
    # How long the central server keeps the model in memory between requests.
    ollama_keep_alive: str = "30m"
    # Refuse an Ollama URL on a public address (the API must stay on the private network).
    ollama_require_private: bool = True
    # Ask the model for a structured JSON plan (intent, tables, filters, ordering, sql) instead of bare SQL.
    llm_structured_output: bool = True
    # Limits on generated/edited SQL (defence against runaway queries).
    max_sql_joins: int = 8
    max_sql_subqueries: int = 6
    max_sql_set_operations: int = 4

    # --- Uploads -----------------------------------------------------------------
    max_upload_mb: int = 20
    max_import_rows: int = 50000
    # Every other request body (JSON) is refused above this size, before parsing and before sign-in.
    max_request_body_kb: int = 1024

    # --- Employee invitations & email ----------------------------------------------
    hospital_name: str = "MEDNEXUS Hospital"
    # Base URL employees open; invitation links are <public_base_url>/invite#token=...
    # (the token travels in the URL fragment so it never appears in server access logs).
    public_base_url: str = "http://127.0.0.1:8010"
    invitation_expiry_hours: int = 48
    # "dev": emails are written to outbox_dir and NOT sent; the admin sees the link, clearly
    # labelled as not delivered. "smtp": sent through the SMTP server below.
    email_mode: str = "dev"
    outbox_dir: Path = VAR_DIR / "outbox"
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from: str | None = None
    smtp_starttls: bool = True
    smtp_ssl: bool = False
    smtp_timeout_seconds: float = 15.0

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
