"""Taikun CI package commands."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

from . import guided, install, review, selector, verification

ROOT = Path(__file__).resolve().parent


def initialize(directory):
    directory = Path(directory).resolve()
    sources = {".github/workflows/private-ci.yml": ROOT / "examples/private-ci.yml",
               "ci/test.sh": ROOT / "examples/ci/test.sh"}
    for name in sources:
        path = directory / name
        if path.exists() or path.is_symlink() or not path.resolve().is_relative_to(directory):
            raise ValueError(f"Existing or out-of-directory file: {name}")
    for name, source in sources.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as handle:
            handle.write(source.read_bytes())
    return list(sources)


def verify_run(repo, run_id):
    """Read native private GitHub evidence without inspecting job logs."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) or any(p in (".", "..") for p in repo.split("/")) or type(run_id) is not int or run_id <= 0:
        raise ValueError("Provide an exact ORG/REPO and positive native run ID")
    actual = guided.get_json("gh", "api", "repos/" + repo)
    if actual.get("private") is not True or actual.get("full_name", "").lower() != repo.lower():
        raise ValueError("The selected repository must be private")
    base = f"repos/{repo}/actions/runs/{run_id}"
    run = guided.get_json("gh", "api", base)
    timing = guided.get_json("gh", "api", base + "/timing")
    pages = guided.get_json("gh", "api", base + "/jobs?per_page=100&filter=latest", "--paginate", "--slurp")
    jobs = [job for page in pages for job in page["jobs"]]
    private = bool(jobs) and all({"self-hosted", "taikun-cloud-run"}.issubset(job.get("labels", [])) for job in jobs)
    return {"repository": actual["full_name"], "run_id": run_id, "head_sha": run.get("head_sha"),
            "event": run.get("event"), "status": run.get("status"), "conclusion": run.get("conclusion"),
            "jobs": len(jobs), "all_private_runner_labels": private, "zero_hosted_billable_usage": timing.get("billable") == {},
            "all_jobs_passed": bool(jobs) and all(job.get("conclusion") == "success" for job in jobs)}


def target_from_args(args):
    project = args.project or input("Dedicated billed GCP project ID: ").strip()
    repo = args.repo or input("Synthetic private GitHub repository (ORG/REPO): ").strip()
    return guided.Target(project, repo, args.region, args.daily_usd, args.monthly_usd, args.workflow_sha, args.cpu_rate, args.memory_rate)


def add_target_options(parser):
    parser.add_argument("--project")
    parser.add_argument("--repo")
    parser.add_argument("--region", default="us-central1")
    parser.add_argument("--workflow-sha", help="Explicitly reviewed blob for a customized workflow; the stock workflow is detected automatically")
    parser.add_argument("--daily-usd", type=install.dollars, default=5_000_000)
    parser.add_argument("--monthly-usd", type=install.dollars, default=50_000_000)
    parser.add_argument("--cpu-rate", type=int, default=18)
    parser.add_argument("--memory-rate", type=int, default=2)


