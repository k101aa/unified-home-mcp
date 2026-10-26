from fastmcp import FastMCP

from .client import GrocyClient
from .tools import register

mcp = FastMCP("mcp-grocy")
register(mcp, GrocyClient())


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
