from fastapi import FastAPI, Query
import asyncio
import json
import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich import print as rprint
import sys
from typing import Optional

from ai_multicloud_agent.mcp.server import mcp
from ai_multicloud_agent.config.settings import settings
from ai_multicloud_agent.core.registry import ToolRegistry
from ai_multicloud_agent.providers.diagnostics import run_preflight, run_connectivity_checks
from ai_multicloud_agent.agents.runtime import ReadOnlyAgent
from ai_multicloud_agent.core.approval import (
    ApprovalError,
    approve_mutation as approve_mutation_request,
    create_pending_approval,
    get_approval,
)

console = Console()
cli = typer.Typer(
    name="ai-multicloud-agent",
    help="🚀 AI-MultiCloud-Agent - MCP Server para gerenciamento multi-cloud",
    add_completion=True,
    rich_markup_mode="rich"
)

app = FastAPI(title="AI-MultiCloud-Agent API")
registry = ToolRegistry()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "environment": settings.environment}


@app.get("/health/providers")
@app.get("/health/providers/preflight")
def health_providers_preflight() -> dict:
    """Inspect local SDK/configuration only; this endpoint makes no cloud API calls."""
    return run_preflight()


@app.get("/health/providers/connectivity")
def health_providers_connectivity(
    timeout: int = Query(default=8, ge=1, le=15),
) -> dict:
    """Run bounded, read-only API probes against configured cloud providers."""
    return run_connectivity_checks(timeout=timeout)


@app.get("/tools")
def tools_api() -> dict:
    tool_map = registry.discover_tool_functions()
    return {"tools": tool_map}