def main():
    # Preserve the manual installer and cost report's existing command-line options.
    if len(sys.argv) > 1 and sys.argv[1] in ("install", "report", "deploy", "prepare-images"):
        script = {"install": "install.py", "report": "report-cost.py", "deploy": "deploy.py", "prepare-images": "prepare-images.py"}[sys.argv[1]]
        raise SystemExit(subprocess.call([sys.executable, str(ROOT / script), *sys.argv[2:]]))
    parser = argparse.ArgumentParser(prog="taikun-ci", description=__doc__)
    parser.add_argument("--version", action="version", version="Taikun CI 0.3.1")
    sub = parser.add_subparsers(dest="command", required=True)
    setup = sub.add_parser("setup", help="Guided first installation with GitHub owner approval")
    add_target_options(setup)
    setup.add_argument("--plan", action="store_true", help="Read-only preflight, without opening an App registration")
    init = sub.add_parser("init", help="Copy the stock synthetic workflow and test script into your checkout")
    init.add_argument("--directory", default=".")
    status = sub.add_parser("status", help="Inspect local guided setup status")
    status.add_argument("--project", required=True)
    verify = sub.add_parser("verify", help="Read exact private GitHub run and hosted-billing metadata")
    verify.add_argument("--repo", required=True)
    verify.add_argument("--run-id", required=True, type=int)
    select = sub.add_parser("select", help="Advisory lane selection from exact Git commits")
    select.add_argument("--directory", default=".")
    select.add_argument("--base", required=True)
    select.add_argument("--head", required=True)
    select.add_argument("--contract", required=True, type=Path)
    select.add_argument("--model", action="store_true", help="Use the configured subscription-only LiteLLM Codex relay")
    select.add_argument("--decision", type=Path, help="Replay a recorded model decision")
    review_args = sub.add_parser("review", help="Review a pinned change against approved rules on demand")
    review_args.add_argument("--directory", default=".")
    review_args.add_argument("--base", required=True)
    review_args.add_argument("--head", required=True)
    review_args.add_argument("--rule", action="append", required=True, help="Approved base file or file:START-END")
    review_args.add_argument("--context", action="append", default=[], help="Head source file or file:START-END")
    review_args.add_argument("--model", required=True)
    review_args.add_argument("--auto-context", action="store_true", help="Discover bounded rule excerpts and related source from pinned Git objects")
    once = sub.add_parser("verify-once", help="Execute one disposable pinned-source predicate")
    once.add_argument("--directory", default=".")
    once.add_argument("--base", required=True)
    once.add_argument("--head", required=True)
    once.add_argument("--plan", type=Path, required=True)
    replay = sub.add_parser("replay", help="Compare recorded lane proposals with historical settled jobs")
    replay.add_argument("--observations", required=True, type=Path)
    replay.add_argument("--decisions", required=True, type=Path)
    sub.add_parser("mcp", help="Start the local stdio MCP server")
    for name, description in (("install", "Manual first installer"), ("deploy", "Deploy reviewed runner manifests"), ("prepare-images", "Prepare pinned images"), ("report", "Compute cost report")):
        sub.add_parser(name, help=description)
    args = parser.parse_args()
    try:
        if args.command == "init":
            print("Created:", ", ".join(initialize(args.directory)))
            print("Review and commit the two files in a synthetic private repository. Keep Actions disabled during setup.")
        elif args.command == "setup":
            target = target_from_args(args)
            if args.plan:
                print(json.dumps(guided.preflight(target), indent=2))
            else:
                guided.run_setup(target)
        elif args.command == "status":
            print(json.dumps(guided.status(args.project), indent=2))
        elif args.command == "verify":
            print(json.dumps(verify_run(args.repo, args.run_id), indent=2))
        elif args.command == "select":
            evidence = selector.collect(args.directory, args.base, args.head, json.loads(args.contract.read_text()))
            if args.model and args.decision:
                raise ValueError("Choose live model or recorded decision")
            result = selector.recommend(evidence) if args.model else selector.decide(evidence, json.loads(args.decision.read_text()) if args.decision else None)
            print(json.dumps(result, indent=2))
        elif args.command == "review":
            print(json.dumps(review.review(args.directory, args.base, args.head, args.rule, args.context, args.model, args.auto_context), indent=2))
        elif args.command == "verify-once":
            print(json.dumps(verification.verify_once(args.directory, args.base, args.head, json.loads(args.plan.read_text())), indent=2))
        elif args.command == "replay":
            print(json.dumps(selector.replay(json.loads(args.observations.read_text()), json.loads(args.decisions.read_text())), indent=2))
        elif args.command == "mcp":
            from .mcp_server import server
            server.run(transport="stdio")
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Taikun CI: {exc}\n")


if __name__ == "__main__":
    main()
