from importlib import import_module
import inspect
import pkgutil
from typing import Any, Iterable

from fastmcp import FastMCP
from fastmcp.tools import Tool

from ai_multicloud_agent.tools import (
    storage,
    compute,
    database,
    networking,
    iam,
    serverless,
    containers,
    monitoring,
    kubernetes,
)

CATEGORY_MODULES = [
    storage,
    compute,
    database,
    networking,
    iam,
    serverless,
    containers,
    monitoring,
    kubernetes,
]


class ToolRegistry:
    """Discover provider modules and register their FastMCP tool definitions."""

    def __init__(self, categories: Iterable[Any] | None = None):
        self.categories = list(categories) if categories is not None else CATEGORY_MODULES

    def discover_modules(self) -> list[Any]:
        modules: list[Any] = []
        for category in self.categories:
            for _, name, _ in pkgutil.iter_modules(category.__path__):
                if name.startswith("__"):
                    continue
                module_name = f"{category.__name__}.{name}"
                try:
                    module = import_module(module_name)
                except (ImportError, ModuleNotFoundError) as error:
                    print(
                        f"⚠️ Ignorando módulo {module_name}: dependência ausente "
                        f"ou importação falhou ({error})"
                    )
                    continue
                except Exception as error:
                    print(f"⚠️ Erro ao carregar módulo {module_name}: {error}")
                    continue
                modules.append(module)
        return modules

    @staticmethod
    def _module_tools(module: Any) -> list[Any]:
        """Return only tool objects or functions defined by this module.

        Imported helpers are excluded. Public functions defined in a tool module
        are treated as tool definitions; private helpers remain internal.
        """
        discovered: list[Any] = []
        for attr_name in dir(module):
            if attr_name.startswith("_"):
                continue
            candidate = getattr(module, attr_name)
            if isinstance(candidate, Tool):
                discovered.append(candidate)
            elif (
                inspect.isfunction(candidate)
                and candidate.__module__ == module.__name__
            ):
                discovered.append(candidate)
        return discovered

    @staticmethod
    def _tool_name(candidate: Any) -> str:
        name = getattr(candidate, "name", None) or getattr(candidate, "__name__", None)
        if not isinstance(name, str) or not name:
            raise RuntimeError(f"Invalid FastMCP tool definition: {candidate!r}")
        return name

    def discover_tool_functions(self) -> dict[str, list[str]]:
        tools: dict[str, list[str]] = {}
        for module in self.discover_modules():
            names = [self._tool_name(candidate) for candidate in self._module_tools(module)]
            if names:
                tools[module.__name__] = sorted(names)
        return tools

    def register_modules(self, mcp: FastMCP, modules: Iterable[Any]) -> list[str]:
        """Register tool definitions from an explicit collection of modules."""
        registered: list[str] = []
        origins: dict[str, str] = {}
        for module in modules:
            for candidate in self._module_tools(module):
                tool_name = self._tool_name(candidate)
                if tool_name in origins:
                    raise RuntimeError(
                        f"Duplicate MCP tool name {tool_name!r} in "
                        f"{origins[tool_name]} and {module.__name__}"
                    )
                try:
                    mcp.add_tool(candidate)
                except Exception as error:
                    raise RuntimeError(
                        f"Failed to register MCP tool {tool_name!r} from {module.__name__}: {error}"
                    ) from error
                origins[tool_name] = module.__name__
                registered.append(tool_name)
                print(f"   ✅ Tool registrada: {tool_name} ({module.__name__})")
        return registered

    def register_all_tools(self, mcp: FastMCP) -> list[str]:
        """Discover provider modules and register all their tool definitions."""
        print("🔄 Descobrindo e registrando tools do AI-MultiCloud-Agent MCP Server...\\n")
        registered = self.register_modules(mcp, self.discover_modules())
        if not registered:
            raise RuntimeError(
                "No MCP tools were registered. Check provider SDK extras and tool module imports."
            )
        print(f"\\n🚀 MCP Server pronto: {len(registered)} tools registradas.\\n")
        return registered
