import base64
from html.parser import HTMLParser
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen

from taikun_ci import cli, guided, mcp_server


class GuidedTest(unittest.TestCase):
    def setUp(self):
        self.target = guided.Target("example-ci", "example-org/private")
        self.plan = {"project": "example-ci", "project_number": "123", "repo": "example-org/private", "repo_id": 7,
                     "owner": "example-org", "owner_type": "Organization", "workflow_sha": "a" * 40,
                     "region": "us-central1", "daily_micros": 5000000, "monthly_micros": 50000000, "cpu_rate": 18, "memory_rate": 2,
                     "webhook": "https://taikun-ci-starter-123.us-central1.run.app/github"}
        self.app = {"id": 1, "slug": "example-app", "pem": "synthetic", "client_id": "example-client", "webhook_secret": "synthetic"}

    def responses(self, *, billed=True, private=True, actions=False, stock=True):
        content = (guided.ROOT / "examples/private-ci.yml").read_bytes() if stock else b"custom"
        return [{"projectId": "example-ci", "projectNumber": "123"}, {"billingEnabled": billed},
                {"full_name": self.plan["repo"], "id": 7, "private": private, "default_branch": "main", "owner": {"login": "example-org", "type": "Organization"}},
                {"sha": "a" * 40, "content": base64.b64encode(content).decode()}, {"enabled": actions}]

    def test_preflight_is_read_only_and_rejects_wrong_scope(self):
        with patch.object(guided, "get_json", side_effect=self.responses()) as calls:
            self.assertEqual(guided.preflight(self.target), self.plan)
            self.assertFalse(any("--method" in call.args or "create" in call.args for call in calls.call_args_list))
        for kwargs in ({"billed": False}, {"private": False}, {"actions": True}, {"stock": False}):
            with patch.object(guided, "get_json", side_effect=self.responses(**kwargs)):
                with self.assertRaises(ValueError):
                    guided.preflight(self.target)

    def test_custom_workflow_requires_exact_explicit_blob(self):
        target = guided.Target("example-ci", "example-org/private", workflow_sha="a" * 40)
        with patch.object(guided, "get_json", side_effect=self.responses(stock=False)):
            self.assertEqual(guided.preflight(target)["workflow_sha"], "a" * 40)
        target = guided.Target("example-ci", "example-org/private", workflow_sha="b" * 40)
        with patch.object(guided, "get_json", side_effect=self.responses(stock=False)):
            with self.assertRaises(ValueError):
                guided.preflight(target)

    def test_manifest_is_private_and_scoped(self):
        manifest = guided.manifest(self.plan, "http://127.0.0.1:1234/callback")
        self.assertFalse(manifest["public"])
        self.assertEqual(manifest["default_permissions"], {"administration": "write", "actions": "read", "contents": "read"})
        self.assertEqual(manifest["default_events"], ["workflow_job"])
        self.assertEqual(manifest["hook_attributes"]["url"], self.plan["webhook"])

    def test_real_loopback_callback_rejects_bad_state_then_records_app(self):
        class Form(HTMLParser):
            def __init__(self):
                super().__init__(); self.values = {}
            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "input":
                    self.values[attrs["name"]] = attrs["value"]
        errors = []
        workers = []
        def visit(url):
            def browser():
                try:
                    parser = Form()
                    with urlopen(url, timeout=5) as page:
                        parser.feed(page.read().decode())
                    manifest = json.loads(parser.values["manifest"])
                    self.assertEqual(manifest["default_events"], ["workflow_job"])
                    with self.assertRaises(HTTPError) as bad:
                        urlopen(manifest["redirect_url"] + "?" + urlencode({"state": "invalid", "code": "example-code"}), timeout=5)
                    self.assertEqual(bad.exception.code, 403)
                    with urlopen(manifest["redirect_url"] + "?" + urlencode({"state": parser.values["state"], "code": "example-code"}), timeout=5) as page:
                        self.assertIn(b"Install the private App", page.read())
                except Exception as exc:
                    errors.append(exc)
            worker = threading.Thread(target=browser)
            workers.append(worker); worker.start(); return True
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with patch.object(guided.webbrowser, "open", side_effect=visit), patch.object(guided, "converted_app", return_value=self.app) as convert:
                self.assertEqual(guided.register_app(self.plan, directory), self.app)
                for worker in workers:
                    worker.join(5)
                self.assertEqual(errors, [])
                convert.assert_called_once_with("example-code")
            self.assertEqual((directory / "app.json").stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads((directory / "app.json").read_text()), self.app)

    def test_installation_verifies_exact_selected_repository_and_revokes_token(self):
        response = {"id": 2, "app_id": 1, "repository_selection": "selected", "account": {"login": "example-org"},
                    "permissions": {**guided.PERMISSIONS, "metadata": "read"}}
        token = {"token": "synthetic", "permissions": {"metadata": "read"}}
        selected = {"total_count": 1, "repositories": [{"id": 7, "full_name": self.plan["repo"], "private": True}]}
        with patch.object(guided, "app_jwt", return_value="synthetic"), patch.object(guided, "github_api", side_effect=[response, token, selected, None]) as api:
            self.assertTrue(guided.installation_ready(self.app, self.plan))
            api.assert_any_call("/app/installations/2/access_tokens", "synthetic", "POST", {"permissions": {"metadata": "read"}})
            api.assert_called_with("/installation/token", "synthetic", "DELETE")
        with patch.object(guided, "app_jwt", return_value="synthetic"), patch.object(guided, "github_api", side_effect=[response, token, dict(selected, total_count=2), None]) as api:
            with self.assertRaises(ValueError):
                guided.installation_ready(self.app, self.plan)
            api.assert_called_with("/installation/token", "synthetic", "DELETE")
        with patch.object(guided, "app_jwt", return_value="synthetic"), patch.object(guided, "github_api", return_value=dict(response, repository_selection="all")) as api:
            with self.assertRaises(ValueError):
                guided.installation_ready(self.app, self.plan)
            self.assertEqual(api.call_count, 1)

    def test_setup_installs_only_after_app_consent_and_verification(self):
        endpoint = self.plan["webhook"]
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "config" / "example-ci"
            def register(plan, target_dir):
                self.assertFalse((target_dir / "config").exists())
                guided.install.write_private(target_dir / "app.json", self.app)
                return self.app
            with patch.object(guided.Target, "state_dir", new_callable=lambda: property(lambda _: directory)), \
                    patch.object(guided, "preflight", return_value=self.plan), patch.object(guided, "register_app", side_effect=register), \
                    patch.object(guided, "installation_ready", return_value=True), patch.object(guided.install, "install", return_value=endpoint) as install, \
                    patch.object(guided, "app_jwt", return_value="synthetic"), patch.object(guided, "github_api", side_effect=[{"url": endpoint}, {"url": endpoint}]) as api:
                guided.run_setup(self.target)
                self.assertEqual(install.call_args.args[0].expected_repo_id, 7)
                api.assert_any_call("/app/hook/config", "synthetic", "PATCH", {"url": endpoint, "content_type": "json", "insecure_ssl": "0"})
                self.assertEqual(guided.status("example-ci")["phase"], "ready_for_private_pr")
            self.assertFalse((directory / "app.json").exists())

    def test_init_preserves_existing_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(len(cli.initialize(tmp)), 2)
            path = Path(tmp) / ".github/workflows/private-ci.yml"
            self.assertEqual(path.read_bytes(), (guided.ROOT / "examples/private-ci.yml").read_bytes())
            with self.assertRaises(ValueError):
                cli.initialize(tmp)

    def test_mcp_setup_spawns_fixed_guided_command_with_selected_prices(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "config" / "example-ci"
            # The real MCP subprocess launches only the fixed package command.
            with patch.object(guided.Target, "state_dir", new_callable=lambda: property(lambda _: directory)), \
                    patch.object(guided, "preflight", return_value=self.plan), \
                    patch.object(guided, "status", return_value={"phase": "waiting_for_owner"}), \
                    patch.object(mcp_server.subprocess, "Popen") as spawn:
                result = mcp_server.begin_setup("example-ci", "example-org/private", cpu_rate=25, memory_rate=3)
            self.assertEqual(result["phase"], "waiting_for_owner")
            args = spawn.call_args.args[0]
            self.assertEqual(args[1:4], ["-m", "taikun_ci", "setup"])
            self.assertEqual(args[args.index("--cpu-rate") + 1], "25")
            self.assertEqual(args[args.index("--memory-rate") + 1], "3")
            self.assertNotIn("shell", spawn.call_args.kwargs)

    def test_verify_requires_all_private_labels_and_empty_billable(self):
        payloads = [{"private": True, "full_name": "example-org/private"}, {"head_sha": "a"*40, "event": "merge_group", "status": "completed", "conclusion": "success"},
                    {"billable": {}}, [{"jobs": [{"labels": ["self-hosted", "taikun-cloud-run"], "conclusion": "success"}]}]]
        with patch.object(guided, "get_json", side_effect=payloads):
            result = cli.verify_run("example-org/private", 9)
        self.assertTrue(result["all_private_runner_labels"] and result["zero_hosted_billable_usage"] and result["all_jobs_passed"])
