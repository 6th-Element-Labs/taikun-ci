"""GitHub workflow_job webhook -> exactly one ephemeral Cloud Run runner."""
import base64
import hashlib
import hmac
import json
import math
import os
import re
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

GITHUB = "https://api.github.com"
PROJECT = os.environ["PROJECT"]
REGION = os.environ["REGION"]
BUCKET = os.environ["BUCKET"]
JOB = os.environ["RUN_JOB"]
RUN_JOBS = set(json.loads(os.getenv("RUN_JOBS", json.dumps([JOB]))))
REPOS = json.loads(os.environ["REPOSITORIES"])
WORKFLOW = ".github/workflows/private-ci.yml"
JOB_NAME = "private-ci"


def api(url, token=None, body=None, method=None, headers=None):
    fields = dict(headers or {})
    if token:
        fields["Authorization"] = "Bearer " + token
    if url.startswith(GITHUB + "/"):
        fields.update({"Accept": "application/vnd.github+json",
                       "X-GitHub-Api-Version": "2022-11-28"})
    if body is not None and not isinstance(body, bytes):
        body = json.dumps(body).encode()
        fields["Content-Type"] = "application/json"
    req = Request(url, data=body, method=method, headers=fields)
    # New workflow/job objects can become temporarily invisible immediately
    # after GitHub queues them. Retry only read-only GitHub requests, before
    # making an admission claim or creating a runner.
    attempts = 4 if url.startswith(GITHUB + "/") and req.get_method() == "GET" else 1
    for attempt in range(attempts):
        try:
            with urlopen(req, timeout=20) as res:
                raw = res.read()
                return json.loads(raw) if raw else None
        except HTTPError as exc:
            if attempt + 1 == attempts or exc.code not in (404, 409, 429, 502, 503, 504):
                raise
            time.sleep(attempt + 1)


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=")


def app_token(secret, installation_id, repo_id, permissions=None):
    now = int(time.time())
    claims = {"iat": now - 30, "exp": now + 480, "iss": str(secret["client_id"])}
    unsigned = b64(b'{"alg":"RS256","typ":"JWT"}') + b"." + b64(json.dumps(claims).encode())
    with tempfile.NamedTemporaryFile() as pem:
        pem.write(secret["pem"].encode())
        pem.flush()
        signature = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", pem.name],
            input=unsigned, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True
        ).stdout
    jwt = (unsigned + b"." + b64(signature)).decode()
    requested = permissions or {"administration": "write", "actions": "read", "contents": "read"}
    issued = api(f"{GITHUB}/app/installations/{installation_id}/access_tokens", jwt,
                 {"repository_ids": [repo_id], "permissions": requested})
    if {k: v for k, v in issued["permissions"].items() if k != "metadata"} != requested:
        raise ValueError("Unexpected installation token permissions")
    return issued["token"]


def google_token():
    return api("http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
               headers={"Metadata-Flavor": "Google"})["access_token"]


def claim_key(token, key):
    # A create-only object is an idempotency receipt, not a queue.
    query = urlencode({"uploadType": "media", "name": key, "ifGenerationMatch": 0})
    try:
        api(f"https://storage.googleapis.com/upload/storage/v1/b/{BUCKET}/o?{query}",
            token, b"queued", headers={"Content-Type": "text/plain"})
        return True
    except HTTPError as exc:
        if exc.code == 412:
            return False
        raise


def claim(token, repo_id, job_id, attempt):
    return claim_key(token, f"stock-runner-admissions/{repo_id}/{job_id}/{attempt}")


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None else None
    except ValueError:
        return None


def elapsed(start, end):
    left, right = timestamp(start), timestamp(end)
    if left is None or right is None or right < left:
        return None
    return (right - left).total_seconds()


def log_json(record):
    print(json.dumps(record, separators=(",", ":"), sort_keys=True), flush=True)


# Budget reservations are expressed in integer millionths of a USD. The policy
# is trusted configuration, never a value supplied by a queued workflow.
BUDGET_POLICY = json.loads(os.getenv("CI_BUDGET_POLICY", "{}"))
BUDGET_TAILS = {}


