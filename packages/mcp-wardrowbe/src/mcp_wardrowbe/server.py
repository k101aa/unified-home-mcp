from fastmcp import FastMCP

from .client import WardrowbeClient
from .tools import register

mcp = FastMCP("mcp-wardrowbe")
register(mcp, WardrowbeClient())


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
