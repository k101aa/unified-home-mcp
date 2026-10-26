from fastmcp import FastMCP

from .client import FireflyClient
from .tools import register

mcp = FastMCP("mcp-firefly")
register(mcp, FireflyClient())


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