def budget_entry(token, prefix, sequence):
    key = quote(f"{prefix}/{sequence:09d}.json", safe="")
    try:
        entry = api(f"https://storage.googleapis.com/storage/v1/b/{BUCKET}/o/{key}?alt=media", token)
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if not isinstance(entry, dict) or entry.get("sequence") != sequence:
        raise ValueError("Invalid CI budget ledger entry")
    return entry


def budget_tail(token, prefix):
    """Find the contiguous immutable ledger's current end across instances."""
    lower = BUDGET_TAILS.get(prefix, 0)
    last = budget_entry(token, prefix, lower) if lower else None
    if lower and last is None:
        raise ValueError("Missing CI budget ledger entry")
    upper = lower + 1
    while True:
        entry = budget_entry(token, prefix, upper)
        if entry is None:
            break
        lower, last = upper, entry
        upper *= 2
    while upper - lower > 1:
        middle = (lower + upper) // 2
        entry = budget_entry(token, prefix, middle)
        if entry is None:
            upper = middle
        else:
            lower, last = middle, entry
    BUDGET_TAILS[prefix] = lower
    return lower, last


def budget_append(token, prefix, sequence, record):
    query = urlencode({"uploadType": "media", "name": f"{prefix}/{sequence:09d}.json",
                       "ifGenerationMatch": 0})
    try:
        api(f"https://storage.googleapis.com/upload/storage/v1/b/{BUCKET}/o?{query}", token, record)
        return True
    except HTTPError as exc:
        if exc.code == 412:
            return False
        raise


def effective_budget_limit(scope, period, key):
    base = scope[f"{period}_micros"]
    if type(base) is not int or base < 0:
        raise ValueError("Invalid CI budget limit")
    override = scope.get(f"{period}_overrides", {}).get(key)
    if override is None:
        return base, None
    limit, approval = override.get("limit_micros"), override.get("approval_reference")
    if type(limit) is not int or limit <= base or not isinstance(approval, str) or not approval.strip():
        raise ValueError("Invalid approved temporary CI budget increase")
    return limit, approval


def budget_scope(repo_id):
    scope = BUDGET_POLICY.get("repositories", {}).get(str(repo_id))
    return BUDGET_POLICY.get("default") if scope is None else scope


def budget_prefix(scope, month):
    name = scope["scope"]
    if not re.fullmatch(r"[a-z0-9-]{1,40}", name):
        raise ValueError("Invalid CI budget scope")
    return f"ci-budget-counters/{name}/{month}"


def reservation_key(reservation):
    return f"{reservation['repository_id']}/{reservation['job_id']}/{reservation['attempt']}"


def reservation_state(record):
    state = {key: record[key] for key in ("repository_id", "job_id", "attempt", "profile", "day",
                                         "reservation_micros", "sequence")}
    if "unit_rates" in record:
        state["unit_rates"] = record["unit_rates"]
    return state


def budget_pending(token, prefix, sequence, last):
    """Recover outstanding reservations from a checkpoint and any legacy writers.

    An old revision can append a reservation while traffic moves to the new
    revision. Its record lacks the pending snapshot, but preserves the totals.
    Replay only that legacy suffix from the last checkpoint.
    """
    legacy = []
    while sequence and "pending" not in last:
        legacy.append(reservation_state(last))
        sequence -= 1
        last = budget_entry(token, prefix, sequence) if sequence else None
        if sequence and last is None:
            raise ValueError("Missing CI budget ledger entry")
    pending = dict(last["pending"]) if last is not None else {}
    for reservation in reversed(legacy):
        key = reservation_key(reservation)
        if key in pending:
            raise ValueError("Duplicate CI budget reservation")
        pending[key] = reservation
    return pending


def budget_totals(days, monthly, pending, day):
    outstanding = sum(item["reservation_micros"] for item in pending.values())
    daily_outstanding = sum(item["reservation_micros"] for item in pending.values() if item["day"] == day)
    today = days.get(day, 0)
    if (any(type(value) is not int or value < 0 for value in (*days.values(), monthly, outstanding, daily_outstanding))
            or sum(days.values()) != monthly or outstanding > monthly or daily_outstanding > today):
        raise ValueError("Invalid CI budget ledger total")
    return {"daily_micros": today, "monthly_micros": monthly,
            "daily_settled_micros": today - daily_outstanding, "monthly_settled_micros": monthly - outstanding,
            "daily_outstanding_micros": daily_outstanding, "monthly_outstanding_micros": outstanding}


