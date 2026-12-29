#!/usr/bin/env python3
"""Assemble stock runner and open controller images in a disposable Cloud Run Job."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import time

PYTHON_BASE = "docker.io/library/python@sha256:b22e52bebdec5808415a214c52d9d46018095cdd48f998fb547ff481e5c8bbba"
PLAYWRIGHT = "mcr.microsoft.com/playwright@sha256:d8e0bdf35da90942fc8f97a65fa7f1969200ccd916ec0fd78780d80d9b81e07b"
CRANE_SHA = "0ab7a1d6932a213aed964ce97666c3077fe691c8606413674a8b3e0b9ec4cda0"
RUNNER_SHA = "54f810059f43463d2caf9d57fec2fc04fab8f57fd207c6d77be57ff7f07ba11f"


def recipe(registry, tag, source):
    encoded = base64.b64encode(source).decode("ascii")
    source_sha = hashlib.sha256(source).hexdigest()
    return f'''set -euo pipefail
command -v python3 curl openssl tar sha256sum >/dev/null
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
curl -fsSL --retry 3 https://github.com/google/go-containerregistry/releases/download/v0.22.1/go-containerregistry_Linux_x86_64.tar.gz -o crane.tgz
printf '%s  crane.tgz\\n' {CRANE_SHA} | sha256sum -c -
tar -xzf crane.tgz crane
export DOCKER_CONFIG="$work/docker"
mkdir -p "$DOCKER_CONFIG"
curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])' | ./crane auth login {shlex.quote(registry.split('/')[0])} -u oauth2accesstoken --password-stdin
curl -fsSL --retry 3 https://github.com/actions/runner/releases/download/v2.339.1/actions-runner-linux-x64-2.339.1.tar.gz -o runner.tgz
printf '%s  runner.tgz\\n' {RUNNER_SHA} | sha256sum -c -
mkdir -p layer/home/runner
tar -xzf runner.tgz -C layer/home/runner
tar --numeric-owner --owner=1000 --group=1000 -czf runner-layer.tgz -C layer home
./crane mutate --platform linux/amd64 --append runner-layer.tgz --user 1000:1000 --workdir /home/runner --env HOME=/home/runner --env RUNNER_MANUALLY_TRAP_SIG=1 --env ACTIONS_RUNNER_PRINT_LOG_TO_STDOUT=0 --tag {shlex.quote(registry+'/runner:'+tag)} {PLAYWRIGHT}
rm -rf layer
mkdir layer
printf '%s' '{encoded}' | base64 -d > layer/starter.py
printf '%s  layer/starter.py\\n' {source_sha} | sha256sum -c -
tar --numeric-owner --owner=0 --group=0 -czf starter-layer.tgz -C layer starter.py
./crane mutate --platform linux/amd64 --append starter-layer.tgz --tag {shlex.quote(registry+'/controller:'+tag)} {PYTHON_BASE}
printf 'Runner: %s\\nController: %s\\n' "$(./crane digest {shlex.quote(registry+'/runner:'+tag)})" "$(./crane digest {shlex.quote(registry+'/controller:'+tag)})"
'''


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project", required=True)
    p.add_argument("--region", default="us-central1")
    p.add_argument("--registry", default="taikun-ci")
    p.add_argument("--builder-service-account", required=True)
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    if not all(re.fullmatch(r"[a-z0-9-]+", value) for value in (a.project,a.region,a.registry)):
        p.error("Invalid project, region or registry")
    if not a.builder_service_account.endswith("@"+a.project+".iam.gserviceaccount.com"):
        p.error("Builder identity must belong to the selected project")
    source = Path(__file__).with_name("starter.py").read_bytes()
    tag = hashlib.sha256(source).hexdigest()[:12] + "-" + str(int(time.time()))
    registry = f"{a.region}-docker.pkg.dev/{a.project}/{a.registry}"
    job = "taikun-ci-image-prep"
    script = recipe(registry, tag, source)
    print(f"Image preparation: {registry}/runner:{tag} and {registry}/controller:{tag}")
    if not a.apply:
        print("Dry run. No cloud resources changed. Add --apply to create and execute the disposable preparation job.")
        return
    def g(*args):
        return subprocess.check_output(["gcloud", *args, "--project", a.project, "--quiet"], text=True).strip()
    number = g("projects", "describe", a.project, "--format=value(projectNumber)")
    manifest = {"apiVersion": "run.googleapis.com/v1", "kind": "Job", "metadata": {"name": job, "namespace": number},
                "spec": {"template": {"spec": {"taskCount": 1, "parallelism": 1, "template": {"spec": {
                    "serviceAccountName": a.builder_service_account, "timeoutSeconds": "900", "maxRetries": 0,
                    "containers": [{"name": "prepare", "image": PYTHON_BASE, "command": ["/bin/bash"],"args": ["-c", script],
                                    "resources": {"limits": {"cpu": "2", "memory": "4Gi"}}}]}}}}}}
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)/"job.json"
        path.write_text(json.dumps(manifest))
        g("run", "jobs", "replace", str(path), "--region", a.region)
    g("run", "jobs", "execute", job, "--region", a.region, "--wait")
    for kind in ("runner", "controller"):
        digest = g("artifacts", "docker", "images", "describe", f"{registry}/{kind}:{tag}", "--format=value(image_summary.fully_qualified_digest)")
        if "@sha256:" not in digest:
            raise RuntimeError("Expected immutable image digest")
        print(digest)
    g("run", "jobs", "delete", job, "--region", a.region)


if __name__ == "__main__":
    main()
