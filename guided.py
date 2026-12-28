"""A local, owner-approved GitHub App manifest and first-install flow."""
import base64
from dataclasses import dataclass
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import time
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import Request, urlopen
import webbrowser

from . import install

ROOT = Path(__file__).resolve().parent
GITHUB = "https://api.github.com"
PERMISSIONS = {"administration": "write", "actions": "read", "contents": "read"}
WORKFLOW = ".github/workflows/private-ci.yml"


@dataclass(frozen=True)
class Target:
    project: str
    repo: str
    region: str = "us-central1"
    daily_micros: int = 5_000_000
    monthly_micros: int = 50_000_000
    workflow_sha: str | None = None
    cpu_rate: int = 18
    memory_rate: int = 2

    def validate(self):
        if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", self.project):
            raise ValueError("Provide a valid GCP project ID")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", self.repo) or any(p in (".", "..") for p in self.repo.split("/")):
            raise ValueError("Provide the exact ORG/REPO")
        if not re.fullmatch(r"[a-z0-9-]+", self.region):
            raise ValueError("Provide a valid region")
        if self.workflow_sha is not None and not re.fullmatch(r"[0-9a-f]{40}", self.workflow_sha):
            raise ValueError("Provide a reviewed Git blob SHA")
        if not 0 < self.daily_micros <= self.monthly_micros or min(self.cpu_rate, self.memory_rate) <= 0:
            raise ValueError("Provide positive spending limits and regional prices")

    @property
    def state_dir(self):
        self.validate()
        return Path.home() / ".config" / "taikun-ci" / self.project


def get_json(*args):
    return json.loads(install.command(*args))


def preflight(target):
    """Read only. Require a private initial repo and an already billed project."""
    target.validate()
    project = get_json("gcloud", "projects", "describe", target.project, "--format=json")
    billing = get_json("gcloud", "billing", "projects", "describe", target.project, "--format=json")
    if project.get("projectId") != target.project or billing.get("billingEnabled") is not True:
        raise ValueError("The selected project must exist and have billing enabled")
    number = str(project.get("projectNumber", ""))
    if not number.isdigit():
        raise ValueError("Cloud project number unavailable")
    repo = get_json("gh", "api", "repos/" + target.repo)
    if repo.get("private") is not True or repo.get("full_name", "").lower() != target.repo.lower() or type(repo.get("id")) is not int:
        raise ValueError("Select your synthetic private GitHub repository")
    workflow = get_json("gh", "api", f"repos/{repo['full_name']}/contents/{WORKFLOW}?ref=" + quote(repo["default_branch"], safe=""))
    blob = workflow.get("sha")
    if not isinstance(blob, str) or not re.fullmatch(r"[0-9a-f]{40}", blob):
        raise ValueError("The committed workflow is unavailable")
    if target.workflow_sha is None:
        stock = (ROOT / "examples" / "private-ci.yml").read_bytes()
        supplied = base64.b64decode(workflow.get("content", ""))
        if supplied != stock:
            raise ValueError("Custom workflow requires an explicitly reviewed --workflow-sha")
    elif target.workflow_sha != blob:
        raise ValueError("The reviewed workflow blob has changed")
    actions = get_json("gh", "api", f"repos/{repo['full_name']}/actions/permissions")
    if actions.get("enabled") is not False:
        raise ValueError("Use a synthetic repository with Actions disabled during first setup")
    owner = repo["owner"]
    if owner.get("type") not in ("Organization", "User") or not re.fullmatch(r"[A-Za-z0-9-]+", owner.get("login", "")):
        raise ValueError("Unsupported GitHub repository owner")
    return {"project": target.project, "project_number": number, "repo": repo["full_name"],
            "repo_id": repo["id"], "owner": owner["login"], "owner_type": owner["type"], "workflow_sha": blob,
            "region": target.region, "daily_micros": target.daily_micros, "monthly_micros": target.monthly_micros,
            "cpu_rate": target.cpu_rate, "memory_rate": target.memory_rate,
            "webhook": f"https://taikun-ci-starter-{number}.{target.region}.run.app/github"}


def manifest(plan, redirect_url):
    return {"name": f"Taikun CI {plan['project']}"[:34], "url": "https://github.com/6th-Element-Labs/taikun-ci",
            "hook_attributes": {"url": plan["webhook"], "active": True}, "redirect_url": redirect_url,
            "description": "One-use private GitHub Actions runners in your Google Cloud project",
            "public": False, "default_permissions": PERMISSIONS, "default_events": ["workflow_job"],
            "request_oauth_on_install": False}