def configured_unit_rates(rates=None):
    if rates is None:
        rates = BUDGET_POLICY.get("unit_rates", {"cpu": 18, "memory": 2})
    if any(type(rates.get(key)) is not int or rates[key] <= 0 for key in ("cpu", "memory")):
        raise ValueError("Invalid CI regional unit rates")
    return {"cpu": rates["cpu"], "memory": rates["memory"]}


def execution_rate(execution, reservation):
    """Gross current regional list-price microdollars per second.

    Read actual provisioned resources from Cloud Run, not workflow inputs.
    Unknown resource units must leave the reservation in place.
    """
    rates = configured_unit_rates(reservation.get("unit_rates"))
    rate = Decimal(0)
    for container in execution["template"]["containers"]:
        limits = container["resources"]["limits"]
        cpu_value, memory_value = limits["cpu"], limits["memory"]
        cores = Decimal(cpu_value[:-1]) / 1000 if cpu_value.endswith("m") else Decimal(cpu_value)
        size = re.fullmatch(r"(\d+(?:\.\d+)?)(Gi|Mi|Ki)?", memory_value)
        if not size:
            raise ValueError("Unsupported CI memory unit")
        gib = Decimal(size[1]) / {None: 1073741824, "Ki": 1048576, "Mi": 1024, "Gi": 1}[size[2]]
        if not cores.is_finite() or cores <= 0 or gib <= 0:
            raise ValueError("Invalid CI execution resources")
        rate += cores * rates["cpu"] + gib * rates["memory"]
    if rate <= 0:
        raise ValueError("Missing CI execution resources")
    return rate


def completed_execution_cost(reservation, execution, expected_name):
    """Settle only a terminal one-task execution with retries disabled."""
    if (execution.get("name") != expected_name or execution.get("taskCount") != 1
            or execution.get("runningCount", 0) != 0 or execution.get("retriedCount", 0) != 0
            or execution.get("template", {}).get("maxRetries") != 0
            or sum(execution.get(k, 0) for k in ("succeededCount", "failedCount", "cancelledCount")) != 1):
        return None
    seconds = elapsed(execution.get("startTime"), execution.get("completionTime"))
    if seconds is None:
        return None
    # Include the observed execution lifetime and Cloud Run's one-minute
    # minimum. This is a conservative realized compute estimate, not an
    # invoice charge; startup/teardown within that lifetime are included.
    billed_seconds = max(60, math.ceil(seconds))
    rate = execution_rate(execution, reservation)
    return {"reservation": reservation, "actual_micros": math.ceil(rate * billed_seconds),
            "execution": expected_name, "billed_seconds": billed_seconds,
            "rate_micros_per_second": str(rate), "basis": "cloud_run_terminal_execution"}


