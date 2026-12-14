from fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse

from ai_multicloud_agent.providers.diagnostics import run_preflight, run_connectivity_checks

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

@mcp.custom_route("/health/providers", methods=["GET"])
@mcp.custom_route("/health/providers/preflight", methods=["GET"])
async def provider_preflight(request: Request) -> JSONResponse:
    """Inspect local SDK/configuration only; never contacts cloud APIs."""
    return JSONResponse(run_preflight())


@mcp.custom_route("/health/providers/connectivity", methods=["GET"])
async def provider_connectivity(request: Request) -> JSONResponse:
    """Run explicit, bounded, read-only API probes against configured providers."""
    try:
        timeout = int(request.query_params.get("timeout", "8"))
    except ValueError:
        return JSONResponse({"error": "timeout must be an integer"}, status_code=422)
    if timeout < 1 or timeout > 15:
        return JSONResponse({"error": "timeout must be between 1 and 15 seconds"}, status_code=422)
    return JSONResponse(run_connectivity_checks(timeout=timeout))


if __name__ == "__main__":
    mcp.run()
