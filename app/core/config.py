"""Application settings, loaded from environment variables and `.env`."""

from functools import lru_cache
from pathlib import Path
from typing import Literal
import os

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=os.getenv("ENV_FILE", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Application
    APP_NAME: str = "Visual Knowledge Workspace API"
    ENVIRONMENT: Literal["development", "test", "production"] = "development"

    # CORS: origins allowed to call the API from a browser (Vite dev server by default).
    CORS_ORIGINS: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])

    # Database
    DATABASE_HOST: str = "localhost"
    DATABASE_PORT: int = 5432
    DATABASE_NAME: str
    DATABASE_USER: str
    DATABASE_PASSWORD: SecretStr
    DATABASE_ECHO: bool = False
    DATABASE_POOL_SIZE: int = Field(default=5, ge=1)  # per worker process
    DATABASE_MAX_OVERFLOW: int = Field(default=10, ge=0)

    # Logging: JSON lines in production, readable text otherwise (unless set).
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    LOG_FORMAT: Literal["json", "text"] | None = None
    ACCESS_LOG: bool = True

    # API docs (/api/<version>/docs, /redoc, /openapi.json): off in production unless enabled.
    EXPOSE_DOCS: bool | None = None

    # Brute-force protection (counted in the database, so it holds across workers).
    LOGIN_FAILURE_WINDOW_MINUTES: int = Field(default=15, gt=0)
    LOGIN_MAX_FAILURES_PER_EMAIL: int = Field(default=5, gt=0)
    LOGIN_MAX_FAILURES_PER_IP: int = Field(default=20, gt=0)
    REGISTER_MAX_PER_IP_PER_HOUR: int = Field(default=100, gt=0)
    # New accounts start with the "Getting started" guide workspace.
    SAMPLE_DATA_ON_REGISTER: bool = True

    # Authentication (JWT, HS256). Access and refresh tokens use different secrets.
    JWT_ACCESS_SECRET: SecretStr = Field(min_length=32)
    JWT_REFRESH_SECRET: SecretStr = Field(min_length=32)
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=15, gt=0)
    REFRESH_TOKEN_EXPIRE_DAYS: int = Field(default=7, gt=0)

    # Uploads (local storage provider; the directory is created on first use)
    UPLOAD_DIR: Path = Path("upload")
    MAX_UPLOAD_BYTES: int = Field(default=25 * 1024 * 1024, gt=0)

    # Email. "console" logs messages (development, tests); "smtp" sends them.
    EMAIL_BACKEND: Literal["console", "smtp"] = "console"
    SMTP_HOST: str = ""
    SMTP_PORT: int = Field(default=587, gt=0, lt=65536)
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: SecretStr = SecretStr("")
    SMTP_SECURITY: Literal["starttls", "ssl", "none"] = "starttls"
    SMTP_TIMEOUT_SECONDS: float = Field(default=30, gt=0)
    EMAIL_FROM: str = ""  # e.g. "Lattice <invites@example.com>"
    # Each worker retries unsent emails in the background (off in tests).
    EMAIL_OUTBOX_WORKER: bool = True
    # The web app's address, used for links in emails (…/invite/<token>).
    FRONTEND_URL: str = "http://localhost:5173"

    # Email confirmation at sign-up
    EMAIL_CODE_EXPIRE_MINUTES: int = Field(default=15, gt=0)
    # A sign-up waiting for its code is kept this long after the last sign-up or resend.
    PENDING_SIGNUP_HOURS: int = Field(default=24, gt=0)

    # Workspace invites
    INVITE_EXPIRE_DAYS: int = Field(default=7, gt=0)
    INVITES_PER_DAY: int = Field(default=20, gt=0)  # per inviting user

    # Live updates (WebSocket). Each worker runs a hub with one LISTEN
    # connection (off in tests that don't use sockets).
    LIVE_HUB: bool = True
    LIVE_EVENT_RETENTION_HOURS: int = Field(default=24, gt=0)

    @model_validator(mode="after")
    def _secrets_differ(self) -> "Settings":
        if (
            self.JWT_ACCESS_SECRET.get_secret_value()
            == self.JWT_REFRESH_SECRET.get_secret_value()
        ):
            raise ValueError(
                "JWT_ACCESS_SECRET and JWT_REFRESH_SECRET must be different"
            )
        return self

    @model_validator(mode="after")
    def _production_safety(self) -> "Settings":
        if self.ENVIRONMENT != "production":
            return self
        problems = []
        if not self.UPLOAD_DIR.is_absolute():
            problems.append("UPLOAD_DIR must be an absolute path")
        if "*" in self.CORS_ORIGINS:
            problems.append("CORS_ORIGINS must list origins explicitly (no '*')")
        if self.DATABASE_ECHO:
            problems.append(
                "DATABASE_ECHO must be off (it logs every statement and its parameters)"
            )
        if self.EMAIL_BACKEND != "smtp" or not self.SMTP_HOST or not self.EMAIL_FROM:
            problems.append(
                "EMAIL_BACKEND must be smtp, with SMTP_HOST and EMAIL_FROM set"
            )
        if not self.FRONTEND_URL.startswith("https://"):
            problems.append("FRONTEND_URL must be an https:// address")
        if problems:
            raise ValueError("Unsafe production settings: " + "; ".join(problems))
        return self

    def database_url(self, database: str | None = None) -> URL:
        """SQLAlchemy URL for the configured server; `database` overrides the DB name."""
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.DATABASE_USER,
            password=self.DATABASE_PASSWORD.get_secret_value(),
            host=self.DATABASE_HOST,
            port=self.DATABASE_PORT,
            database=database or self.DATABASE_NAME,
        )

    @property
    def max_request_bytes(self) -> int:
        """Largest request body accepted: one upload plus room for multipart framing and fields."""
        return self.MAX_UPLOAD_BYTES + 1024 * 1024

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT == "production"

    @property
    def log_format(self) -> Literal["json", "text"]:
        return self.LOG_FORMAT or ("json" if self.is_production else "text")

    @property
    def docs_enabled(self) -> bool:
        return (
            self.EXPOSE_DOCS if self.EXPOSE_DOCS is not None else not self.is_production
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # required fields come from the environment


settings = get_settings()