def budget_execution_cost(token, reservation):
    key = quote(execution_key(reservation["repository_id"], reservation["job_id"]), safe="")
    try:
        receipt = api(f"https://storage.googleapis.com/storage/v1/b/{BUCKET}/o/{key}?alt=media", token)
        if any(receipt.get(field) != reservation[field] for field in ("repository_id", "job_id", "attempt")):
            return None
        profile, execution = reservation["profile"], receipt.get("execution")
        if receipt.get("runner_profile") != profile or not execution_path(execution, profile):
            return None
        # A field mask avoids acquiring or logging any per-run runner config.
        fields = urlencode({"fields": "name,startTime,completionTime,taskCount,runningCount,succeededCount,"
                                      "failedCount,cancelledCount,retriedCount,template(maxRetries,containers(resources(limits)))"})
        evidence = api(f"https://run.googleapis.com/v2/{execution}?{fields}", token)
        return completed_execution_cost(reservation, evidence, execution)
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def settle_budget(token, prefix, candidates, checkpoint=False):
    """Append a single atomic settlement record, consuming pending entries once."""
    for _ in range(20):
        sequence, last = budget_tail(token, prefix)
        pending = budget_pending(token, prefix, sequence, last)
        last = last or {"days": {}, "monthly_micros": 0}
        days, monthly = dict(last["days"]), last["monthly_micros"]
        settled = []
        for candidate in candidates:
            reservation = candidate["reservation"]
            key = reservation_key(reservation)
            if pending.get(key) != reservation:
                continue
            actual = candidate["actual_micros"]
            if type(actual) is not int or actual < 0:
                raise ValueError("Invalid CI realized compute")
            adjustment = actual - reservation["reservation_micros"]
            day = reservation["day"]
            days[day] += adjustment
            monthly += adjustment
            settled.append({**reservation, **{k: v for k, v in candidate.items() if k != "reservation"},
                            "adjustment_micros": adjustment})
            del pending[key]
        if not settled and not (checkpoint and "pending" not in last and sequence):
            return []
        # Validate before publishing the next immutable state.
        day = datetime.now(timezone.utc).date().isoformat()
        totals = budget_totals(days, monthly, pending, day)
        record = {"sequence": sequence + 1, "day": day, "days": days, "monthly_micros": monthly,
                  "pending": pending, "settlements": settled}
        if budget_append(token, prefix, sequence + 1, record):
            BUDGET_TAILS[prefix] = sequence + 1
            log_json({"ci_event": "budget_settled", "scope": prefix.split("/")[1],
                      "sequence": sequence + 1, "settlements": settled, **totals})
            return settled
    raise RuntimeError("CI budget ledger busy")


def reconcile_budget(token, prefix, repo_id=None, job_id=None):
    sequence, last = budget_tail(token, prefix)
    pending = budget_pending(token, prefix, sequence, last)
    candidates = [item for item in pending.values() if (repo_id is None or item["repository_id"] == repo_id)
                  and (job_id is None or item["job_id"] == job_id)]
    if not candidates:
        return
    completed, errors = [], 0
    with ThreadPoolExecutor(max_workers=min(len(candidates), 8)) as pool:
        for result in [pool.submit(budget_execution_cost, token, item) for item in candidates]:
            try:
                cost = result.result()
                if cost is not None:
                    completed.append(cost)
            except Exception:
                # Unavailable or invalid evidence keeps the full reservation.
                errors += 1
    if errors:
        log_json({"ci_event": "budget_settlement_unavailable", "scope": prefix.split("/")[1],
                  "execution_count": errors})
    if completed:
        settle_budget(token, prefix, completed)


def reconcile_completed_job(token, repo_id, job_id):
    scope = budget_scope(repo_id)
    if scope is None:
        return
    now = datetime.now(timezone.utc)
    months = {now.strftime("%Y-%m"), (now - timedelta(days=1)).strftime("%Y-%m")}
    for month in months:
        reconcile_budget(token, budget_prefix(scope, month), repo_id, job_id)


