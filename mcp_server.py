"""Local Taikun CI MCP server. Owner approval stays in the local browser."""
from decimal import Decimal
import subprocess
import sys
import time

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from . import guided, install, review, verification
from .cli import verify_run

server = MCPServer("Taikun CI", instructions=(
    "Use only the customer's dedicated billed CI project and synthetic private GitHub repository. "
    "Preflight before starting guided setup. The owner reviews the exact project, workflow and GitHub App in the local browser. "
    "Setup preserves native release gates and keeps GitHub Actions disabled until the owner configures a zero hosted-usage budget. "
    "No tool returns credentials or runs arbitrary commands."))


def target(project, repo, region, daily_usd, monthly_usd, workflow_sha, cpu_rate, memory_rate):
    return guided.Target(project, repo, region, install.dollars(str(daily_usd)), install.dollars(str(monthly_usd)), workflow_sha, cpu_rate, memory_rate)


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def plan_setup(project: str, repo: str, region: str = "us-central1", daily_usd: str = "5", monthly_usd: str = "50", workflow_sha: str | None = None, cpu_rate: int = 18, memory_rate: int = 2) -> dict:
    """Validate an existing billed project, private repo, disabled Actions, and exact reviewed workflow. Read only."""
    return guided.preflight(target(project, repo, region, daily_usd, monthly_usd, workflow_sha, cpu_rate, memory_rate))


@server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True))
def begin_setup(project: str, repo: str, region: str = "us-central1", daily_usd: str = "5", monthly_usd: str = "50", workflow_sha: str | None = None, cpu_rate: int = 18, memory_rate: int = 2) -> dict:
    """Start the guided installer for an exact synthetic private repo. Deployment waits for local owner approval and verified App installation."""
    selected = target(project, repo, region, daily_usd, monthly_usd, workflow_sha, cpu_rate, memory_rate)
    plan = guided.preflight(selected)
    if selected.state_dir.exists():
        raise ValueError("A setup already exists for this project; read setup_status or follow manual recovery")
    args = [sys.executable, "-m", "taikun_ci", "setup", "--project", selected.project, "--repo", plan["repo"],
            "--region", selected.region, "--workflow-sha", plan["workflow_sha"], "--daily-usd", str(Decimal(selected.daily_micros)/1_000_000),
            "--monthly-usd", str(Decimal(selected.monthly_micros)/1_000_000),
            "--cpu-rate", str(selected.cpu_rate), "--memory-rate", str(selected.memory_rate)]
    process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    for _ in range(10):
        state = guided.status(selected.project)
        if state["phase"] != "not_started":
            return state
        if process.poll() is not None:
            return {"phase": "failed", "message": "Guided setup exited before starting. Run taikun-ci setup locally to diagnose preflight."}
        time.sleep(0.2)
    return {"phase": "starting", "project": selected.project, "repo": plan["repo"], "message": "Review and create the App in the local browser. Call setup_status for progress."}


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def setup_status(project: str) -> dict:
    """Read the local guided setup phase. This never exposes App keys or provider tokens."""
    return guided.status(project)


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def verify_private_run(repo: str, run_id: int) -> dict:
    """Read native GitHub run results, private runner labels, exact SHA and hosted billing status."""
    return verify_run(repo, run_id)


@server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
def review_rules(directory: str, base: str, head: str, rules: list[str], model: str,
                 context: list[str] | None = None, auto_context: bool = False) -> dict:
    """On explicit request, send pinned evidence to the configured subscription-only gateway and return one private report."""
    return review.review(directory, base, head, rules, context or [], model, auto_context)

@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def verify_once(directory: str, base: str, head: str, plan: dict) -> dict:
    """Run one explicit source predicate and discard temporary input. It never executes project code."""
    return verification.verify_once(directory, base, head, plan)
