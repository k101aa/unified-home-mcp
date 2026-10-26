"""MCP server for Firefly III."""

from .client import FireflyClient
from .tools import register

__all__ = ["FireflyClient", "register"]
