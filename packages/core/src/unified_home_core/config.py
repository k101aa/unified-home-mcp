from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class ServiceSettings(BaseSettings):
    """Base for per-service settings loaded from the environment or a .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @staticmethod
    def httpx_verify(verify_ssl: bool, ca_bundle: str) -> bool | str:
        """Return the value httpx expects for its ``verify`` argument.

        A non-empty CA bundle path takes precedence over the boolean toggle.
        """
        return ca_bundle or verify_ssl
