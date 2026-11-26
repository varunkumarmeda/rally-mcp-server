import asyncio
import logging
import os
import sys

# Ensure the project root is on sys.path so `rally_mcp` is importable
# whether you run `python main.py` or `python rally_mcp/main.py`
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import mcp.server.stdio

from rally_mcp.server import RallyServer

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


async def start_service() -> None:
    """Start and run the Rally MCP server."""
    try:
        server = RallyServer()
        initialization_options = server.create_initialization_options()
        logger.info("Starting Rally MCP server")

        async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
            await server.run(
                read_stream,
                write_stream,
                initialization_options,
            )
    except Exception as exc:
        logger.critical("Server failed: %s", exc, exc_info=True)
        raise
    finally:
        logger.info("Rally MCP server shutting down")


if __name__ == "__main__":
    asyncio.run(start_service())