def reserve_budget(token, repo_id, profile, timeout, job_id, attempt):
    """Reserve maximum compute before launch; settle finished runners first."""
    scope = budget_scope(repo_id)
    if scope is None:
        raise ValueError("CI spending policy is required for every enrolled repository")
    scope_name = scope["scope"]
    now = datetime.now(timezone.utc)
    day = now.date().isoformat()
    daily_cap, daily_approval = effective_budget_limit(scope, "daily", day)
    monthly_cap, monthly_approval = effective_budget_limit(scope, "monthly", day[:7])
    pricing = BUDGET_POLICY["profiles"][profile]
    seconds = pricing["timeout_seconds"] if timeout is None else timeout
    rate, buffer = pricing["rate_micros_per_second"], pricing["startup_buffer_seconds"]
    if any(type(value) is not int or value <= 0 for value in (rate, seconds, buffer)):
        raise ValueError("Invalid CI budget runner profile")
    charge = rate * (max(seconds, 60) + buffer)
    prefix = budget_prefix(scope, day[:7])
    # Also close late executions admitted just before a month boundary. The
    # reservation and its realized charge stay on the original admission day.
    previous_month = (now - timedelta(days=1)).strftime("%Y-%m")
    if previous_month != day[:7]:
        reconcile_budget(token, budget_prefix(scope, previous_month))
    reconcile_budget(token, prefix)
    for _ in range(20):
        sequence, last = budget_tail(token, prefix)
        pending = budget_pending(token, prefix, sequence, last)
        last = last or {"monthly_micros": 0, "days": {}}
        days, total = dict(last["days"]), last["monthly_micros"]
        totals = budget_totals(days, total, pending, day)
        today = totals["daily_micros"]
        blocked = [period for period, exceeded in (("daily", today + charge > daily_cap),
                                                      ("monthly", total + charge > monthly_cap)) if exceeded]
        allowed = not blocked
        if not allowed and scope.get("mode", "enforce") != "observe":
            log_json({"ci_event": "budget_denied", "scope": scope_name, "repository_id": repo_id,
                      "job_id": job_id, "attempt": attempt, "profile": profile,
                      "reservation_micros": charge, "daily_cap_micros": daily_cap,
                      "monthly_cap_micros": monthly_cap, "blocked_by": "+".join(blocked), **totals})
            return False
        record = {"sequence": sequence + 1, "day": day, "days": days,
                  "monthly_micros": total + charge, "reservation_micros": charge,
                  "repository_id": repo_id, "job_id": job_id, "attempt": attempt,
                  "profile": profile, "within_limit": allowed, "unit_rates": configured_unit_rates(),
                  "daily_cap_micros": daily_cap, "monthly_cap_micros": monthly_cap,
                  "daily_approval": daily_approval, "monthly_approval": monthly_approval}
        reservation = reservation_state(record)
        key = reservation_key(reservation)
        if key in pending:
            raise ValueError("Duplicate CI budget reservation")
        days[day] = today + charge
        pending[key] = reservation
        record["pending"] = pending
        if budget_append(token, prefix, sequence + 1, record):
            BUDGET_TAILS[prefix] = sequence + 1
            log_json({"ci_event": "budget_reserved", "scope": scope_name,
                      **{k: v for k, v in record.items() if k != "pending"},
                      **budget_totals(days, total + charge, pending, day)})
            return {"prefix": prefix, "reservation": reservation}
    raise RuntimeError("CI budget ledger busy")


CANCELLED_CONCLUSIONS = {"cancelled", "timed_out", "startup_failure"}


def execution_key(repo_id, job_id):
    return f"stock-runner-admissions/executions/{repo_id}/{job_id}.json"


def execution_path(execution, profile):
    prefix = f"projects/{PROJECT}/locations/{REGION}/jobs/{profile}/executions/"
    return (profile in RUN_JOBS and isinstance(execution, str)
            and re.fullmatch(re.escape(prefix + profile + "-") + r"[a-z0-9-]+", execution) is not None)


def store_execution(token, record):
    key = execution_key(record["repository_id"], record["job_id"])
    query = urlencode({"uploadType": "media", "name": key, "ifGenerationMatch": 0})
    api(f"https://storage.googleapis.com/upload/storage/v1/b/{BUCKET}/o?{query}", token, record)


def cancel_execution(token, record, job):
    """Release only the exact admitted execution of a terminal cancelled job."""
    lane = job.get("name", "")
    suffix = "-" + lane.removeprefix("private-ci-") if lane != JOB_NAME else ""
    labels = ["self-hosted", "taikun-cloud-run", f"taikun-{record['run_id']}-{record['attempt']}" + suffix]
    if (job.get("status") != "completed" or job.get("conclusion") not in CANCELLED_CONCLUSIONS
            or job.get("id") != record["job_id"] or job.get("run_id") != record["run_id"]
            or lane != record["lane"] or sorted(job.get("labels") or []) != sorted(labels)
            or not execution_path(record.get("execution"), record.get("runner_profile"))):
        return False
    try:
        api(f"https://run.googleapis.com/v2/{record['execution']}:cancel", token, {})
    except HTTPError as exc:
        # The GitHub runner may already have exited before the terminal event arrives.
        if exc.code not in (404, 409, 400):
            raise
        log_json({"ci_event": "execution_cancel_not_running", "repository": record["repository"],
                  "job_id": record["job_id"], "execution": record["execution"], "http_status": exc.code})
        return False
    log_json({"ci_event": "execution_cancel_requested", "repository": record["repository"],
              "run_id": record["run_id"], "job_id": record["job_id"], "execution": record["execution"]})
    return True


