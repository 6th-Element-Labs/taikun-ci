import importlib
import json
import os
import unittest
from unittest.mock import MagicMock, patch

os.environ.update(PROJECT="dev", REGION="test", BUCKET="test", RUN_JOB="runner",
                  REPOSITORIES=json.dumps({}))
starter = importlib.import_module("starter")

class StarterPolicyTest(unittest.TestCase):
    def route(self, *, profile=None, events=None, event_type="pull_request",
              head_branch="test", lane="", approve=True, labels=None, lane_jobs=None,
              workflow_path=None, protected_policy=None, current_main=True, execution_bodies=None,
              receipt=None, cancel_stage=None, pr_admission_blobs=None):
        repo = "org/private"
        sha = "a" * 40
        policy = {"id": 7, "workflow_blobs": ["approved"], "lanes": ["unit", "browser"]}
        if profile is not None:
            policy["run_job"] = profile
        if events is not None:
            policy["events"] = events
        if lane_jobs is not None:
            policy["lane_run_jobs"] = lane_jobs
        if protected_policy is not None:
            policy["protected_workflows"] = protected_policy
        if pr_admission_blobs is not None:
            policy["pr_admission_blobs"] = pr_admission_blobs
            policy["pr_run_job"] = "runner-static"
        name = "private-ci" + ("-" + lane if lane else "")
        expected = ["self-hosted", "taikun-cloud-run", "taikun-9-1" + ("-" + lane if lane else "")]
        job = {"id": 8, "run_id": 9, "name": name, "status": "queued", "labels": labels or expected}
        event = {"action": "queued", "repository": {"full_name": repo, "id": 7, "private": True},
                 "workflow_job": job, "installation": {"id": 10}}
        run = {"run_attempt": 1, "head_sha": sha, "event": event_type, "head_branch": head_branch,
               "repository": {"id": 7}, "head_repository": {"id": 7},
               "path": workflow_path or starter.WORKFLOW}
        requests = []
        job_reads = 0
        def fake_api(url, token=None, body=None, method=None, headers=None):
            nonlocal job_reads
            requests.append((url, method))
            if url.endswith("/actions/runs/9"):
                return run
            if url.endswith("/actions/jobs/8"):
                job_reads += 1
                if cancel_stage == job_reads:
                    return dict(job, status="completed", conclusion="cancelled")
                return job
            if url.endswith("/commits/main"):
                return {"sha": sha if current_main else "b" * 40}
            if "/contents/" in url:
                return {"sha": "approved" if approve else "unapproved"}
            if url.endswith(":run"):
                if execution_bodies is not None:
                    execution_bodies.append(body)
                profile_name = url.split("/jobs/")[-1].removesuffix(":run")
                return {"name": "projects/dev/locations/test/operations/op-1",
                        "metadata": {"name": f"projects/dev/locations/test/jobs/{profile_name}/executions/{profile_name}-abcde",
                                     "secret_response_data": "never-log-this"}}
            if url.endswith("/generate-jitconfig"):
                return {"runner": {"id": 11}, "encoded_jit_config": "test-only"}
            return None
        with patch.object(starter, "REPOS", {repo: policy}), patch.object(starter, "api", fake_api), \
             patch.object(starter, "app_token", return_value="fake"), \
             patch.object(starter, "google_token", return_value="fake"), \
             patch.object(starter, "claim", return_value=True), \
             patch.object(starter, "RUN_JOBS", {"runner", "runner-large", "runner-medium", "runner-light", "runner-build", "runner-static"}), \
             patch.object(starter, "budget_tail", return_value=(0, None)), \
             patch.object(starter, "budget_append", return_value=True), \
             patch.object(starter, "BUDGET_POLICY", {"default": {"scope": "test", "daily_micros": 100000, "monthly_micros": 100000}, "profiles": {name: {"rate_micros_per_second": 1, "timeout_seconds": 60, "startup_buffer_seconds": 1} for name in ("runner", "runner-large", "runner-medium", "runner-light", "runner-build", "runner-static")}}), \
             patch.object(starter, "log_json", side_effect=receipt.append if receipt is not None else lambda _: None):
            result = starter.start(event, {})
        targets = [u for u, _ in requests if u.endswith(":run")]
        if cancel_stage is not None:
            return result, targets, [u for u, _ in requests if u.endswith(":cancel")]
        return result, targets

    def test_budget_denial_does_not_register_or_start_runner(self):
        with patch.object(starter, "reserve_budget", return_value=False) as reserve:
            result, targets = self.route()
        self.assertEqual(result, "CI budget exhausted; no runner launched")
        self.assertEqual(targets, [])
        reserve.assert_called_once_with("fake", 7, "runner", None, 8, 1)

    def test_budget_releases_reservation_when_job_cancels_before_cloud_request(self):
        reservation = {"prefix": "budget/organization/month", "reservation": {"job_id": 8}}
        with patch.object(starter, "reserve_budget", return_value=reservation), \
             patch.object(starter, "settle_budget") as settle:
            result, targets, _ = self.route(cancel_stage=2)
        self.assertEqual(result, "job no longer queued")
        self.assertEqual(targets, [])
        settle.assert_called_once_with("fake", reservation["prefix"], [
            {"reservation": reservation["reservation"], "actual_micros": 0,
             "basis": "controller_no_launch_attempt"}])

    def test_budget_preserves_reservation_after_cloud_request(self):
        reservation = {"prefix": "budget/organization/month", "reservation": {"job_id": 8}}
        with patch.object(starter, "reserve_budget", return_value=reservation), \
             patch.object(starter, "settle_budget") as settle:
            result, targets, _ = self.route(cancel_stage=3)
        self.assertEqual(result, "started")
        self.assertEqual(len(targets), 1)
        settle.assert_not_called()

    def test_cost_receipt_records_execution_without_service_response(self):
        receipts = []
        result, _ = self.route(receipt=receipts)
        self.assertEqual(result, "started")
        receipt = next(row for row in receipts if row["ci_event"] == "execution_admitted")
        self.assertEqual(receipt["execution"], "projects/dev/locations/test/jobs/runner/executions/runner-abcde")
        self.assertEqual(receipt["job_id"], 8)
        self.assertEqual(receipt["repository"], "org/private")
        self.assertNotIn("never-log-this", json.dumps(receipts))

    def test_completed_job_telemetry_deduplicates_and_records_durations(self):
        event = {"action": "completed", "repository": {"full_name": "org/private", "id": 7, "private": True},
                 "workflow_job": {"id": 8, "run_id": 9, "name": "private-ci-unit",
                                  "status": "completed", "conclusion": "success", "labels": ["taikun-cloud-run"],
                                  "created_at": "2026-12-27T11:00:00Z", "started_at": "2026-12-27T11:01:00Z",
                                  "completed_at": "2026-12-27T11:03:30Z", "unrelated": "never-log-this"}}
        receipts = []
        with patch.object(starter, "REPOS", {"org/private": {"id": 7}}), \
             patch.object(starter, "google_token", return_value="fake"), \
             patch.object(starter, "claim_key", side_effect=[True, False]) as claim, \
             patch.object(starter, "log_json", side_effect=receipts.append):
            self.assertEqual(starter.job_completion(event), "completion recorded")
            self.assertEqual(starter.job_completion(event), "duplicate completion")
            self.assertEqual(claim.call_args.args[1], "stock-runner-admissions/7/8/completed")
            event["repository"]["private"] = False
            self.assertEqual(starter.job_completion(event), "ignored")
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0]["queue_seconds"], 60)
        self.assertEqual(receipts[0]["job_seconds"], 150)
        self.assertNotIn("never-log-this", json.dumps(receipts))

    def test_cancel_before_submission_does_not_start_cloud_compute(self):
        result, starts, cancels = self.route(cancel_stage=2)
        self.assertEqual(result, "job no longer queued")
        self.assertEqual(starts, [])
        self.assertEqual(cancels, [])

    def test_cancel_between_submission_and_receipt_recheck(self):
        result, starts, cancels = self.route(cancel_stage=3)
        self.assertEqual(result, "started")
        self.assertEqual(len(starts), 1)
        self.assertEqual(cancels, ["https://run.googleapis.com/v2/projects/dev/locations/test/jobs/runner/executions/runner-abcde:cancel"])

    def test_terminal_cancel_uses_only_exact_private_receipt(self):
        job = {"id": 8, "run_id": 9, "name": "private-ci-unit", "status": "completed",
               "conclusion": "cancelled", "labels": ["self-hosted", "taikun-cloud-run", "taikun-9-1-unit"]}
        record = {"repository": "org/private", "repository_id": 7, "job_id": 8, "run_id": 9,
                  "attempt": 1, "lane": "private-ci-unit", "runner_profile": "runner",
                  "execution": "projects/dev/locations/test/jobs/runner/executions/runner-abcde"}
        events = []
        def fake_api(url, token=None, body=None, method=None, headers=None):
            events.append(url)
            if "?alt=media" in url:
                return record
            return {}
        with patch.object(starter, "api", side_effect=fake_api), patch.object(starter, "log_json"):
            starter.cancel_completed_job("token", 7, "org/private", job)
            self.assertEqual(events, ["https://storage.googleapis.com/storage/v1/b/test/o/stock-runner-admissions%2Fexecutions%2F7%2F8.json?alt=media",
                                      "https://run.googleapis.com/v2/projects/dev/locations/test/jobs/runner/executions/runner-abcde:cancel"])
            for changed in ({"conclusion": "success"}, {"status": "queued"}, {"id": 99}, {"run_id": 99},
                            {"labels": ["taikun-9-2-unit", "self-hosted", "taikun-cloud-run"]}):
                with self.subTest(changed=changed):
                    self.assertFalse(starter.cancel_execution("token", record, dict(job, **changed)))
            self.assertFalse(starter.cancel_execution("token", dict(record, execution="projects/production/locations/test/jobs/runner/executions/runner-abcde"), job))
            self.assertEqual(len(events), 2)
            starter.cancel_completed_job("token", 99, "org/other", job)
            self.assertEqual(len(events), 3)

    def test_cancelled_runner_cleanup_checks_exact_name_and_busy_state(self):
        record = {"repository": "org/private", "runner_id": 11, "job_id": 8, "attempt": 1}
        with patch.object(starter, "api", return_value={"name": "taikun-8-1", "busy": False}) as api, patch.object(starter, "log_json"):
            starter.remove_cancelled_runner("token", record)
            self.assertEqual(api.call_args_list[-1].kwargs["method"], "DELETE")
            self.assertEqual(api.call_args_list[-1].args[0], starter.GITHUB + "/repos/org/private/actions/runners/11")
        for registration in ({"name": "taikun-8-2", "busy": False}, {"name": "taikun-8-1", "busy": True}):
            with patch.object(starter, "api", return_value=registration) as api:
                starter.remove_cancelled_runner("token", record)
                self.assertEqual(api.call_count, 1)

    def test_execution_receipt_uses_existing_writable_admission_prefix(self):
        with patch.object(starter, "api") as api:
            record = {"repository_id": 7, "job_id": 8, "execution": "test"}
            starter.store_execution("token", record)
            self.assertIn("name=stock-runner-admissions%2Fexecutions%2F7%2F8.json", api.call_args.args[0])
            self.assertIn("ifGenerationMatch=0", api.call_args.args[0])

    def test_cancel_receipt_not_yet_written_is_safe(self):
        with patch.object(starter, "api", side_effect=starter.HTTPError("test", 404, "missing", None, None)):
            starter.cancel_completed_job("token", 7, "org/private", {"id": 8, "conclusion": "cancelled"})

    def test_transient_github_read_visibility_retries(self):
        url = starter.GITHUB + "/repos/org/private/actions/jobs/8"
        missing = starter.HTTPError(url, 404, "Not found yet", None, None)
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"status":"queued"}'
        with patch.object(starter, "urlopen", side_effect=[missing, response]) as request, \
             patch.object(starter.time, "sleep") as sleep:
            self.assertEqual(starter.api(url), {"status": "queued"})
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_mutating_request_is_never_retried(self):
        url = starter.GITHUB + "/repos/org/private/actions/runners/generate-jitconfig"
        failed = starter.HTTPError(url, 503, "Unavailable", None, None)
        with patch.object(starter, "urlopen", side_effect=failed) as request, \
             patch.object(starter.time, "sleep") as sleep:
            with self.assertRaises(starter.HTTPError):
                starter.api(url, body={"name": "test"})
        self.assertEqual(request.call_count, 1)
        sleep.assert_not_called()

    def test_current_default_runner(self):
        result, targets = self.route()
        self.assertEqual(result, "started")
        self.assertTrue(targets[0].endswith("/jobs/runner:run"))

    def test_selected_lane_routes_only_to_approved_profile(self):
        result, targets = self.route(profile="runner-large", lane="unit")
        self.assertEqual(result, "started")
        self.assertTrue(targets[0].endswith("/jobs/runner-large:run"))
        result, targets = self.route(profile="runner-medium")
        self.assertEqual(result, "started")
        self.assertTrue(targets[0].endswith("/jobs/runner-medium:run"))

    def test_reviewed_pr_admission_uses_small_runner_only_for_pr_events(self):
        kwargs = {"profile": "runner-large", "lane": "unit",
                  "events": ["pull_request", "merge_group"],
                  "pr_admission_blobs": ["approved"]}
        result, targets = self.route(**kwargs)
        self.assertEqual(result, "started")
        self.assertTrue(targets[0].endswith("/jobs/runner-static:run"))
        for event_type, branch in (("merge_group", "gh-readonly-queue/main/test"),):
            with self.subTest(event_type=event_type):
                result, targets = self.route(**kwargs, event_type=event_type, head_branch=branch)
                self.assertEqual(result, "started")
                self.assertTrue(targets[0].endswith("/jobs/runner-large:run"))
        kwargs["pr_admission_blobs"] = ["other-workflow"]
        result, targets = self.route(**kwargs)
        self.assertEqual(result, "started")
        self.assertTrue(targets[0].endswith("/jobs/runner-large:run"))
        self.assertEqual(self.route(**kwargs, approve=False), ("workflow not approved", []))

    def test_other_workflow_is_rejected(self):
        self.assertEqual(self.route(workflow_path=".github/workflows/unapproved.yml"), ("ignored", []))

    def test_unknown_profile_and_lane_are_rejected(self):
        self.assertEqual(self.route(profile="unauthorized"), ("ignored", []))
        self.assertEqual(self.route(lane="unauthorized"), ("ignored", []))
        self.assertEqual(self.route(lane="unit", lane_jobs={"unit": "unauthorized"}), ("ignored", []))



    def test_merge_group_requires_queue_ref(self):
        self.assertEqual(self.route(event_type="merge_group"), ("ignored", []))
        self.assertEqual(self.route(event_type="merge_group", events=["merge_group"]), ("ignored", []))
        result, targets = self.route(event_type="merge_group", events=["pull_request", "merge_group"],
                                     head_branch="gh-readonly-queue/main/pr-11-a", lane="unit")
        self.assertEqual(result, "started")
        self.assertEqual(len(targets), 1)


    def test_unapproved_workflow_or_unexpected_runner_label_is_rejected(self):
        self.assertEqual(self.route(approve=False), ("workflow not approved", []))
        self.assertEqual(self.route(labels=["ubuntu-latest", "taikun-cloud-run"]), ("ignored", []))

if __name__ == "__main__":
    unittest.main()
