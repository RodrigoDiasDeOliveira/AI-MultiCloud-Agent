from ai_multicloud_agent.core.registry import ToolRegistry


def register_all_tools(mcp):
    """Discover provider modules and register their tools on the MCP server."""
    return ToolRegistry().register_all_tools(mcp)