def remove_cancelled_runner(github, record):
    """Remove the exact no-longer-needed one-use registration, never another runner."""
    runner_id = record.get("runner_id")
    if type(runner_id) is not int or runner_id <= 0:
        return
    root = f"{GITHUB}/repos/{record['repository']}/actions/runners/{runner_id}"
    try:
        registration = api(root, github)
        expected = f"taikun-{record['job_id']}-{record['attempt']}"
        if not isinstance(registration, dict) or registration.get("name") != expected or registration.get("busy") is not False:
            return
        api(root, github, method="DELETE")
        log_json({"ci_event": "cancelled_runner_removed", "repository": record["repository"],
                  "job_id": record["job_id"], "runner_id": runner_id})
    except HTTPError as exc:
        if exc.code != 404:
            raise


def cancel_completed_job(token, repo_id, owner, job, secret=None, installation_id=None):
    if job.get("conclusion") not in CANCELLED_CONCLUSIONS:
        return
    key = quote(execution_key(repo_id, job["id"]), safe="")
    try:
        record = api(f"https://storage.googleapis.com/storage/v1/b/{BUCKET}/o/{key}?alt=media", token)
    except HTTPError as exc:
        # A terminal webhook may race the execution receipt. Admission rechecks
        # the live GitHub job immediately after persisting this receipt.
        if exc.code == 404:
            return
        raise
    if record.get("repository_id") == repo_id and record.get("repository") == owner:
        if cancel_execution(token, record, job) and secret and type(installation_id) is int and installation_id > 0:
            github = app_token(secret, installation_id, repo_id)
            try:
                remove_cancelled_runner(github, record)
            finally:
                api(GITHUB + "/installation/token", github, method="DELETE")


def job_completion(event, secret=None):
    """Record signed GitHub job metadata once; telemetry never qualifies a commit."""
    repo = event.get("repository", {})
    owner = repo.get("full_name")
    policy = REPOS.get(owner)
    job = event.get("workflow_job", {})
    name, job_id, run_id = job.get("name", ""), job.get("id"), job.get("run_id")
    if (event.get("action") != "completed" or not policy or repo.get("private") is not True
            or repo.get("id") != policy["id"] or job.get("status") != "completed"
            or not all(type(value) is int and value > 0 for value in (job_id, run_id))
            or not re.fullmatch(r"private-ci(?:-[a-z0-9][a-z0-9-]{0,39})?", name)
            or "taikun-cloud-run" not in (job.get("labels") or [])):
        return "ignored"
    conclusion = job.get("conclusion")
    if conclusion not in ("success", "failure", "cancelled", "skipped", "timed_out", "action_required", "neutral", "stale", "startup_failure"):
        conclusion = "unknown"
    record = {"ci_event": "job_completed", "repository": owner, "repository_id": policy["id"],
              "run_id": run_id, "job_id": job_id, "lane": name, "conclusion": conclusion,
              "queue_seconds": elapsed(job.get("created_at"), job.get("started_at")),
              "job_seconds": elapsed(job.get("started_at"), job.get("completed_at"))}
    # Job IDs identify a single attempt. A redelivered signed webhook must not
    # double-count the completion. Keep the original runner admission receipt.
    try:
        token = google_token()
        # Cancellation is safe to retry on redelivery, even if telemetry was
        # already recorded. It cannot qualify or modify a GitHub check.
        if conclusion in CANCELLED_CONCLUSIONS:
            try:
                cancel_completed_job(token, policy["id"], owner, job, secret, event.get("installation", {}).get("id"))
            except Exception as exc:
                print(f"CI cancellation unavailable: {type(exc).__name__}", flush=True)
        # The signed notification only wakes settlement; provider metadata supplies the cost.
        try:
            reconcile_completed_job(token, policy["id"], job_id)
        except Exception as exc:
            print(f"CI budget settlement unavailable: {type(exc).__name__}", flush=True)
        if not claim_key(token, f"stock-runner-admissions/{policy['id']}/{job_id}/completed"):
            return "duplicate completion"
        log_json(record)
        return "completion recorded"
    except Exception as exc:
        print(f"CI telemetry unavailable: {type(exc).__name__}", flush=True)
        return "completion telemetry unavailable"


