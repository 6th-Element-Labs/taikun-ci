#!/usr/bin/env python3
"""Install Taikun CI in a fresh, dedicated, billed Google Cloud project."""
import argparse
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent
REGISTRY = "taikun-ci"
SECRET = "ci-github-app"
ROLE = "taikunCiExecutionRead"


def dollars(value):
    try:
        micros = Decimal(value) * 1_000_000
        if not micros.is_finite() or micros <= 0 or micros != micros.to_integral_value():
            raise ValueError
        return int(micros)
    except (InvalidOperation, ValueError):
        raise argparse.ArgumentTypeError("Use a positive USD amount with at most six decimal places")


def command(*args):
    return subprocess.check_output(args, text=True).strip()


def repository_policy(repo, approved_blob):
    if repo.get("private") is not True or type(repo.get("id")) is not int or repo["id"] <= 0:
        raise ValueError("The initial repository must be private")
    if not re.fullmatch(r"[0-9a-f]{40}", approved_blob) or approved_blob == "0" * 40:
        raise ValueError("Use the reviewed, committed workflow blob SHA")
    return {repo["full_name"]: {"id": repo["id"], "workflow_blobs": [approved_blob],
                               "pr_admission_blobs": [approved_blob],
                               "events": ["pull_request", "merge_group"],
                               "run_job": "taikun-ci-runner", "pr_run_job": "taikun-ci-runner-pr"}}


def write_private(path, value):
    rendered = json.dumps(value, indent=2) + "\n"
    with open(path, "x", opener=lambda name, flags: os.open(name, flags, 0o600)) as handle:
        handle.write(rendered)


