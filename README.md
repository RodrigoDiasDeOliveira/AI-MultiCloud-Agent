# AI-MultiCloud-Agent

**Version:** 0.2.0  
**Package:** `ai-multicloud-agent`  
**Runtime:** Python 3.11+  
**Primary interface:** FastMCP server with a Typer CLI

AI-MultiCloud-Agent provides an MCP server and a dynamically discovered catalog of cloud-management tools. It contains provider adapters and tool modules for AWS, Azure, Google Cloud and Oracle Cloud Infrastructure (OCI).

**Current status:** development prototype. Source files exist for multiple providers, but the availability of each tool depends on optional SDK installation, credentials, permissions and provider-specific validation. This repository should not be described as production-ready or as a complete autonomous AI agent.

For the source-level comparison between the README, code, CI, Docker entrypoint and provider adapters, see [the implementation evidence review](docs/ai-multicloud-agent-implementation-evidence-2026-10-11.md).

## What is implemented

- FastMCP server entrypoint and Typer commands.
- Dynamic tool registration and discovery.
- Provider abstractions and provider-specific tool modules for AWS, Azure, GCP and OCI.
- Optional dependency groups for cloud SDKs, so a base installation does not include every provider SDK.
- A separate FastAPI application object with `/health`, provider diagnostic routes and `/tools`; the primary MCP HTTP runtime also exposes its own health and provider diagnostic routes.
- Unit and integration test files under `tests/`.

The available tool set is installation-dependent. Missing optional SDKs can cause provider modules to be skipped during discovery. A configured credential or a positive configuration preflight is not proof that a cloud API call will succeed or that the identity has the required permissions.

## Runtime boundaries

### Default MCP command

The CLI command:

```bash
ai-multicloud-agent run --host 0.0.0.0 --port 8000
```

registers provider tools during MCP server initialization and starts FastMCP with the Streamable HTTP transport. The MCP endpoint is `http://localhost:8000/mcp/`; the same process exposes `GET /health` for container and service health checks. The CLI does not register the same tools a second time.

### Separate FastAPI application

`ai_multicloud_agent.main` also exports a FastAPI object. It is a separate runtime path and must be started independently, for example:

```bash
uvicorn ai_multicloud_agent.main:app --host 0.0.0.0 --port 8001
```

Its routes are:

- `GET /health`
- `GET /health/providers` (local preflight; compatibility alias)
- `GET /health/providers/preflight` (local SDK/configuration inspection; no cloud API calls)
- `GET /health/providers/connectivity?timeout=8` (explicit read-only API calls; timeout is 1–15 seconds)
- `GET /tools`

The MCP HTTP runtime exposes the same provider diagnostic paths alongside its own `GET /health`. Preflight checks SDK availability and local configuration only. It never authenticates against a provider or sends a cloud request. The connectivity route is a separate, explicit action: AWS EC2 `DescribeInstances`, Azure Compute `virtual_machines.list_all`, GCP Compute Engine `instances.list`, and OCI Compute `list_instances`. These calls are read-only and do not create, modify or delete resources. A successful probe demonstrates only that the selected read API was reachable with the current identity; it does not prove write permissions or general production readiness. Failed probes return a classification and exception type, not raw provider error text or resource details.

### LLM agent (initial read-only milestone)

The CLI exposes an explicit natural-language entrypoint:

```bash
ai-multicloud-agent ask "Liste as instâncias EC2 na região eu-west-1"
```

The agent discovers tools from the local FastMCP server, filters the catalog to tools classified as read-only by the central approval policy, sends their JSON schemas to an OpenAI-compatible chat-completions endpoint, executes selected tools through an in-process FastMCP client, and returns the model response with a structured record of tool calls and execution errors.

The default model endpoint is local Ollama (`http://localhost:11434/v1`) with model name `gemma4`. Configure `AGENT__BASE_URL`, `AGENT__MODEL`, optional `AGENT__API_KEY`, `AGENT__TIMEOUT_SECONDS` and `AGENT__MAX_TOOL_ROUNDS` in `.env`. A hosted OpenAI-compatible endpoint can be configured by changing the base URL and supplying its API key. The model must already be available at the selected endpoint.

**Safety boundary:** this first milestone does not expose mutation-sensitive tools to the model. Creation, update and deletion requests are not executed by the agent; they remain subject to the separate operator approval workflow. The agent has a bounded tool-call loop and reports tool failures separately. Its verification status means that tool-call results were checked for execution errors; it is not an independent audit of cloud state or proof of production readiness.

The older `MultiCloudAgent` class remains a scripted demonstration and is not the LLM runtime. The new `ReadOnlyAgent` is the explicit LLM/MCP integration path. This milestone does not claim autonomous mutation planning or execution.

## Provider dependencies

Install only the providers required for the environment. The SDKs are optional extras in `pyproject.toml`.

| Provider | Extra |
|---|---|
| AWS | `aws` |
| Azure | `azure` |
| Google Cloud | `gcp` |
| Oracle OCI | `oci` |
| Keyring support | `security` |
| Development tools | `dev` |

## Installation

```bash
git clone https://github.com/RodrigoDiasDeOliveira/AI-MultiCloud-Agent.git
cd AI-MultiCloud-Agent

# Base package and CLI/MCP dependencies
python -m pip install -e .

# Development and test dependencies
python -m pip install -e ".[dev]"

# Install only the cloud SDKs required for this environment
python -m pip install -e ".[aws,gcp]"
```

Replace the optional extras with the providers you intend to use. To install all provider SDKs:

