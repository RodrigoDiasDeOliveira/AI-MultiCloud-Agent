from fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse

from ai_multicloud_agent.config.settings import settings
from ai_multicloud_agent.core.approval_middleware import MutationApprovalMiddleware
from ai_multicloud_agent.tools.registry import register_all_tools
from ai_multicloud_agent.utils.logging import setup_logging

setup_logging(settings.log_level)

mcp = FastMCP(
    name=settings.mcp_server_name,
    version="0.1.0",
    middleware=[MutationApprovalMiddleware()],
)

# Register provider tools and enforce the approval gate for mutation-sensitive calls.
register_all_tools(mcp)


@mcp.custom_route("/health", methods=["GET"])
async def health_check(request: Request) -> JSONResponse:
    """Report that the HTTP MCP process is alive; does not probe cloud providers."""
    return JSONResponse(
        {"status": "ok", "service": settings.mcp_server_name, "transport": "streamable-http"}
    )

if __name__ == "__main__":
    mcp.run()