def start(event, secret):
    if event.get("action") != "queued":
        return "ignored"
    repo = event.get("repository", {})
    owner = repo.get("full_name")
    policy = REPOS.get(owner)
    if not policy or repo.get("id") != policy["id"] or repo.get("private") is not True:
        return "ignored"
    job = event.get("workflow_job", {})
    job_name = job.get("name", "")
    if (job_name != JOB_NAME and not re.fullmatch(r"private-ci-[a-z0-9][a-z0-9-]{0,39}", job_name)
            or job.get("status") != "queued"):
        return "ignored"
    job_id, run_id = job.get("id"), job.get("run_id")
    installation = event.get("installation", {}).get("id")
    if not all(isinstance(n, int) and n > 0 for n in (job_id, run_id, installation)):
        return "ignored"
    if "taikun-cloud-run" not in job.get("labels", []):
        return "ignored"
    github = app_token(secret, installation, policy["id"])
    runner = None
    submitted = False
    launch_attempted = False
    reservation = None
    try:
        root = f"{GITHUB}/repos/{owner}"
        run = api(f"{root}/actions/runs/{run_id}", github)
        live = api(f"{root}/actions/jobs/{job_id}", github)
        attempt = run["run_attempt"]
        sha = run.get("head_sha", "")
        workflow_path = run.get("path", "").split("@", 1)[0]
        event_type = run.get("event")
        if workflow_path != WORKFLOW:
            return "ignored"
        lane = job_name.removeprefix("private-ci-") if job_name != JOB_NAME else ""
        if lane and lane not in policy.get("lanes", []):
            return "ignored"
        label = f"taikun-{run_id}-{attempt}" + (f"-{lane}" if lane else "")
        labels = ["self-hosted", "taikun-cloud-run", label]
        if (event_type not in policy.get("events", ["pull_request", "merge_group"]) or
                (event_type == "merge_group" and
                 not run.get("head_branch", "").startswith("gh-readonly-queue/")) or
                run.get("repository", {}).get("id") != policy["id"] or
                (run.get("head_repository") or {}).get("id") != policy["id"] or
                not re.fullmatch(r"[0-9a-f]{40}", sha) or
                live.get("status") != "queued" or live.get("run_id") != run_id or
                live.get("name") != job_name or sorted(live.get("labels", [])) != sorted(labels) or
                sorted(job.get("labels", [])) != sorted(labels)):
            return "ignored"
        workflow = api(f"{root}/contents/{workflow_path}?ref={sha}", github)
        if workflow.get("sha") not in policy.get("workflow_blobs", []):
            return "workflow not approved"
        run_job = policy.get("lane_run_jobs", {}).get(lane, policy.get("run_job", JOB))
        if event_type == "pull_request" and workflow.get("sha") in policy.get("pr_admission_blobs", []):
            run_job = policy.get("pr_run_job", run_job)
        if run_job not in RUN_JOBS:
            return "ignored"
        timeout = None
        gcp = google_token()
        if not claim(gcp, policy["id"], job_id, attempt):
            return "duplicate"
        reservation = reserve_budget(gcp, policy["id"], run_job, timeout, job_id, attempt)
        if not reservation:
            return "CI budget exhausted; no runner launched"
        runner = api(f"{root}/actions/runners/generate-jitconfig", github, {
            "name": f"taikun-{job_id}-{attempt}",
            "runner_group_id": 1,
            "labels": labels,
            "work_folder": "_work",
        })
        env = [{"name": "JIT_CONFIG", "value": runner["encoded_jit_config"]}]
        overrides = {"containerOverrides": [{"name": "runner", "env": env}]}
        # A superseding push can cancel a queued GitHub job while setup is
        # running. Do not start billable compute for a job that is already terminal.
        if api(f"{root}/actions/jobs/{job_id}", github).get("status") != "queued":
            return "job no longer queued"
        launch_attempted = True
        operation = api(f"https://run.googleapis.com/v2/projects/{PROJECT}/locations/{REGION}/jobs/{run_job}:run",
                        gcp, {"overrides": overrides})
        submitted = True
        operation = operation if isinstance(operation, dict) else {}
        metadata = operation.get("metadata") or {}
        execution = metadata.get("name") if isinstance(metadata, dict) else None
        # Record only the execution and operation resource names, never the
        # Cloud Run response body or one-use runner configuration.
        operation_prefix = f"projects/{PROJECT}/locations/{REGION}/operations/"
        operation_name = operation.get("name")
        record = {"ci_event": "execution_admitted", "repository": owner, "repository_id": policy["id"],
                  "run_id": run_id, "attempt": attempt, "job_id": job_id, "lane": job_name,
                  "head_sha": sha, "event": event_type, "runner_profile": run_job,
                  "runner_id": runner["runner"]["id"],
                  "execution": execution if execution_path(execution, run_job) else None,
                  "operation": operation_name if isinstance(operation_name, str) and operation_name.startswith(operation_prefix) else None}
        log_json(record)
        if record["execution"]:
            try:
                store_execution(gcp, record)
            except HTTPError as exc:
                print(f"CI execution receipt unavailable: HTTP {exc.code}", flush=True)
            except Exception as exc:
                print(f"CI execution receipt unavailable: {type(exc).__name__}", flush=True)
            try:
                # Close the race when cancellation arrives before the immutable
                # receipt exists. Subsequent cancellations use the completion webhook.
                live = api(f"{root}/actions/jobs/{job_id}", github)
                if cancel_execution(gcp, record, live):
                    remove_cancelled_runner(github, record)
            except Exception as exc:
                print(f"CI cancellation recheck unavailable: {type(exc).__name__}", flush=True)
        print(f"Started {owner} run={run_id} job={job_id} attempt={attempt}", flush=True)
        return "started"
    finally:
        # Only a definitely unsubmitted launch can settle at zero; an ambiguous
        # Cloud Run POST retains the reservation until provider evidence arrives.
        if isinstance(reservation, dict) and not launch_attempted:
            try:
                settle_budget(gcp, reservation["prefix"], [{"reservation": reservation["reservation"],
                              "actual_micros": 0, "basis": "controller_no_launch_attempt"}])
            except Exception as exc:
                print(f"CI unused reservation settlement unavailable: {type(exc).__name__}", flush=True)
        if runner and not submitted:
            try:
                api(f"{root}/actions/runners/{runner['runner']['id']}", github, method="DELETE")
            except Exception:
                pass
        try:
            api(GITHUB + "/installation/token", github, method="DELETE")
        except Exception:
            pass


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, status, message):
        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(message.encode())

    def do_GET(self):
        self.respond(200 if self.path == "/healthz" else 404, "ready")

    def do_POST(self):
        if self.path != "/github":
            return self.respond(404, "not found")
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1_048_576:
                return self.respond(413, "invalid body")
            raw = self.rfile.read(size)
            with open(os.getenv("GITHUB_APP_SECRET_FILE", "/secrets/github/app.json"), encoding="utf-8") as handle:
                secret = json.load(handle)
            signature = "sha256=" + hmac.new(secret["webhook_secret"].encode(), raw, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(signature, self.headers.get("X-Hub-Signature-256", "")):
                return self.respond(403, "invalid signature")
            kind = self.headers.get("X-GitHub-Event")
            if kind == "workflow_job":
                event = json.loads(raw)
                message = job_completion(event, secret) if event.get("action") == "completed" else start(event, secret)
            else:
                return self.respond(200, "ignored")
            return self.respond(200, message)
        except HTTPError as exc:
            print(f"Upstream request failed: HTTP {exc.code}", flush=True)
            return self.respond(502, "upstream request failed; inspect private logs")
        except Exception as exc:
            print(f"Starter error: {type(exc).__name__}", flush=True)
            return self.respond(503, "starter unavailable")


if __name__ == "__main__":
    ThreadingHTTPServer(("", int(os.getenv("PORT", "8080"))), Handler).serve_forever()
