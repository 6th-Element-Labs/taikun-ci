#!/usr/bin/env python3
"""Deploy the stock one-use runner jobs and signed webhook controller."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile

RUNNER_SCRIPT = '''set -eu
cd /home/runner
config="${JIT_CONFIG:?missing one-use runner configuration}"
unset JIT_CONFIG
printf '#!/bin/sh\\ntouch /tmp/ci-job-started\\n' >/tmp/ci-job-hook.sh
chmod 700 /tmp/ci-job-hook.sh
export ACTIONS_RUNNER_HOOK_JOB_STARTED=/tmp/ci-job-hook.sh
./run.sh --jitconfig "$config" &
runner=$!
(sleep 120; if ! test -e /tmp/ci-job-started; then kill -TERM "$runner" 2>/dev/null || true; fi) &
watchdog=$!
trap 'kill "$watchdog" 2>/dev/null || true' EXIT
trap 'kill -TERM "$runner" 2>/dev/null || true; exit 143' TERM INT
wait "$runner"
'''


def manifests(a, namespace, policies, budgets):
    profiles = {"taikun-ci-runner": (2, 8, 1800), "taikun-ci-runner-pr": (1, 4, 600)}
    # Rates in micro USD per second. They must match the selected region's
    # current gross Cloud Run Jobs list pricing.
    if a.cpu_rate <= 0 or a.memory_rate <= 0:
        raise ValueError("Positive whole-microdollar prices are required")
    budgets["unit_rates"] = {"cpu": a.cpu_rate, "memory": a.memory_rate}
    budgets["profiles"] = {name: {"rate_micros_per_second": cpu*a.cpu_rate + ram*a.memory_rate,
                                  "timeout_seconds": duration, "startup_buffer_seconds": 120}
                           for name, (cpu, ram, duration) in profiles.items()}
    if "default" not in budgets:
        raise ValueError("A default CI spending limit is required")
    if any(scope.get("mode", "enforce") != "enforce" for scope in [budgets["default"], *budgets.get("repositories", {}).values()]):
        raise ValueError("The installer requires enforced spending limits")
    for scope in [budgets["default"], *budgets.get("repositories", {}).values()]:
        if not re.fullmatch(r"[a-z0-9-]{1,40}", scope.get("scope", "")) or any(type(scope.get(k)) is not int or scope[k] < 0 for k in ("daily_micros", "monthly_micros")):
            raise ValueError("Invalid spending scope or ceiling")
    for _, policy in policies.items():
        if type(policy.get("id")) is not int or policy["id"] <= 0 or not policy.get("workflow_blobs") or any(not re.fullmatch(r"[0-9a-f]{40}", blob) for blob in policy["workflow_blobs"]):
            raise ValueError("Every repository needs its exact numeric ID and approved workflow blob")
        for profile in [policy.get("run_job", "taikun-ci-runner"), policy.get("pr_run_job", "taikun-ci-runner-pr"), *policy.get("lane_run_jobs", {}).values()]:
            if profile not in profiles:
                raise ValueError("Unrecognized runner job profile")
    jobs = {}
    for name, (cpu, ram, duration) in profiles.items():
        jobs[name] = {"apiVersion": "run.googleapis.com/v1", "kind": "Job", "metadata": {"name": name, "namespace": namespace},
                      "spec": {"template": {"spec": {"taskCount": 1, "parallelism": 1, "template": {"spec": {
                          "serviceAccountName": a.runner_service_account, "timeoutSeconds": str(duration), "maxRetries": 0,
                          "containers": [{"name": "runner", "image": a.runner_image, "command": ["/bin/bash"],
                                          "args": ["-c", RUNNER_SCRIPT], "resources": {"limits": {"cpu": str(cpu), "memory": f"{ram}Gi"}}}]}}}}}}
    settings = {"PROJECT": a.project, "REGION": a.region, "BUCKET": a.bucket, "RUN_JOB": "taikun-ci-runner",
                "RUN_JOBS": json.dumps(list(profiles)), "REPOSITORIES": json.dumps(policies), "CI_BUDGET_POLICY": json.dumps(budgets)}
    service = {"apiVersion": "serving.knative.dev/v1", "kind": "Service",
               "metadata": {"name": "taikun-ci-starter", "namespace": namespace},
               "spec": {"template": {"metadata": {"annotations": {"autoscaling.knative.dev/minScale": "0", "autoscaling.knative.dev/maxScale": "8"}},
                                      "spec": {"serviceAccountName": a.controller_service_account, "containerConcurrency": 8, "timeoutSeconds": 60,
                                               "containers": [{"image": a.controller_image, "command": ["python3"], "args": ["/starter.py"],
                                                               "ports": [{"containerPort": 8080}],
                                                               "resources": {"limits": {"cpu": "1", "memory": "512Mi"}},
                                                               "env": [{"name": k, "value": v} for k,v in settings.items()],
                                                               "volumeMounts": [{"name": "github-app", "mountPath": "/secrets/github"}]}],
                                               "volumes": [{"name": "github-app", "secret": {"secretName": a.app_secret,
                                                                                              "items": [{"key": str(a.secret_version), "path": "app.json"}]}}]}}}}
    return jobs, service


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ("project", "bucket", "runner-service-account", "controller-service-account", "app-secret", "runner-image", "controller-image", "repositories", "budget"):
        p.add_argument("--"+flag, required=True)
    p.add_argument("--region", default="us-central1")
    p.add_argument("--secret-version", type=int, default=1)
    p.add_argument("--cpu-rate", type=int, default=18, help="Micro USD per vCPU-second at the selected region's gross Jobs rate")
    p.add_argument("--memory-rate", type=int, default=2, help="Micro USD per GiB-second at the selected region's gross Jobs rate")
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    if not all(re.fullmatch(r"[a-z0-9-]+", value) for value in (a.project,a.region,a.bucket)):
        p.error("Invalid project, region or bucket")
    if any(not re.fullmatch(r".+@sha256:[0-9a-f]{64}", image) for image in (a.runner_image,a.controller_image)):
        p.error("Use immutable image digests")
    if a.runner_service_account == a.controller_service_account:
        p.error("The runner and controller must use separate service identities")
    if any(not account.endswith("@"+a.project+".iam.gserviceaccount.com") for account in (a.runner_service_account,a.controller_service_account)):
        p.error("Service identities must be in the selected project")
    policies = json.loads(Path(a.repositories).read_text())
    budgets = json.loads(Path(a.budget).read_text())
    jobs, service = manifests(a, a.project, policies, budgets)
    if not a.apply:
        print(json.dumps({"jobs": jobs, "service": service}, indent=2))
        return
    def g(*args):
        return subprocess.check_output(["gcloud", *args, "--project", a.project, "--quiet"], text=True).strip()
    role = "projects/" + a.project + "/roles/taikunCiExecutionRead"
    execution_role = json.loads(g("iam", "roles", "describe", "taikunCiExecutionRead", "--format=json"))
    if execution_role.get("includedPermissions") != ["run.executions.get"] or execution_role.get("deleted"):
        raise ValueError("Create the exact CI execution-read role described in docs/setup.md")
    number = g("projects", "describe", a.project, "--format=value(projectNumber)")
    jobs, service = manifests(a, number, policies, budgets)
    with tempfile.TemporaryDirectory() as tmp:
        for name, manifest in jobs.items():
            path = Path(tmp)/f"{name}.json"
            path.write_text(json.dumps(manifest))
            g("run", "jobs", "replace", str(path), "--region", a.region)
            g("run", "jobs", "add-iam-policy-binding", name, "--region", a.region,
              "--role=roles/run.jobsExecutorWithOverrides", f"--member=serviceAccount:{a.controller_service_account}")
            g("run", "jobs", "add-iam-policy-binding", name, "--region", a.region,
              f"--role={role}", f"--member=serviceAccount:{a.controller_service_account}")
        path = Path(tmp)/"service.json"
        path.write_text(json.dumps(service))
        g("run", "services", "replace", str(path), "--region", a.region)
    # The signed GitHub webhook needs public HTTPS transport. This stock
    # Cloud Run setting also works with domain-restricted IAM sharing.
    g("run", "services", "update", "taikun-ci-starter", "--region", a.region,
      "--no-invoker-iam-check")
    print(g("run", "services", "describe", "taikun-ci-starter", "--region", a.region, "--format=value(status.url)") + "/github")


if __name__ == "__main__":
    main()
