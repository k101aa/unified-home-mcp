from __future__ import annotations

import os
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class StatementSettings(BaseSettings):
    """Where staging state and the PDF password live.

    The password is never a tool argument: tool arguments are echoed into the
    conversation and logs. It is read from a file, or failing that from the
    environment.
    """

    model_config = SettingsConfigDict(
        env_prefix="STATEMENTS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    data_dir: str = ""
    pdf_password_file: str = ""

    @property
    def root(self) -> Path:
        if self.data_dir:
            return Path(self.data_dir).expanduser()
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
        return Path(base) / "unified-home" / "statements"

    @property
    def db_path(self) -> Path:
        return self.root / "staging.db"

    def password(self) -> str | None:
        """The PDF password, from the configured file first, then the environment."""
        if self.pdf_password_file:
            candidate = Path(self.pdf_password_file).expanduser()
            if candidate.is_file():
                text = candidate.read_text(encoding="utf-8").strip()
                if text:
                    return text
        return os.environ.get("STATEMENTS_PDF_PASSWORD") or os.environ.get("PDF_PASSWORD")
