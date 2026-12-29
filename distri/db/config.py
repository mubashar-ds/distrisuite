"""Role-specific PostgreSQL settings with deferred password loading."""

from pathlib import Path
from typing import Literal
from unicodedata import category

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


def _read_password(path: Path) -> str:
    try:
        password = path.read_bytes().decode("utf-8")
    except (OSError, ValueError):
        raise ValueError("Cannot read the database password file.") from None

    # Remove one line ending without normalizing embedded or lone carriage returns.
    ending = "\r\n" if password.endswith("\r\n") else "\n"
    password = password.removesuffix(ending)
    if not password.strip() or any(char in password for char in "\r\n\x00\ufeff"):
        raise ValueError("Invalid database password file contents.")
    return password


class _DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        frozen=True, hide_input_in_errors=True, env_file=None
    )

    host: str = "127.0.0.1"
    port: int = Field(default=5433, strict=True, ge=1, le=65535)
    name: str = "distrisuite"
    user: str
    password_file: Path = Field(repr=False)
    connect_timeout: int = Field(default=5, strict=True, ge=1, le=60)

    @field_validator("host", "name")
    @classmethod
    def validate_connection_field(cls, value: str) -> str:
        if (
            not value
            or value != value.strip()
            or any(category(char) == "Cc" for char in value)
            or "://" in value
            or "=" in value
        ):
            raise ValueError("Expected a plain host or database name.")
        return value

    @field_validator("port", "connect_timeout", mode="before")
    @classmethod
    def parse_integer(cls, value: object) -> object:
        return int(value) if isinstance(value, str) and value.isdecimal() else value

    @field_validator("password_file", mode="before")
    @classmethod
    def require_path(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            raise ValueError("A password file path is required.")
        return value

    def build_url(self) -> URL:
        """Read the password and return a URL that holds it in memory."""
        return URL.create(
            "postgresql+psycopg",
            username=self.user,
            password=_read_password(self.password_file),
            host=self.host,
            port=self.port,
            database=self.name,
            query={
                "connect_timeout": str(self.connect_timeout),
                "require_auth": "scram-sha-256",
            },
        )


class DatabaseSettings(_DatabaseSettings):
    model_config = SettingsConfigDict(env_prefix="DISTRI_DB_")
    user: Literal["distrisuite_app"]


class MigrationDatabaseSettings(_DatabaseSettings):
    model_config = SettingsConfigDict(env_prefix="DISTRI_MIGRATION_DB_")
    user: Literal["distrisuite_migrator"]