def github_api(path, jwt=None, method="GET", body=None):
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if jwt:
        headers["Authorization"] = "Bearer " + jwt
    data = json.dumps(body).encode() if body is not None else (b"" if method == "POST" else None)
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = Request(GITHUB + path, data=data, headers=headers, method=method)
    with urlopen(request, timeout=30) as response:
        raw = response.read()
        return json.loads(raw) if raw else None


def app_jwt(app):
    def encode(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=")
    now = int(time.time())
    token = encode(b'{"alg":"RS256","typ":"JWT"}') + b"." + encode(json.dumps({"iat": now - 30, "exp": now + 480, "iss": app["client_id"]}).encode())
    with tempfile.NamedTemporaryFile() as pem:
        pem.write(app["pem"].encode())
        pem.flush()
        signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", pem.name], input=token, capture_output=True, check=True).stdout
    return (token + b"." + encode(signature)).decode()


def converted_app(code):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", code):
        raise ValueError("Invalid temporary manifest code")
    value = github_api("/app-manifests/" + quote(code, safe="") + "/conversions", method="POST")
    if (type(value.get("id")) is not int or not re.fullmatch(r"[a-zA-Z0-9-]+", value.get("slug", ""))
            or not all(isinstance(value.get(k), str) and value[k] for k in ("pem", "webhook_secret", "client_id"))):
        raise ValueError("Incomplete GitHub App manifest response")
    return {k: value[k] for k in ("id", "slug", "client_id", "pem", "webhook_secret")}


def installation_ready(app, plan):
    try:
        actual = github_api(f"/repos/{plan['repo']}/installation", app_jwt(app))
    except HTTPError as failure:
        if failure.code == 404:
            return False
        raise
    permissions = {k: v for k, v in actual.get("permissions", {}).items() if k != "metadata"}
    if (actual.get("app_id") != app["id"] or actual.get("repository_selection") != "selected"
            or actual.get("account", {}).get("login", "").lower() != plan["owner"].lower() or permissions != PERMISSIONS):
        raise ValueError("Install the private App on selected repositories with the specified permissions")
    # Inspect the whole selected installation with a short-lived metadata-only
    # token, rather than inferring scope from a token already narrowed to one repo.
    issued = github_api(f"/app/installations/{actual['id']}/access_tokens", app_jwt(app), "POST", {"permissions": {"metadata": "read"}})
    token = issued["token"]
    try:
        if issued.get("permissions") != {"metadata": "read"}:
            raise ValueError("Unexpected installation verification token scope")
        repos = github_api("/installation/repositories?per_page=100", token)
        if (repos.get("total_count") != 1 or len(repos.get("repositories", [])) != 1
                or repos["repositories"][0].get("full_name", "").lower() != plan["repo"].lower()
                or repos["repositories"][0].get("id") != plan["repo_id"] or repos["repositories"][0].get("private") is not True):
            raise ValueError("Install the App only on the selected synthetic private repository")
    finally:
        github_api("/installation/token", token, "DELETE")
    return True


def record_status(directory, phase, **details):
    data = {"phase": phase, **details}
    with tempfile.NamedTemporaryFile(dir=directory, mode="w", delete=False) as handle:
        json.dump(data, handle)
        temporary = Path(handle.name)
    os.replace(temporary, directory / "status.json")


def status(project):
    target = Target(project, "example/private")
    path = target.state_dir / "status.json"
    if not path.exists():
        return {"phase": "not_started"}
    data = json.loads(path.read_text())
    return {k: data[k] for k in ("phase", "project", "repo", "url", "message") if k in data}


def register_app(plan, directory):
    """Bind only loopback; the owner submits a GitHub-owned App creation form."""
    nonce, state = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
    route = "/setup/" + nonce
    result = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def page(self, body, status_code=200):
            page = ("<!doctype html><html><meta charset='utf-8'><title>Taikun CI setup</title>"
                    "<style>body{font:18px system-ui;max-width:700px;margin:60px auto;padding:20px}button{padding:12px;font-size:16px}</style>"
                    "<body>" + body + "</body></html>").encode()
            self.send_response(status_code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action https://github.com; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(page)

        def do_GET(self):
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                self.page("<h1>Invalid setup host</h1>", 403)
                return
            parsed = urlsplit(self.path)
            if parsed.path == route:
                owner = plan["owner"]
                action = (f"https://github.com/organizations/{owner}/settings/apps/new"
                          if plan["owner_type"] == "Organization" else "https://github.com/settings/apps/new")
                app_manifest = manifest(plan, self.server.redirect_url)
                self.page(f"<h1>Set up Taikun CI</h1><p>Dedicated project: <strong>{escape(plan['project'])}</strong><br>"
                          f"Private repository: <strong>{escape(plan['repo'])}</strong><br>Region: {escape(plan['region'])}<br>"
                          f"Reviewed workflow: <code>{escape(plan['workflow_sha'])}</code><br>"
                          f"Daily: USD {plan['daily_micros']/1_000_000:g} · Monthly: USD {plan['monthly_micros']/1_000_000:g}<br>"
                          f"Rates: {plan['cpu_rate']} micro USD/vCPU-second · {plan['memory_rate']} micro USD/GiB-second</p>"
                          "<p>Approve creation of the scoped private GitHub App and the dedicated CI infrastructure. GitHub will show its own registration and installation screens. Install only on the named private repository.</p>"
                          f"<form method='post' action='{escape(action, quote=True)}'>"
                          f"<input type='hidden' name='manifest' value='{escape(json.dumps(app_manifest), quote=True)}'>"
                          f"<input type='hidden' name='state' value='{escape(state, quote=True)}'>"
                          "<button type='submit'>Review and create GitHub App</button></form>")
                return
            if parsed.path != "/callback" or result:
                self.page("<h1>Unknown setup request</h1>", 404)
                return
            query = parse_qs(parsed.query)
            if not hmac.compare_digest(query.get("state", [""])[0], state):
                self.page("<h1>Invalid setup callback</h1>", 403)
                return
            try:
                app = converted_app(query.get("code", [""])[0])
                install.write_private(directory / "app.json", app)
                result["app"] = app
                self.page(f"<h1>App created</h1><p><a href='https://github.com/apps/{escape(app['slug'])}/installations/new'>Install the private App</a> on {escape(plan['repo'])} only. Setup will continue after installation is verified.</p>")
            except Exception:
                result["failed"] = True
                self.page("<h1>App setup failed</h1><p>Return to your local installer for the status.</p>", 502)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.timeout = 1
        server.redirect_url = f"http://127.0.0.1:{server.server_port}/callback"
        url = f"http://127.0.0.1:{server.server_port}{route}"
        record_status(directory, "waiting_for_owner", project=plan["project"], repo=plan["repo"], url=url)
        print("Review and authorize setup in your browser:", url, flush=True)
        webbrowser.open(url)
        deadline = time.monotonic() + 600
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if "app" not in result:
        raise RuntimeError("GitHub App creation incomplete")
    return result["app"]


def run_setup(target):
    plan = preflight(target)
    directory = target.state_dir
    directory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.mkdir(mode=0o700)  # atomically refuse a second setup in the same project
    try:
        app = register_app(plan, directory)
        record_status(directory, "waiting_for_installation", project=target.project, repo=plan["repo"])
        deadline = time.monotonic() + 600
        while not installation_ready(app, plan):
            if time.monotonic() >= deadline:
                raise RuntimeError("App installation incomplete")
            time.sleep(5)
        record_status(directory, "deploying", project=target.project, repo=plan["repo"])
        endpoint = install.install(SimpleNamespace(project=target.project, region=target.region, repo=plan["repo"],
                                   workflow_sha=plan["workflow_sha"], expected_repo_id=plan["repo_id"], app_secret_file=directory / "app.json",
                                   config_dir=directory / "config", daily_usd=target.daily_micros,
                                   monthly_usd=target.monthly_micros, cpu_rate=target.cpu_rate, memory_rate=target.memory_rate))
        if not re.fullmatch(r"https://[a-z0-9.-]+\.run\.app/github", endpoint):
            raise ValueError("Unexpected Cloud Run webhook URL")
        jwt = app_jwt(app)
        config = github_api("/app/hook/config", jwt, "PATCH", {"url": endpoint, "content_type": "json", "insecure_ssl": "0"})
        if config.get("url") != endpoint or github_api("/app/hook/config", jwt).get("url") != endpoint:
            raise RuntimeError("GitHub did not confirm the exact webhook URL")
        (directory / "app.json").unlink()
        record_status(directory, "ready_for_private_pr", project=target.project, repo=plan["repo"], url=endpoint,
                      message="App and webhook verified. Configure a zero hosted-usage budget and enable the reviewed private workflow, then qualify a PR and merge group.")
        print("GitHub App webhook verified. Enable the reviewed private workflow after setting the GitHub budget.", flush=True)
    except Exception as exc:
        # Keep the recoverable private configuration, but never print credential-bearing exception URLs.
        record_status(directory, "failed", project=target.project, repo=plan["repo"], message=f"{type(exc).__name__}: inspect local setup and complete the documented recovery steps.")
        raise RuntimeError("Setup incomplete; private status and any recoverable configuration were retained") from None
