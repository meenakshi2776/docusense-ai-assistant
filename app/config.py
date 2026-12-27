"""Runtime configuration, read from environment variables (see .env.example)."""
from functools import lru_cache
from pathlib import Path

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    environment: str = "development"
    secret_key: str = "dev-only-secret-change-me"
    data_key: str = ""  # encrypts stored content; SECRET_KEY is used if empty
    base_url: str = ""
    render_external_url: str = ""  # set by Render
    database_url: str = f"sqlite:///{ROOT / 'docusense.db'}"
    default_timezone: str = "Asia/Kolkata"

    # Accounts
    allow_signup: bool = True
    allow_guest: bool = True
    guest_hours: int = 24
    guest_max_items: int = 20
    user_max_items: int = 500

    # Uploads
    max_upload_mb: int = 10
    max_files_per_upload: int = 10
    max_pdf_pages: int = 60
    max_ocr_pages: int = 10
    max_text_chars: int = 200_000

    # Scheduler. Turn off when an external scheduler runs `python -m app.jobs`.
    scheduler_enabled: bool = True
    scheduler_interval_seconds: int = 60
    jobs_token: str = ""

    # Email: "smtp", "brevo" or empty (disabled)
    email_provider: str = ""
    email_from: str = ""
    email_from_name: str = "DocuSense AI"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_tls: str = "starttls"  # starttls | ssl | none
    brevo_api_key: str = ""

    # Gmail OAuth
    google_client_id: str = ""
    google_client_secret: str = ""

    # WhatsApp Business Platform (Cloud API)
    whatsapp_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_template: str = ""
    whatsapp_template_language: str = "en"
    whatsapp_api_version: str = "v23.0"
    whatsapp_app_secret: str = ""
    whatsapp_verify_token: str = ""

    # Optional OpenAI-compatible LLM for phrasing answers
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""

    process_inline: bool = False  # tests: process imports synchronously

    @model_validator(mode="after")
    def _public_address(self):
        self.base_url = (self.base_url or self.render_external_url or "http://localhost:8000").rstrip("/")
        return self

    @field_validator("email_provider", "smtp_tls")
    @classmethod
    def _choice(cls, value: str) -> str:
        return value.strip().strip("\"'").lower()  # "Brevo" typed into a hosting dashboard should work

    @field_validator("email_from", "brevo_api_key")
    @classmethod
    def _trimmed(cls, value: str) -> str:
        return value.strip().strip("\"'")

    @field_validator("database_url")
    @classmethod
    def _driver(cls, value: str) -> str:
        # Hosts hand out postgres:// URLs; SQLAlchemy needs the psycopg 3 driver name.
        for prefix in ("postgres://", "postgresql://"):
            if value.startswith(prefix):
                return "postgresql+psycopg://" + value[len(prefix):]
        return value

    @property
    def data_secret(self) -> str:
        return self.data_key or self.secret_key

    @property
    def production(self) -> bool:
        return self.environment == "production"

    @property
    def email_ready(self) -> bool:
        if not self.email_from:
            return False
        if self.email_provider == "smtp":
            return bool(self.smtp_host)
        return self.email_provider == "brevo" and bool(self.brevo_api_key)

    @property
    def gmail_ready(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

    @property
    def whatsapp_ready(self) -> bool:
        return bool(self.whatsapp_token and self.whatsapp_phone_number_id and self.whatsapp_template)

    @property
    def llm_ready(self) -> bool:
        return bool(self.llm_base_url and self.llm_model)

    def check(self) -> None:
        if self.production and (self.secret_key.startswith("dev-only") or len(self.secret_key) < 32):
            raise RuntimeError("Set SECRET_KEY to a random value of at least 32 characters in production.")


@lru_cache
def get_settings() -> Settings:
    return Settings()
