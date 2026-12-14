import asyncio
import json
from types import SimpleNamespace

from ai_multicloud_agent.agents import runtime


class FakeMCPClient:
    tools = [
        SimpleNamespace(
            name="aws_list_instances",
            description="List EC2 instances",
            inputSchema={
                "type": "object",
                "properties": {"region": {"type": "string"}},
                "required": [],
            },
        ),
        SimpleNamespace(
            name="aws_create_ec2",
            description="Create an EC2 instance",
            inputSchema={"type": "object", "properties": {}},
        ),
    ]

    def __init__(self, server):
        self.server = server
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def list_tools(self):
        return self.tools

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return SimpleNamespace(
            isError=False,
            data={"instances": [{"instance_id": "i-test", "state": "running"}]},
            content=[],
        )


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeHTTPClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.closed = False

    async def post(self, url, **kwargs):
        self.requests.append((url, kwargs))
        return FakeResponse(self.responses.pop(0))

    async def aclose(self):
        self.closed = True


def model_response(message):
    return {"choices": [{"message": message}]}


def test_agent_executes_only_read_only_tools_and_checks_tool_result(monkeypatch):
    client_instance = FakeMCPClient(None)
    monkeypatch.setattr(runtime, "Client", lambda server: client_instance)
    http = FakeHTTPClient([
        model_response({
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": "call-1",
                "type": "function",
                "function": {
                    "name": "aws_list_instances",
                    "arguments": json.dumps({"region": "eu-west-1"}),
                },
            }],
        }),
        model_response({
            "role": "assistant",
            "content": "Encontrei uma instância em execução: i-test.",
        }),
    ])
    agent = runtime.ReadOnlyAgent(
        server=object(),
        base_url="http://localhost:11434/v1",
        model="gemma4",
        http_client=http,
    )

    result = asyncio.run(agent.run("Liste minhas instâncias EC2."))

    assert result["status"] == "completed"
    assert result["verification"] == {
        "status": "tool_results_checked",
        "successful_calls": 1,
        "failed_calls": 0,
    }
    assert client_instance.calls == [
        ("aws_list_instances", {"region": "eu-west-1"})
    ]
    first_payload = http.requests[0][1]["json"]
    exposed_names = {
        item["function"]["name"] for item in first_payload["tools"]
    }
    assert exposed_names == {"aws_list_instances"}
    assert http.closed is False


def test_agent_does_not_expose_mutation_tools(monkeypatch):
    monkeypatch.setattr(runtime, "Client", lambda server: FakeMCPClient(server))
    http = FakeHTTPClient([
        model_response({
            "role": "assistant",
            "content": "Posso consultar recursos, mas mutações exigem aprovação explícita.",
        })
    ])
    agent = runtime.ReadOnlyAgent(server=object(), http_client=http)

    result = asyncio.run(agent.run("Crie uma instância EC2."))

    assert result["status"] == "completed"
    exposed_names = {
        item["function"]["name"]
        for item in http.requests[0][1]["json"]["tools"]
    }
    assert "aws_create_ec2" not in exposed_names
    assert "aws_list_instances" in exposed_names


def test_agent_rejects_model_tool_calls_not_in_read_only_catalog(monkeypatch):
    monkeypatch.setattr(runtime, "Client", lambda server: FakeMCPClient(server))
    http = FakeHTTPClient([
        model_response({
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": "call-unknown",
                "type": "function",
                "function": {
                    "name": "aws_create_ec2",
                    "arguments": "{}",
                },
            }],
        }),
        model_response({
            "role": "assistant",
            "content": "Não executei a alteração solicitada.",
        }),
    ])
    agent = runtime.ReadOnlyAgent(server=object(), http_client=http)

    result = asyncio.run(agent.run("Crie uma instância."))

    assert result["status"] == "completed_with_tool_errors"
    assert result["verification"]["failed_calls"] == 1
    assert result["tool_calls"][0]["is_error"] is True


def test_agent_stops_when_tool_round_limit_is_reached(monkeypatch):
    monkeypatch.setattr(runtime, "Client", lambda server: FakeMCPClient(server))
    repeated_tool_call = model_response({
        "role": "assistant",
        "content": None,
        "tool_calls": [{
            "id": "call-repeat",
            "type": "function",
            "function": {
                "name": "aws_list_instances",
                "arguments": "{}",
            },
        }],
    })
    http = FakeHTTPClient([repeated_tool_call, repeated_tool_call])
    agent = runtime.ReadOnlyAgent(
        server=object(),
        http_client=http,
        max_tool_rounds=1,
    )

    result = asyncio.run(agent.run("Consulte as instâncias."))

    assert result["status"] == "max_tool_rounds_reached"
    assert result["verification"]["status"] == "incomplete"


def test_agent_withholds_raw_provider_error_from_model_context(monkeypatch):
    async def failing_call(self, name, arguments):
        raise RuntimeError("sensitive account and resource details")

    monkeypatch.setattr(runtime, "Client", lambda server: FakeMCPClient(server))
    monkeypatch.setattr(FakeMCPClient, "call_tool", failing_call)
    http = FakeHTTPClient([
        model_response({
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": "call-failure",
                "type": "function",
                "function": {
                    "name": "aws_list_instances",
                    "arguments": "{}",
                },
            }],
        }),
        model_response({
            "role": "assistant",
            "content": "A consulta falhou e não foi possível verificar as instâncias.",
        }),
    ])
    agent = runtime.ReadOnlyAgent(server=object(), http_client=http)

    result = asyncio.run(agent.run("Liste as instâncias."))

    assert result["status"] == "completed_with_tool_errors"
    assert result["tool_calls"][0]["is_error"] is True
    assert "sensitive account" not in json.dumps(http.requests, ensure_ascii=False)
    assert "sensitive account" not in json.dumps(result, ensure_ascii=False)
