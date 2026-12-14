import asyncio
import json

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

from ai_multicloud_agent.core.approval import (
    ApprovalError,
    approve_mutation,
    consume_approval,
    create_pending_approval,
    get_approval,
    is_read_only_tool,
    list_approval_events,
    tool_requires_approval,
)
from ai_multicloud_agent.core.approval_middleware import MutationApprovalMiddleware


def test_read_only_classification_is_conservative():
    assert is_read_only_tool("aws_list_instances")
    assert is_read_only_tool("list_s3_buckets")
    assert is_read_only_tool("gcp_describe_instances")
    assert tool_requires_approval("aws_create_ec2")
    assert tool_requires_approval("aws_stop_instance")
    assert tool_requires_approval("create_s3_bucket")
    assert tool_requires_approval("upload_to_s3")
    assert tool_requires_approval("get_or_create_resource")


def test_pending_request_cannot_authorize_execution(tmp_path):
    database = tmp_path / "approvals.sqlite3"
    request = create_pending_approval(
        "aws_create_ec2",
        {"instance_type": "t3.micro"},
        "Create isolated test instance",
        database_path=database,
    )

    with pytest.raises(ApprovalError, match="pending"):
        consume_approval(
            request["approval_id"],
            "aws_create_ec2",
            {"instance_type": "t3.micro"},
            database_path=database,
        )


def test_approval_is_bound_to_tool_and_exact_arguments(tmp_path):
    database = tmp_path / "approvals.sqlite3"
    args = {"instance_type": "t3.micro", "region": "eu-west-1"}
    request = create_pending_approval(
        "aws_create_ec2", args, "Approved test operation", database_path=database
    )
    approved = approve_mutation(
        request["approval_id"], "operator-test", database_path=database
    )
    assert approved["status"] == "approved"

    with pytest.raises(ApprovalError, match="do not match"):
        consume_approval(
            request["approval_id"],
            "aws_create_ec2",
            {"instance_type": "t3.large", "region": "eu-west-1"},
            database_path=database,
        )

    consumed = consume_approval(
        request["approval_id"], "aws_create_ec2", args, database_path=database
    )
    assert consumed["approved_by"] == "operator-test"
    assert get_approval(request["approval_id"], database)["status"] == "consumed"


def test_approval_is_one_time_and_audited(tmp_path):
    database = tmp_path / "approvals.sqlite3"
    args = {"bucket_name": "triminds-test-bucket"}
    request = create_pending_approval(
        "create_s3_bucket", args, "Create disposable test bucket", database_path=database
    )
    approve_mutation(request["approval_id"], "operator-test", database_path=database)
    consume_approval(
        request["approval_id"], "create_s3_bucket", args, database_path=database
    )

    with pytest.raises(ApprovalError, match="consumed"):
        consume_approval(
            request["approval_id"], "create_s3_bucket", args, database_path=database
        )

    events = list_approval_events(request["approval_id"], database)
    assert [event["event_type"] for event in events] == [
        "requested", "approved", "consumed"
    ]


def test_read_only_tools_do_not_require_approval(tmp_path):
    middleware = MutationApprovalMiddleware(str(tmp_path / "approvals.sqlite3"))

    class Message:
        name = "aws_list_instances"
        arguments = {"region": "eu-west-1"}

    class Context:
        message = Message()

    async def call_next(context):
        return context.message.arguments

    result = asyncio.run(middleware.on_call_tool(Context(), call_next))
    assert result == {"region": "eu-west-1"}


def test_mutation_middleware_blocks_missing_approval(tmp_path):
    middleware = MutationApprovalMiddleware(str(tmp_path / "approvals.sqlite3"))

    class Message:
        name = "aws_create_ec2"
        arguments = {"instance_type": "t3.micro"}

    class Context:
        message = Message()

    async def call_next(context):
        pytest.fail("A blocked mutation must never reach the tool function.")

    with pytest.raises(ToolError, match="approval"):
        asyncio.run(middleware.on_call_tool(Context(), call_next))


def test_mutation_middleware_consumes_approval_and_strips_control_argument(tmp_path):
    database = tmp_path / "approvals.sqlite3"
    args = {"instance_type": "t3.micro", "region": "eu-west-1"}
    request = create_pending_approval(
        "aws_create_ec2", args, "Explicit test approval", database_path=database
    )
    approve_mutation(request["approval_id"], "operator-test", database_path=database)
    middleware = MutationApprovalMiddleware(str(database))

    class Message:
        name = "aws_create_ec2"
        arguments = {**args, "approval_id": request["approval_id"]}

    class Context:
        message = Message()

    async def call_next(context):
        return dict(context.message.arguments)

    result = asyncio.run(middleware.on_call_tool(Context(), call_next))
    assert result == args
    assert "approval_id" not in result


def test_list_tools_schema_requires_approval_id_for_mutations():
    middleware = MutationApprovalMiddleware()

    class Tool:
        def __init__(self, name):
            self.name = name
            self.parameters = {
                "type": "object",
                "properties": {"instance_type": {"type": "string"}},
                "required": ["instance_type"],
            }

    tools = [Tool("aws_list_instances"), Tool("aws_create_ec2")]

    async def call_next(context):
        return tools

    result = asyncio.run(middleware.on_list_tools(object(), call_next))
    assert "approval_id" not in result[0].parameters["properties"]
    assert "approval_id" in result[1].parameters["properties"]
    assert "approval_id" in result[1].parameters["required"]


def test_read_only_request_cannot_be_approved(tmp_path):
    with pytest.raises(ApprovalError, match="read-only"):
        create_pending_approval(
            "aws_list_instances",
            {"region": "eu-west-1"},
            "This should not be approvable",
            database_path=tmp_path / "approvals.sqlite3",
        )



def test_fastmcp_client_lists_and_executes_only_approved_mutations(tmp_path):
    database = tmp_path / "approvals.sqlite3"
    middleware = MutationApprovalMiddleware(str(database))
    server = FastMCP("approval-test-server", middleware=[middleware])
    executed = []

    @server.tool
    def destructive_test_tool(resource_name: str) -> str:
        """A test-only mutation used to verify the central approval gate."""
        executed.append(resource_name)
        return f"created:{resource_name}"

    async def scenario():
        async with Client(server) as client:
            listed_tools = await client.list_tools()
            listed = next(tool for tool in listed_tools if tool.name == "destructive_test_tool")
            schema = getattr(listed, "inputSchema", None)
            if schema is None:
                schema = getattr(listed, "input_schema", None)
            assert schema is not None
            assert "approval_id" in schema["properties"]
            assert "approval_id" in schema["required"]

            blocked = await client.call_tool(
                "destructive_test_tool",
                {"resource_name": "demo-resource"},
                raise_on_error=False,
            )
            assert blocked.is_error
            assert executed == []

            request = create_pending_approval(
                "destructive_test_tool",
                {"resource_name": "demo-resource"},
                "Verify MCP end-to-end approval",
                database_path=database,
            )
            approve_mutation(
                request["approval_id"], "mcp-integration-operator", database_path=database
            )
            allowed = await client.call_tool(
                "destructive_test_tool",
                {
                    "resource_name": "demo-resource",
                    "approval_id": request["approval_id"],
                },
                raise_on_error=False,
            )
            assert not allowed.is_error
            assert executed == ["demo-resource"]

    asyncio.run(scenario())