@cli.command()
def run(
    host: str = typer.Option("0.0.0.0", "--host", "-h", help="Host para rodar o servidor"),
    port: int = typer.Option(8000, "--port", "-p", help="Porta do servidor MCP"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Modo verbose (mais logs)")
):
    """Inicia o MCP Server com todas as tools registradas."""

    if verbose:
        settings.log_level = "DEBUG"

    console.print(Panel.fit(
        "[bold cyan]AI-MultiCloud-Agent[/bold cyan] [dim]— MCP Server v0.2.0[/dim]\n"
        "Gerenciamento completo de infraestrutura em AWS, Azure, GCP e Oracle OCI",
        title="🚀 Iniciando Servidor",
        border_style="cyan"
    ))

    rprint(f"\n[green]✅ Servidor MCP rodando em:[/green] http://{host}:{port}/mcp/")
    rprint("[yellow]📡 Agentes de IA podem se conectar via Model Context Protocol[/yellow]\n")

    try:
        mcp.run(transport="http", host=host, port=port)
    except KeyboardInterrupt:
        console.print("\n[yellow]🛑 Servidor encerrado pelo usuário.[/yellow]")
    except Exception as e:
        console.print(f"\n[red]❌ Erro fatal: {e}[/red]")
        sys.exit(1)


@cli.command()
def tools(
    category: Optional[str] = typer.Argument(
        None,
        help="Filtrar por categoria (storage, compute, database, networking, iam, serverless, containers, monitoring, kubernetes)"
    )
):
    """Lista todas as tools disponíveis ou filtra por categoria."""
    console.print(Panel.fit(
        "[bold]Ferramentas Disponíveis no MCP Server[/bold]",
        border_style="blue"
    ))

    categories = {
        "storage": "Object Storage, Buckets, Upload/Download",
        "compute": "VMs, Instances, Scaling",
        "database": "RDS, PostgreSQL, Cloud SQL, Autonomous DB",
        "networking": "VPC, VNet, Security Groups, Firewalls",
        "iam": "Users, Roles, Policies, Service Accounts",
        "serverless": "Lambda, Azure Functions, Cloud Functions",
        "containers": "ECS, AKS, GKE, OKE",
        "monitoring": "Alarmes, Alertas, CloudWatch, Monitor",
        "kubernetes": "EKS, AKS, GKE, OKE"
    }

    table = Table(title="Categorias de Tools", show_header=True, header_style="bold cyan")
    table.add_column("Categoria", style="green")
    table.add_column("Descrição", style="dim")

    if category:
        cat_lower = category.lower()
        if cat_lower in categories:
            table.add_row(cat_lower.upper(), categories[cat_lower])
            console.print(table)
            rprint(f"\n[bold green]Use o agente de IA para explorar as tools de {cat_lower.upper()}.[/bold green]")
        else:
            rprint(f"[red]Categoria '{category}' não encontrada.[/red]")
            rprint(f"Categorias disponíveis: {', '.join(categories.keys())}")
    else:
        for cat, desc in categories.items():
            table.add_row(cat.upper(), desc)
        console.print(table)
        rprint("\n[italic]Dica:[/italic] Use [bold]ai-multicloud-agent tools <categoria>[/bold] para mais detalhes.")
    console.print(Panel.fit(
        "[bold cyan]Status do AI-MultiCloud-Agent[/bold cyan]",
        border_style="cyan"
    ))

    table = Table(show_header=True, header_style="bold")
    table.add_column("Configuração", style="cyan")
    table.add_column("Status", style="green")

    table.add_row("MCP Server Name", settings.mcp_server_name)
    table.add_row("Log Level", settings.log_level)

    provider_status = run_preflight()["providers"]
    for provider_name, provider in provider_status.items():
        table.add_row(f"{provider_name.upper()} Preflight", provider["status"])

    console.print(table)


@cli.command()
def version():
    """Mostra a versão do projeto."""
    rprint("[bold cyan]AI-MultiCloud-Agent[/bold cyan] [dim]v0.2.0[/dim]")
    rprint("MCP Server para AI Agents gerenciarem infraestrutura multi-cloud")


@cli.command("ask")
def ask(
    query: str = typer.Argument(..., help="Pergunta em linguagem natural para o agente LLM."),
):
    """Executa o agente LLM com ferramentas MCP somente de leitura."""
    try:
        result = asyncio.run(ReadOnlyAgent().run(query))
    except Exception as error:
        console.print(f"[red]Falha no agente: {type(error).__name__}: {error}[/red]")
        raise typer.Exit(code=1) from error

    console.print(Panel.fit(
        result.get("answer") or "O agente não retornou uma resposta textual.",
        title=f"AI-MultiCloud-Agent — {result['status']}",
        border_style="green" if result["status"] == "completed" else "yellow",
    ))
    console.print_json(data=result)


@cli.command("request-mutation")
def request_mutation(
    tool_name: str = typer.Option(..., "--tool", help="Nome exato da ferramenta MCP."),
    arguments_json: str = typer.Option("{}", "--arguments-json", help="Argumentos JSON exatos da operação."),
    reason: str = typer.Option(..., "--reason", help="Justificativa para a operação."),
    ttl_minutes: int = typer.Option(15, "--ttl-minutes", min=1, max=60),
):
    """Cria uma solicitação pendente; não autoriza nem executa a operação."""
    try:
        arguments = json.loads(arguments_json)
        if not isinstance(arguments, dict):
            raise ApprovalError("--arguments-json precisa conter um objeto JSON.")
        request = create_pending_approval(
            tool_name=tool_name,
            arguments=arguments,
            reason=reason,
            ttl_minutes=ttl_minutes,
        )
    except (json.JSONDecodeError, ApprovalError) as error:
        raise typer.BadParameter(str(error)) from error

    console.print(Panel.fit(
        f"[bold]Solicitação pendente[/bold]\n"
        f"Tool: {tool_name}\n"
        f"Approval ID: [cyan]{request['approval_id']}[/cyan]\n"
        f"Expira em: {ttl_minutes} minuto(s)\n"
        f"Motivo: {reason}\n"
        f"Argumentos: {json.dumps(arguments, ensure_ascii=False, sort_keys=True)}",
        title="Mutation approval",
        border_style="yellow",
    ))
    rprint("A operação ainda NÃO está autorizada. Revise os dados e execute approve-mutation.")


@cli.command("approve-mutation")
def approve_mutation(
    approval_id: str = typer.Argument(..., help="ID retornado por request-mutation."),
    operator: str = typer.Option(..., "--operator", help="Identificação declarada do operador."),
    confirm: bool = typer.Option(False, "--confirm", help="Confirma explicitamente a aprovação após revisar tool e argumentos."),
):
    """Aprova uma solicitação específica após revisão humana explícita."""
    request = get_approval(approval_id)
    if request is None:
        raise typer.BadParameter("Solicitação de aprovação não encontrada.")

    arguments = json.loads(request["arguments_json"])["arguments"]
    console.print(Panel.fit(
        f"[bold]Revisar antes de aprovar[/bold]\n"
        f"Tool: {request['tool_name']}\n"
        f"Argumentos: {json.dumps(arguments, ensure_ascii=False, sort_keys=True)}\n"
        f"Motivo: {request['reason']}\n"
        f"Expira em: {request['expires_at']}",
        title="Operator review",
        border_style="yellow",
    ))
    if not confirm:
        raise typer.BadParameter("A aprovação exige revisão humana e a opção explícita --confirm.")

    try:
        approved = approve_mutation_request(approval_id=approval_id, operator=operator)
    except ApprovalError as error:
        raise typer.BadParameter(str(error)) from error

    rprint(
        f"[bold green]Aprovado[/bold green] por {approved['approved_by']}. "
        "O approval_id é de uso único e está vinculado ao nome da ferramenta e aos argumentos exatos."
    )


if __name__ == "__main__":
    cli()
