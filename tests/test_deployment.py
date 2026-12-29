import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), ROOT / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


deploy = load('deploy')
report = load('report-cost')
installer = load('install')


class DeploymentTest(unittest.TestCase):
    def test_stock_jobs_have_no_retries_and_correct_pricing(self):
        args = SimpleNamespace(project="demo", region="us-central1", bucket="private-receipts", cpu_rate=18, memory_rate=2,
                               runner_image="example/runner@sha256:"+"a"*64, controller_image="example/controller@sha256:"+"b"*64,
                               runner_service_account="runner@demo.iam.gserviceaccount.com", controller_service_account="controller@demo.iam.gserviceaccount.com",
                               app_secret="private-app", secret_version=1)
        repos = json.loads((ROOT/'examples/repositories.json').read_text())
        limits = json.loads((ROOT/'examples/budget.json').read_text())
        jobs, service = deploy.manifests(args, "123", repos, limits)
        self.assertEqual(set(jobs), {"taikun-ci-runner", "taikun-ci-runner-pr"})
        for job in jobs.values():
            template = job["spec"]["template"]["spec"]
            self.assertEqual(template["taskCount"], 1)
            self.assertEqual(template["template"]["spec"]["maxRetries"], 0)
            self.assertNotIn("volumes", template["template"]["spec"])
        self.assertEqual(limits["profiles"]["taikun-ci-runner-pr"]["rate_micros_per_second"], 26)
        self.assertEqual(limits["unit_rates"], {"cpu": 18, "memory": 2})
        self.assertEqual(service["spec"]["template"]["metadata"]["annotations"]["autoscaling.knative.dev/minScale"], "0")

    def test_deploy_uses_stock_public_webhook_setting(self):
        args = ["deploy.py", "--project", "demo", "--bucket", "private-receipts",
                "--runner-service-account", "runner@demo.iam.gserviceaccount.com",
                "--controller-service-account", "controller@demo.iam.gserviceaccount.com",
                "--app-secret", "private-app", "--runner-image", "example/runner@sha256:"+"a"*64,
                "--controller-image", "example/controller@sha256:"+"b"*64,
                "--repositories", str(ROOT / "examples/repositories.json"),
                "--budget", str(ROOT / "examples/budget.json"), "--apply"]

        def result(command, **kwargs):
            if command[1:4] == ["iam", "roles", "describe"]:
                return json.dumps({"includedPermissions": ["run.executions.get"]})
            if command[1:3] == ["projects", "describe"]:
                return "123"
            if command[1:4] == ["run", "services", "describe"]:
                return "https://example.run.app"
            return ""

        with patch("sys.argv", args), patch.object(deploy.subprocess, "check_output", side_effect=result) as gcloud:
            deploy.main()
        commands = [call.args[0] for call in gcloud.call_args_list]
        self.assertIn(["gcloud", "run", "services", "update", "taikun-ci-starter", "--region", "us-central1",
                       "--no-invoker-iam-check", "--project", "demo", "--quiet"], commands)
        self.assertFalse(any("--member=allUsers" in command for command in commands))

    def test_installer_only_accepts_private_repository_and_exact_blob(self):
        repo = {"id": 123, "full_name": "example/private", "private": True}
        blob = "a" * 40
        policy = installer.repository_policy(repo, blob)["example/private"]
        self.assertEqual(policy["workflow_blobs"], [blob])
        self.assertEqual(policy["pr_admission_blobs"], [blob])
        with self.assertRaises(ValueError):
            installer.repository_policy(dict(repo, private=False), blob)
        with self.assertRaises(ValueError):
            installer.repository_policy(repo, "0" * 40)

    def test_installer_dry_run_does_not_contact_providers(self):
        args = ["install.py", "--project", "example-ci", "--repo", "example/private",
                "--workflow-sha", "a" * 40, "--app-secret-file", "/tmp/secret.json",
                "--config-dir", "/tmp/private-config"]
        with patch("sys.argv", args), patch.object(installer, "command") as command:
            installer.main()
        command.assert_not_called()

    def test_private_configuration_is_created_once(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "budget.json"
            installer.write_private(path, {"daily_micros": 1})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                installer.write_private(path, {"daily_micros": 2})
            self.assertEqual(json.loads(path.read_text()), {"daily_micros": 1})

    def test_cost_allocation_keeps_unobserved_measurement(self):
        rows = [{"execution":"runner-a", "profile":"runner", "cpu_weight":100, "memory_weight":200}]
        actual = report.allocate(rows,{"runner-a":"example/private"},{"runner":150},{"runner":300},{"example/private"})
        self.assertEqual(actual["example/private"]["cpu_seconds"],100)
        self.assertEqual(actual["unattributed"]["cpu_seconds"],50)


if __name__ == "__main__":
    unittest.main()