```bash
python -m pip install -e ".[aws,azure,gcp,oci]"
```

## Configuration

Create a local `.env` from `.env.example` and supply only the credentials for the providers you intend to use. Never commit credential values.

Examples of environment variable names:

```env
AWS__ACCESS_KEY_ID=
AWS__SECRET_ACCESS_KEY=
AWS__REGION=

AZURE__TENANT_ID=
AZURE__CLIENT_ID=
AZURE__CLIENT_SECRET=
AZURE__SUBSCRIPTION_ID=

GCP__PROJECT_ID=
GCP__CREDENTIALS_PATH=

OCI__CONFIG_FILE=
OCI__PROFILE=DEFAULT
OCI__NAMESPACE=
OCI__COMPARTMENT_ID=
```

Use the cloud provider's supported identity mechanism where possible, and apply least-privilege permissions. Do not copy real secrets into issue reports, logs or documentation.

## CLI commands

```bash
# Start the MCP server
ai-multicloud-agent run

# Set host, port and verbose logging
ai-multicloud-agent run --host 0.0.0.0 --port 8000 --verbose

# Inspect registered tool categories
ai-multicloud-agent tools
ai-multicloud-agent tools compute
ai-multicloud-agent tools storage
ai-multicloud-agent tools database

# Display package version
ai-multicloud-agent version
```

## Tests and CI status

Test modules are present under `tests/unit` and `tests/integration`. Run them with:

```bash
python -m pip install -e ".[dev]"
pytest -q
```

The GitHub Actions workflow installs the provider and development extras, runs the test suite, builds the Docker image, and smoke-tests the running container's health route and MCP tool discovery. A successful CI run is evidence for that specific commit and workflow; it is not evidence of cloud-provider connectivity or production operation.

## Docker status

The Docker image starts the MCP CLI using Streamable HTTP on port `8000`. The MCP server itself exposes `GET /health`, so the image health check probes the process that actually serves MCP rather than the separate FastAPI application. The image installs the AWS, Azure, Google Cloud and OCI SDK extras so their tool modules can be discovered; credentials are supplied at runtime and no cloud connectivity is implied by installation.

Docker Compose inherits the image health check, binds the published port to loopback by default, and persists the local approval database in a named volume. It intentionally does not bind-mount the source tree over the application image. The HTTP MCP server has no remote identity provider configured; keep this prototype on a trusted network and do not expose it publicly or use production credentials.

## Central approval for mutation-sensitive tools

The MCP server applies a central approval gate to every tool that is not classified as clearly read-only. Read-only classification is deliberately conservative; an unfamiliar action is treated as mutation-sensitive and requires approval.

A mutation request is bound to the exact MCP tool name and canonical JSON arguments. Approval is one-time, expires after a short configurable lifetime (15 minutes by default), and is consumed before the provider function is called. Replays, changed arguments, expired requests and missing approvals are rejected. The middleware-only `approval_id` is removed before the original tool function receives its arguments.

### Operator workflow

1. Create a pending request locally; this does not execute or approve anything:

```bash
ai-multicloud-agent request-mutation \
  --tool aws_create_ec2 \
  --arguments-json '{"instance_type":"t3.micro","region":"eu-west-1"}' \
  --reason "Create an isolated validation instance"
```

2. Review the displayed tool, arguments and reason. Approve explicitly:

```bash
ai-multicloud-agent approve-mutation <APPROVAL_ID> \
  --operator "operator-id" \
  --confirm
```

3. Pass the returned `approval_id` with the MCP tool call. The approval ID is not a provider argument and is stripped by middleware before execution.

The default local approval database is `.data/mutation_approvals.sqlite3`. Override it with `AI_MULTICLOUD_APPROVAL_DB`. The database file is created with owner-only permissions where supported. Approval request, approval and consumption events are recorded locally.

**Security boundary:** the operator name is a declared CLI identity, not an independently authenticated identity-provider claim. Protect local CLI access and the approval database. This local control is a fail-closed safety gate for the prototype; it is not a substitute for enterprise SSO, privileged access management, cloud IAM least privilege or an externally protected audit service.

## Safety and operational limits

- Some cloud tool functions can create, stop or otherwise modify real cloud resources.
- Mutation-sensitive tools pass through the central, one-time approval middleware. The operator name is still a locally declared CLI value, not an independently authenticated identity-provider claim.
- Provider adapters and tool modules do not prove live provider connectivity or permissions.
- Do not use production credentials or grant broad cloud permissions to this prototype.
- Before controlled use, validate each provider/tool separately, restrict credentials to a dedicated test scope, and require explicit human confirmation for high-impact changes.
- No current production deployment or end-to-end multi-cloud operation is claimed by this README.

## Repository layout

```text
src/ai_multicloud_agent/
  main.py                 # Typer CLI and separately exported FastAPI app
  config/                 # Pydantic settings
  core/                   # Provider and tool abstractions
  providers/              # AWS, Azure, GCP and OCI adapters
  tools/                  # Provider/category tool modules
  mcp/                    # FastMCP server
  utils/                  # Logging and helper utilities
tests/
docs/
pyproject.toml
Dockerfile
docker-compose.yml
```

## Contributing

1. Add a tool in the appropriate provider/category module.
2. Use the existing tool registration and contract conventions.
3. Declare any new provider SDK in the correct optional extra.
4. Add tests for safe behavior, error handling and any side effects.
5. Verify the MCP runtime and provider behavior in an isolated cloud account before making operational claims.
