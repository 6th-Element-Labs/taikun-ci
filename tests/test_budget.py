import importlib
import json
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

os.environ.update(PROJECT="dev", REGION="test", BUCKET="test", RUN_JOB="runner", REPOSITORIES="{}")
starter = importlib.import_module("starter")
ORIGINAL_EXECUTION_COST = starter.budget_execution_cost


class BudgetTest(unittest.TestCase):
    def setUp(self):
        self.entries = {}
        self.lock = threading.Lock()
        self.config = {"default": {"scope": "all", "daily_micros": 600, "monthly_micros": 900},
                       "profiles": {"runner": {"rate_micros_per_second": 1,
                                                 "timeout_seconds": 90, "startup_buffer_seconds": 10}}}
        for target, replacement in (("BUDGET_POLICY", self.config), ("BUDGET_TAILS", {}),
                                    ("budget_entry", self.read), ("budget_append", self.append),
                                    ("budget_execution_cost", lambda *_: None),
                                    ("log_json", lambda _: None)):
            patcher = patch.object(starter, target, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def read(self, token, prefix, sequence):
        with self.lock:
            return self.entries.get((prefix, sequence))

    def append(self, token, prefix, sequence, record):
        with self.lock:
            if (prefix, sequence) in self.entries:
                return False
            self.entries[(prefix, sequence)] = json.loads(json.dumps(record))
            return True

    def reserve(self, job_id, timeout=None, repo=7):
        return starter.reserve_budget("fake", repo, "runner", timeout, job_id, 1)

    def test_daily_cap_concurrent_admission(self):
        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(self.reserve, range(20)))
        self.assertEqual(sum(bool(result) for result in results), 6)
        self.assertEqual(results.count(False), 14)
        self.assertEqual(len(self.entries), 6)
        self.assertEqual(max(row["monthly_micros"] for row in self.entries.values()), 600)

    def test_monthly_cap_before_daily(self):
        self.config["default"]["daily_micros"] = 1000
        self.config["default"]["monthly_micros"] = 250
        self.assertTrue(self.reserve(1))
        self.assertTrue(self.reserve(2))
        self.assertFalse(self.reserve(3))
        self.assertEqual(len(self.entries), 2)

    def test_override_and_missing_profile_fail_closed(self):
        self.assertTrue(self.reserve(1, timeout=590))
        self.assertFalse(self.reserve(2))
        with self.assertRaises(KeyError):
            starter.reserve_budget("fake", 7, "unknown", None, 3, 1)

    def test_missing_scope_fails_closed(self):
        self.config["repositories"] = {"7": self.config.pop("default")}
        self.config["repositories"]["7"]["daily_micros"] = 0
        self.assertFalse(self.reserve(1))
        with self.assertRaises(ValueError):
            self.reserve(2, repo=8)
        self.assertEqual(len(self.entries), 0)

    def test_observe_records_over_limit_without_blocking(self):
        self.config["default"].update(daily_micros=0, mode="observe")
        self.assertTrue(self.reserve(1))
        self.assertFalse(next(iter(self.entries.values()))["within_limit"])

    def test_approved_increase_expires_on_calendar_boundary(self):
        scope = {"daily_micros": 50, "monthly_micros": 100,
                 "daily_overrides": {"2026-01-02": {"limit_micros": 70, "approval_reference": "synthetic approval"}}}
        self.assertEqual(starter.effective_budget_limit(scope, "daily", "2026-01-02"), (70, "synthetic approval"))
        self.assertEqual(starter.effective_budget_limit(scope, "daily", "2026-01-03"), (50, None))
        self.assertEqual(starter.effective_budget_limit(scope, "monthly", "2026-01"), (100, None))
        scope["daily_overrides"]["2026-01-02"]["approval_reference"] = ""
        with self.assertRaises(ValueError):
            starter.effective_budget_limit(scope, "daily", "2026-01-02")

    def test_cold_instance_finds_ledger_without_listing(self):
        for job in range(4):
            self.assertTrue(self.reserve(job))
        starter.BUDGET_TAILS.clear()
        self.assertTrue(self.reserve(5))
        self.assertEqual(max(row["sequence"] for row in self.entries.values()), 5)

    def test_terminal_runner_releases_unused_reservation_before_admission(self):
        self.config["default"]["daily_micros"] = 150
        first = self.reserve(1)
        self.assertFalse(self.reserve(2))
        with patch.object(starter, "budget_execution_cost", side_effect=lambda _, r:
                          {"reservation": r, "actual_micros": 30, "basis": "cloud_run_terminal_execution"}
                          if r["job_id"] == 1 else None):
            self.assertTrue(self.reserve(3))
        tail = max(self.entries.values(), key=lambda r: r["sequence"])
        self.assertEqual(tail["monthly_micros"], 130)
        self.assertEqual(set(tail["pending"]), {"7/3/1"})
        self.assertEqual(tail["days"][first["reservation"]["day"]], 130)

    def test_settlement_idempotent_under_concurrent_redelivery(self):
        first = self.reserve(1)
        settlement = {"reservation": first["reservation"], "actual_micros": 42,
                      "basis": "cloud_run_terminal_execution"}
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: starter.settle_budget(
                "fake", first["prefix"], [settlement]), range(16)))
        self.assertEqual(sum(len(result) for result in results), 1)
        tail = max(self.entries.values(), key=lambda r: r["sequence"])
        self.assertEqual(tail["monthly_micros"], 42)
        self.assertEqual(tail["pending"], {})

    def test_late_old_revision_record_preserves_prior_settlement(self):
        first = self.reserve(1)
        self.assertTrue(starter.settle_budget("fake", first["prefix"], [
            {"reservation": first["reservation"], "actual_micros": 20,
             "basis": "cloud_run_terminal_execution"}]))
        second = self.reserve(2)
        legacy = self.entries[(second["prefix"], 3)]
        del legacy["pending"]
        self.assertTrue(self.reserve(3))
        tail = max(self.entries.values(), key=lambda r: r["sequence"])
        self.assertEqual(tail["monthly_micros"], 220)
        self.assertEqual(set(tail["pending"]), {"7/2/1", "7/3/1"})

    def test_settlement_on_original_admission_day_and_overrun(self):
        first = self.reserve(1)
        reservation = first["reservation"]
        self.assertTrue(starter.settle_budget("fake", first["prefix"], [
            {"reservation": reservation, "actual_micros": 120, "basis": "cloud_run_terminal_execution"}]))
        tail = max(self.entries.values(), key=lambda r: r["sequence"])
        self.assertEqual(tail["days"][reservation["day"]], 120)
        self.assertEqual(tail["monthly_micros"], 120)
        self.assertEqual(tail["pending"], {})

    def test_terminal_cost_uses_provider_runtime_and_resource_limits(self):
        first = self.reserve(1)["reservation"]
        name = "projects/dev/locations/test/jobs/runner/executions/runner-proof"
        execution = {"name": name, "taskCount": 1, "succeededCount": 1,
                     "startTime": "2026-12-28T00:00:00Z", "completionTime": "2026-12-28T00:00:31Z",
                     "template": {"maxRetries": 0, "containers": [
                         {"resources": {"limits": {"cpu": "1", "memory": "512Mi"}}},
                         {"resources": {"limits": {"cpu": "500m", "memory": "1Gi"}}}]}}
        cost = starter.completed_execution_cost(first, execution, name)
        self.assertEqual(cost["billed_seconds"], 60)
        self.assertEqual(cost["actual_micros"], 1800)
        execution["completionTime"] = "2026-12-28T00:02:00.001Z"
        execution.pop("succeededCount")
        execution["failedCount"] = 1
        self.assertEqual(starter.completed_execution_cost(first, execution, name)["actual_micros"], 3630)
        execution.pop("failedCount")
        execution["cancelledCount"] = 1
        self.assertEqual(starter.completed_execution_cost(first, execution, name)["basis"], "cloud_run_terminal_execution")
        self.assertIsNone(starter.completed_execution_cost(first, dict(execution, runningCount=1), name))
        self.assertIsNone(starter.completed_execution_cost(first, dict(execution, completionTime=None), name))
        self.assertIsNone(starter.completed_execution_cost(first, dict(execution, retriedCount=1), name))
        self.assertIsNone(starter.completed_execution_cost(first, execution, name + "-other"))

    def test_missing_and_untrusted_execution_receipt_keeps_reservation(self):
        first = self.reserve(1)
        with patch.object(starter, "budget_execution_cost", side_effect=starter.HTTPError(
                "https://example.invalid", 403, "denied", None, None)):
            starter.reconcile_budget("fake", first["prefix"])
        tail = max(self.entries.values(), key=lambda r: r["sequence"])
        self.assertEqual(tail["monthly_micros"], 100)
        self.assertEqual(set(tail["pending"]), {"7/1/1"})

    def test_execution_receipt_exact_profile_attempt_and_project(self):
        r = self.reserve(1)["reservation"]
        receipt = {"repository_id": 7, "job_id": 1, "attempt": 1, "runner_profile": "runner",
                   "execution": "projects/old/locations/test/jobs/runner/executions/runner-abc"}
        with patch.object(starter, "api", return_value=receipt) as api:
            self.assertIsNone(ORIGINAL_EXECUTION_COST("fake", r))
            self.assertEqual(api.call_count, 1)
        receipt["execution"] = "projects/dev/locations/test/jobs/runner/executions/runner-abc"
        receipt["attempt"] = 2
        with patch.object(starter, "api", return_value=receipt) as api:
            self.assertIsNone(ORIGINAL_EXECUTION_COST("fake", r))
            self.assertEqual(api.call_count, 1)
        receipt["attempt"] = 1
        execution = {"name": receipt["execution"], "taskCount": 1, "succeededCount": 1,
                     "startTime": "2026-12-28T00:00:00Z", "completionTime": "2026-12-28T00:00:10Z",
                     "template": {"maxRetries": 0, "containers": [
                         {"resources": {"limits": {"cpu": "1", "memory": "1Gi"}}}]}}
        with patch.object(starter, "api", side_effect=[receipt, execution]) as api:
            cost = ORIGINAL_EXECUTION_COST("fake", r)
            self.assertEqual(cost["actual_micros"], 1200)
            self.assertIn("fields=", api.call_args.args[0])
            self.assertNotIn("env", api.call_args.args[0])

    def test_regional_rates_are_pinned_at_admission(self):
        self.config["unit_rates"] = {"cpu": 24, "memory": 3}
        reservation = self.reserve(1)["reservation"]
        self.config["unit_rates"] = {"cpu": 18, "memory": 2}
        name = "projects/dev/locations/test/jobs/runner/executions/runner-proof"
        execution = {"name": name, "taskCount": 1, "succeededCount": 1,
                     "startTime": "2026-12-28T00:00:00Z", "completionTime": "2026-12-28T00:00:10Z",
                     "template": {"maxRetries": 0, "containers": [
                         {"resources": {"limits": {"cpu": "2", "memory": "4Gi"}}}]}}
        self.assertEqual(starter.completed_execution_cost(reservation, execution, name)["actual_micros"], 3600)
        with self.assertRaises(ValueError):
            starter.completed_execution_cost(dict(reservation, unit_rates={"cpu": -1, "memory": 3}), execution, name)

    def test_storage_failure_does_not_allow_run(self):
        with patch.object(starter, "budget_append", side_effect=RuntimeError("storage unavailable")):
            with self.assertRaises(RuntimeError):
                self.reserve(1)


if __name__ == "__main__":
    unittest.main()
