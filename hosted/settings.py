"""Hosted limits. docs/hosted-demo.md records the measurements behind the defaults."""

from pathlib import Path
from tempfile import gettempdir
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # A failed check must not print the value it rejected.
    model_config = SettingsConfigDict(
        env_prefix="DISTRI_DEMO_", frozen=True, hide_input_in_errors=True
    )

    # Comma-separated public origins, for example https://demo.example.com
    origins: str = "http://127.0.0.1:8080"
    bind: str = "127.0.0.1"
    port: int = Field(default=8080, ge=1, le=65535)
    pg_bin: Path
    state_dir: Path = Path(gettempdir()) / "distrisuite-hosted"
    # Trust the last X-Forwarded-For entry. Enable only behind a managed ingress.
    trust_forwarded: bool = False
    # Shared with the public proxy, which then vouches for the visitor's address.
    proxy_key: SecretStr | None = None

    capacity: int = Field(default=4, ge=1, le=20)
    idle_seconds: int = Field(default=900, ge=1, le=3600)
    # Business tokens and the visitor promise share this one-hour ceiling.
    session_seconds: int = Field(default=3600, ge=1, le=3600)
    provision_seconds: int = Field(default=90, ge=1, le=300)
    min_free_mb: int = Field(default=300, ge=0)

    starts_per_client: int = Field(default=6, ge=1)
    starts_total: int = Field(default=40, ge=1)
    start_window_seconds: int = Field(default=600, ge=1)
    requests_per_second: float = Field(default=20, gt=0)
    request_burst: int = Field(default=120, ge=1)
    writes_per_workspace: int = Field(default=500, ge=1)

    @field_validator("origins")
    @classmethod
    def check_origins(cls, value):
        for origin in value.split(","):
            url = urlsplit(origin)
            loopback = url.hostname in ("127.0.0.1", "localhost")
            if (
                origin != f"{url.scheme}://{url.netloc}"
                or not url.hostname
                or url.username is not None
                or not (url.scheme == "https" or (url.scheme == "http" and loopback))
            ):
                raise ValueError(
                    "Use https origins, or http on loopback, without paths"
                )
        if len({urlsplit(o).scheme for o in value.split(",")}) != 1:
            raise ValueError("Do not mix http and https origins")
        return value

    @field_validator("proxy_key")
    @classmethod
    def check_proxy_key(cls, value):
        text = value.get_secret_value() if value else None
        if text is not None and not (
            32 <= len(text) <= 256 and all("!" <= char <= "~" for char in text)
        ):
            raise ValueError("Use 32 to 256 visible ASCII characters without spaces")
        return value

    @property
    def hosts(self) -> dict[str, str]:
        """Allowed Host header mapped to its exact browser origin."""
        return {urlsplit(o).netloc: o for o in self.origins.split(",")}

    @property
    def secure(self) -> bool:
        return self.origins.startswith("https://")
