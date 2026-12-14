"""FastMCP middleware enforcing operator approval for mutation-sensitive tools."""

from __future__ import annotations

import copy
from typing import Any

from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import Middleware

from ai_multicloud_agent.core.approval import (
    ApprovalError,
    consume_approval,
    tool_requires_approval,
)


class MutationApprovalMiddleware(Middleware):
    """Require a one-time, argument-bound operator approval for non-read-only tools."""

    def __init__(self, database_path: str | None = None) -> None:
        self.database_path = database_path

    async def on_list_tools(self, context: Any, call_next: Any) -> Any:
        tools = await call_next(context)
        for tool in tools:
            if not tool_requires_approval(tool.name):
                continue
            schema = copy.deepcopy(tool.parameters)
            if not isinstance(schema, dict):
                raise RuntimeError(
                    f"Cannot expose approval input for mutation-sensitive tool {tool.name!r}"
                )
            properties = schema.setdefault("properties", {})
            properties["approval_id"] = {
                "type": "string",
                "description": (
                    "One-time approval ID issued and approved by an operator through "
                    "the local CLI. Required for this mutation."
                ),
            }
            required = list(schema.get("required", []))
            if "approval_id" not in required:
                required.append("approval_id")
            schema["required"] = required
            tool.parameters = schema
        return list(tools)

    async def on_call_tool(self, context: Any, call_next: Any) -> Any:
        tool_name = context.message.name
        if not tool_requires_approval(tool_name):
            return await call_next(context)

        arguments = context.message.arguments
        if not isinstance(arguments, dict):
            raise ToolError(
                f"Mutation blocked for {tool_name}: an operator approval is required."
            )

        forwarded_arguments = dict(arguments)
        approval_id = forwarded_arguments.pop("approval_id", None)
        if not isinstance(approval_id, str) or not approval_id.strip():
            raise ToolError(
                f"Mutation blocked for {tool_name}: create and approve a one-time "
                "request with the operator CLI, then provide approval_id."
            )

        try:
            consume_approval(
                approval_id=approval_id,
                tool_name=tool_name,
                arguments=forwarded_arguments,
                database_path=self.database_path,
            )
        except ApprovalError as error:
            raise ToolError(str(error)) from error

        # The approval metadata is middleware-only and must not reach the provider SDK.
        context.message.arguments = forwarded_arguments
        return await call_next(context)
