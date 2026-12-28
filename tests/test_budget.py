import importlib
import json
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

os.environ.update(PROJECT="dev", REGION="test", BUCKET="test", RUN_JOB="runner", REPOSITORIES="{}")
starter = importlib.import_module("starter")


class BudgetTest(unittest.TestCase):
    def setUp(self):
        self.entries = {}
        self.lock = threading.Lock()
        self.config = {"default": {"scope": "all", "daily_micros": 600, "monthly_micros": 900},
                       "profiles": {"runner": {"rate_micros_per_second": 1,
                                                 "timeout_seconds": 90, "startup_buffer_seconds": 10}}}
        for target, replacement in (("BUDGET_POLICY", self.config), ("BUDGET_TAILS", {}),
                                    ("budget_entry", self.read), ("budget_append", self.append),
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
        self.assertEqual(results.count(True), 6)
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

    def test_storage_failure_does_not_allow_run(self):
        with patch.object(starter, "budget_append", side_effect=RuntimeError("storage unavailable")):
            with self.assertRaises(RuntimeError):
                self.reserve(1)


if __name__ == "__main__":
    unittest.main()
