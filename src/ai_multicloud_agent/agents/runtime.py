"""LLM orchestration over the local FastMCP server.

The first agent milestone deliberately exposes read-only tools only. Mutations
remain behind the existing operator approval workflow and are not delegated to
the model in this phase.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import structlog
from fastmcp import Client

from ai_multicloud_agent.config.settings import settings
from ai_multicloud_agent.core.approval import is_read_only_tool
from ai_multicloud_agent.mcp.server import mcp

logger = structlog.get_logger()

SYSTEM_PROMPT = """You are the AI-MultiCloud-Agent, an infrastructure assistant.
Use available tools when current infrastructure facts are needed.
Only the read-only tools listed to you are available. Never invent tool names,
arguments, resource IDs, cloud accounts, or execution results.
Never claim an operation succeeded unless a tool result explicitly confirms it.
If the user requests creation, modification, deletion, or another mutation,
explain that this agent currently supports read-only operations only and that
mutations require the separate operator approval workflow.
After tool execution, inspect the returned evidence and clearly distinguish
observed facts, failed calls, and anything that could not be verified.
"""

def _tool_schema(tool: Any) -> dict[str, Any]:
    schema = getattr(tool, "inputSchema", None) or getattr(tool, "input_schema", None)
    if not isinstance(schema, dict):
        schema = {"type": "object", "properties": {}}
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description or f"MCP tool {tool.name}",
            "parameters": schema,
        },
    }


def _result_payload(result: Any) -> tuple[bool, Any]:
    failed = bool(getattr(result, "isError", False) or getattr(result, "is_error", False))
    data = getattr(result, "data", None)
    if data is not None:
        payload = data
    else:
        content = getattr(result, "content", None) or []
        payload = [
            {"type": getattr(item, "type", "text"), "text": getattr(item, "text", "")}
            for item in content
        ]
    return failed, payload


class ReadOnlyAgent:
    """Bounded tool-calling loop using an OpenAI-compatible chat endpoint."""

    def __init__(
        self,
        server: Any = None,
        *,
        base_url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        timeout: float | None = None,
        max_tool_rounds: int | None = None,
        http_client: Any = None,
    ) -> None:
        config = settings.agent
        self.server = server or mcp
        self.base_url = (base_url or config.base_url).rstrip("/")
        self.model = model or config.model
        self.api_key = config.api_key if api_key is None else api_key
        self.timeout = timeout or config.timeout_seconds
        self.max_tool_rounds = max_tool_rounds or config.max_tool_rounds
        self.http_client = http_client

    async def run(self, query: str) -> dict[str, Any]:
        if not query.strip():
            raise ValueError("A non-empty query is required.")

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        async with Client(self.server) as mcp_client:
            discovered = await mcp_client.list_tools()
            allowed = {
                tool.name: tool
                for tool in discovered
                if is_read_only_tool(tool.name)
            }
            tool_schemas = [_tool_schema(tool) for tool in allowed.values()]
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": query},
            ]
            executed: list[dict[str, Any]] = []
            owns_http_client = self.http_client is None
            client = self.http_client or httpx.AsyncClient(timeout=self.timeout)

            try:
                for round_number in range(self.max_tool_rounds + 1):
                    payload = {
                        "model": self.model,
                        "messages": messages,
                        "temperature": 0,
                    }
                    if tool_schemas:
                        payload["tools"] = tool_schemas
                        payload["tool_choice"] = "auto"

                    response = await client.post(
                        f"{self.base_url}/chat/completions",
                        headers=headers,
                        json=payload,
                    )
                    response.raise_for_status()
                    response_data = response.json()
                    choices = response_data.get("choices") or []
                    if not choices or not isinstance(choices[0].get("message"), dict):
                        raise RuntimeError("The model endpoint returned no assistant message.")

                    assistant_message = choices[0]["message"]
                    messages.append(assistant_message)
                    tool_calls = assistant_message.get("tool_calls") or []
                    if not tool_calls:
                        answer = assistant_message.get("content") or ""
                        successful = all(not item["is_error"] for item in executed)
                        return {
                            "status": "completed" if successful else "completed_with_tool_errors",
                            "answer": answer,
                            "model": self.model,
                            "tool_calls": executed,
                            "verification": {
                                "status": (
                                    "tool_results_checked"
                                    if executed and successful
                                    else "tool_errors_detected"
                                    if executed
                                    else "no_tools_required"
                                ),
                                "successful_calls": sum(not item["is_error"] for item in executed),
                                "failed_calls": sum(item["is_error"] for item in executed),
                            },
                        }

                    if round_number >= self.max_tool_rounds:
                        return {
                            "status": "max_tool_rounds_reached",
                            "answer": "O limite de etapas de ferramentas foi atingido; não vou afirmar conclusão.",
                            "model": self.model,
                            "tool_calls": executed,
                            "verification": {"status": "incomplete"},
                        }

                    for call in tool_calls:
                        function = call.get("function") or {}
                        name = function.get("name")
                        call_id = call.get("id")
                        if name not in allowed:
                            tool_output = {
                                "error": "Tool not available: only registered read-only tools may be called."
                            }
                            failed = True
                        else:
                            try:
                                arguments = json.loads(function.get("arguments") or "{}")
                                if not isinstance(arguments, dict):
                                    raise ValueError("Tool arguments must be a JSON object.")
                                result = await mcp_client.call_tool(name, arguments)
                                failed, tool_output = _result_payload(result)
                            except Exception as error:
                                failed = True
                                tool_output = {
                                    "error_type": type(error).__name__,
                                    "message": "Tool execution failed; provider error details were withheld.",
                                }

                        executed.append({
                            "tool": name,
                            "arguments": (
                                function.get("arguments")
                                if isinstance(function.get("arguments"), str)
                                else json.dumps(function.get("arguments") or {}, ensure_ascii=False)
                            ),
                            "is_error": failed,
                            "result": tool_output,
                        })
                        messages.append({
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": json.dumps(
                                {"is_error": failed, "result": tool_output},
                                ensure_ascii=False,
                                default=str,
                            ),
                        })
            finally:
                if owns_http_client:
                    await client.aclose()

        raise RuntimeError("Agent loop ended without a final assistant response.")


async def run_intelligent_agent(query: str) -> dict[str, Any]:
    """Public entrypoint retained for the agent package."""
    return await ReadOnlyAgent().run(query)
