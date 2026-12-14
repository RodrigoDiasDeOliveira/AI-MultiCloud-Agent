import asyncio
from types import ModuleType

from fastmcp import Client, FastMCP
from fastmcp.tools import tool

from ai_multicloud_agent.core.registry import ToolRegistry


def test_registry_registers_discovered_project_tools():
    server = FastMCP("ai-multicloud-registry-test")
    registered = ToolRegistry().register_all_tools(server)

    assert registered
    assert "aws_list_instances" in registered
    assert "aws_create_ec2" in registered

    async def scenario():
        async with Client(server) as client:
            listed = await client.list_tools()
            names = {item.name for item in listed}
            assert "aws_list_instances" in names
            assert "aws_create_ec2" in names

    asyncio.run(scenario())


def test_registry_registers_and_executes_a_test_module_tool():
    module = ModuleType("test_registry_tools")

    @tool()
    def list_test_records(prefix: str) -> list[str]:
        """Return deterministic test records."""
        return [f"{prefix}-one", f"{prefix}-two"]

    # The standalone decorator may return a FunctionTool object or retain
    # the decorated function; both forms are supported by the registry.
    if hasattr(list_test_records, "__module__"):
        try:
            list_test_records.__module__ = module.__name__
        except (AttributeError, TypeError):
            pass
    module.list_test_records = list_test_records

    server = FastMCP("registry-test-module")
    registered = ToolRegistry(categories=[]).register_modules(server, [module])
    assert registered == ["list_test_records"]

    async def scenario():
        async with Client(server) as client:
            listed = await client.list_tools()
            assert [item.name for item in listed] == ["list_test_records"]
            result = await client.call_tool(
                "list_test_records",
                {"prefix": "approved"},
                raise_on_error=False,
            )
            assert not result.is_error
            assert result.data == ["approved-one", "approved-two"]

    asyncio.run(scenario())
