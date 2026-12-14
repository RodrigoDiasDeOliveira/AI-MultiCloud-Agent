from fastmcp import FastMCP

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

if __name__ == "__main__":
    mcp.run()