def install(args):
    def g(*parts):
        return command("gcloud", *parts, "--project", args.project, "--quiet")

    repo = json.loads(command("gh", "api", "repos/" + args.repo))
    policies = repository_policy(repo, args.workflow_sha)
    if getattr(args, "expected_repo_id", repo["id"]) != repo["id"]:
        raise ValueError("The approved repository identity has changed")
    workflow_path = "repos/" + repo["full_name"] + "/contents/.github/workflows/private-ci.yml"
    workflow = json.loads(command("gh", "api", workflow_path + "?ref=" + quote(repo["default_branch"], safe="")))
    if workflow.get("sha") != args.workflow_sha:
        raise ValueError("The reviewed workflow blob does not match the repository default branch")
    app_file = args.app_secret_file.resolve()
    config_dir = args.config_dir.resolve()
    if app_file.is_relative_to(ROOT) or config_dir.is_relative_to(ROOT):
        raise ValueError("Keep the App secret and private configuration outside this checkout")
    if app_file.stat().st_mode & 0o077:
        raise ValueError("Restrict the App secret file to its owner (chmod 600)")
    with app_file.open() as handle:
        app = json.load(handle)
    if not all(isinstance(app.get(key), str) and app[key].strip() for key in ("client_id", "pem", "webhook_secret")):
        raise ValueError("App secret needs client_id, pem and webhook_secret strings")
    del app
    if args.monthly_usd < args.daily_usd:
        raise ValueError("The monthly limit must be at least the daily limit")
    if config_dir.exists() and any(config_dir.iterdir()):
        raise ValueError("Use a new empty private configuration directory for a first install")
    # No automatic project creation or billing-account changes. No existing
    # controller or runner is replaced by this first-install command.
    if g("projects", "describe", args.project, "--format=value(projectId)") != args.project:
        raise ValueError("Selected Google Cloud project does not match")
    g("services", "enable", "run.googleapis.com", "artifactregistry.googleapis.com", "secretmanager.googleapis.com",
      "storage.googleapis.com", "monitoring.googleapis.com", "logging.googleapis.com")
    for kind in ("jobs", "services"):
        existing = json.loads(g("run", kind, "list", "--region", args.region, "--format=json"))
        if any(row.get("metadata", {}).get("name", "").startswith("taikun-ci-") for row in existing):
            raise ValueError("Existing CI resources found; use the existing-installation guide")
    bucket = args.project + "-ci-receipts"
    builder = "ci-image-prep@" + args.project + ".iam.gserviceaccount.com"
    controller = "ci-controller@" + args.project + ".iam.gserviceaccount.com"
    runner = "ci-runner@" + args.project + ".iam.gserviceaccount.com"
    config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private(config_dir / "repositories.json", policies)
    write_private(config_dir / "budget.json", {"default": {"scope": "all", "daily_micros": args.daily_usd,
                                                           "monthly_micros": args.monthly_usd}})
    g("artifacts", "repositories", "create", REGISTRY, "--repository-format=docker", "--location", args.region, "--immutable-tags")
    g("storage", "buckets", "create", "gs://" + bucket, "--location", args.region,
      "--uniform-bucket-level-access", "--public-access-prevention")
    for name in ("ci-image-prep", "ci-controller", "ci-runner"):
        g("iam", "service-accounts", "create", name)
    g("artifacts", "repositories", "add-iam-policy-binding", REGISTRY, "--location", args.region,
      "--member=serviceAccount:" + builder, "--role=roles/artifactregistry.writer")
    for role, prefixes in (("roles/storage.objectCreator", ("stock-runner-admissions", "ci-budget-counters")),
                           ("roles/storage.objectViewer", ("stock-runner-admissions/executions", "ci-budget-counters"))):
        for prefix in prefixes:
            condition = (f"expression=resource.name.startsWith('projects/_/buckets/{bucket}/objects/{prefix}/'),"
                         f"title={role.rsplit('.', 1)[-1]}-{prefix.replace('/', '-')}")
            g("storage", "buckets", "add-iam-policy-binding", "gs://" + bucket,
              "--member=serviceAccount:" + controller, "--role=" + role, "--condition=" + condition)
    g("iam", "roles", "create", ROLE, "--title=CI execution read", "--permissions=run.executions.get", "--stage=GA")
    g("secrets", "create", SECRET, "--data-file=" + str(app_file))
    g("secrets", "add-iam-policy-binding", SECRET, "--member=serviceAccount:" + controller,
      "--role=roles/secretmanager.secretAccessor")
    print("Preparing two pinned images in a disposable Cloud Run Job…", flush=True)
    output = command(sys.executable, str(ROOT / "prepare-images.py"), "--project", args.project, "--region", args.region,
                     "--registry", REGISTRY, "--builder-service-account", builder, "--apply")
    images = {}
    for line in output.splitlines():
        match = re.fullmatch(r"(.+/(runner|controller)@sha256:[0-9a-f]{64})", line.strip())
        if match:
            images[match[2]] = match[1]
    if set(images) != {"runner", "controller"}:
        raise RuntimeError("Image preparation did not return both immutable references")
    write_private(config_dir / "images.json", images)
    endpoint = command(sys.executable, str(ROOT / "deploy.py"), "--project", args.project, "--region", args.region,
                  "--bucket", bucket, "--runner-service-account", runner, "--controller-service-account", controller,
                  "--app-secret", SECRET, "--runner-image", images["runner"], "--controller-image", images["controller"],
                  "--repositories", str(config_dir / "repositories.json"), "--budget", str(config_dir / "budget.json"),
                  "--cpu-rate", str(args.cpu_rate), "--memory-rate", str(args.memory_rate), "--apply")
    print(endpoint)
    print("Private configuration:", config_dir)
    print("Set the GitHub App webhook to the printed URL, then qualify a synthetic private PR.")
    return endpoint.splitlines()[-1].strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, help="Existing dedicated billed GCP project")
    parser.add_argument("--region", default="us-central1")
    parser.add_argument("--repo", required=True, help="Initial private ORG/REPO")
    parser.add_argument("--workflow-sha", required=True, help="Reviewed committed Git blob SHA")
    parser.add_argument("--app-secret-file", required=True, type=Path)
    parser.add_argument("--config-dir", required=True, type=Path)
    parser.add_argument("--daily-usd", type=dollars, default=5_000_000)
    parser.add_argument("--monthly-usd", type=dollars, default=50_000_000)
    parser.add_argument("--cpu-rate", type=int, default=18, help="Micro USD per vCPU-second")
    parser.add_argument("--memory-rate", type=int, default=2, help="Micro USD per GiB-second")
    parser.add_argument("--apply", action="store_true", help="Create resources in the named project")
    args = parser.parse_args()
    if (not all(re.fullmatch(r"[a-z0-9-]+", value) for value in (args.project, args.region))
            or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo)
            or not re.fullmatch(r"[0-9a-f]{40}", args.workflow_sha)
            or args.cpu_rate <= 0 or args.memory_rate <= 0):
        parser.error("Invalid project, repository, SHA, region or price")
    if not args.apply:
        print(f"Dry run: install in {args.project}/{args.region} for {args.repo}, "
              f"USD {args.daily_usd / 1_000_000:g}/day and {args.monthly_usd / 1_000_000:g}/month. "
              "No cloud or GitHub resources changed. Add --apply after reviewing docs/setup.md.")
        return
    install(args)


if __name__ == "__main__":
    main()
