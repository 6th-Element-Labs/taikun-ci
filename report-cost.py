#!/usr/bin/env python3
"""Allocate measured Cloud Run CI compute usage by private execution receipt."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError

PROJECT = None
REGION = None
PROFILES = []
CPU_RATE = 0.000018
MEMORY_RATE = 0.000002


def command(*args, env=None):
    return subprocess.check_output(args, text=True, env=env).strip()


def gcloud(*args):
    return command("gcloud", *args)


def utc(value):
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def stamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def api(url, token):
    req = Request(url, headers={"Authorization": "Bearer " + token})
    with urlopen(req, timeout=30) as response:
        return json.load(response)


def read_logs(start, end, selector):
    filter_text = f'timestamp>="{stamp(start)}" AND timestamp<"{stamp(end)}" AND {selector}'
    records = json.loads(gcloud("logging", "read", filter_text, "--project", PROJECT, "--limit=10000",
                                 "--format=json(timestamp,labels,resource.labels.job_name,textPayload,jsonPayload)"))
    if len(records) == 10000:
        raise RuntimeError("Log result limit reached; use a shorter reporting window")
    return records


def receipts(start, end):
    selector = 'resource.type="cloud_run_revision" AND resource.labels.service_name="taikun-ci-starter"'
    return read_logs(start, end, selector + ' AND jsonPayload.ci_event="execution_admitted"')


def name_of(resource):
    return resource.rsplit("/", 1)[-1] if isinstance(resource, str) else None


def exact_mapping(records):
    by_execution = defaultdict(set)
    for row in records:
        p = row.get("jsonPayload") or {}
        name = name_of(p.get("execution"))
        owner = p.get("repository", "")
        if name and isinstance(owner, str) and "/" in owner:
            by_execution[name].add(owner)
    return {name: next(iter(owners)) for name, owners in by_execution.items() if len(owners) == 1}


def memory_gib(value):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)(Gi|Mi|Ki)?", value)
    if not match:
        raise ValueError(f"Unsupported Cloud Run memory quantity: {value}")
    return float(match[1]) * {"Gi": 1, "Mi": 1/1024, "Ki": 1/1048576, None: 1/1073741824}[match[2]]


def cpu(value):
    return float(value[:-1]) / 1000 if value.endswith("m") else float(value)


def executions(profile, start, end, token):
    fields = "executions(name,createTime,startTime,completionTime,taskCount,template(containers(resources(limits))),succeededCount,failedCount),nextPageToken"
    base = f"https://run.googleapis.com/v2/projects/{PROJECT}/locations/{REGION}/jobs/{profile}/executions"
    rows, page = [], None
    while True:
        params = {"pageSize": 100, "fields": fields}
        if page:
            params["pageToken"] = page
        try:
            result = api(base + "?" + urlencode(params), token)
        except HTTPError as error:
            if error.code == 404 and not page:
                return []
            raise
        batch = result.get("executions", [])
        for item in batch:
            begun, completed = utc(item.get("startTime")), utc(item.get("completionTime"))
            if not begun or begun >= end or (completed and completed < start):
                continue
            finish = completed or end
            whole = (finish - begun).total_seconds()
            overlap = (min(end, finish) - max(start, begun)).total_seconds()
            if whole <= 0 or overlap <= 0:
                continue
            limits = [container["resources"]["limits"] for container in item["template"]["containers"]]
            seconds = max(60, whole) * overlap / whole * item.get("taskCount", 1)
            rows.append({"execution": name_of(item["name"]), "profile": profile,
                         "cpu_weight": seconds * sum(cpu(x["cpu"]) for x in limits),
                         "memory_weight": seconds * sum(memory_gib(x["memory"]) for x in limits)})
        page = result.get("nextPageToken")
        if not page or not batch or utc(batch[-1]["createTime"]) < start - timedelta(hours=2):
            return rows


def measured(metric, start, end, token):
    selector = f'metric.type="run.googleapis.com/container/{metric}/allocation_time" AND resource.type="cloud_run_job"'
    params = {"filter": selector, "interval.startTime": stamp(start), "interval.endTime": stamp(end),
              "aggregation.alignmentPeriod": f"{int((end-start).total_seconds())}s",
              "aggregation.perSeriesAligner": "ALIGN_SUM", "aggregation.crossSeriesReducer": "REDUCE_SUM",
              "aggregation.groupByFields": "resource.label.job_name", "view": "FULL", "pageSize": 1000}
    result = api(f"https://monitoring.googleapis.com/v3/projects/{PROJECT}/timeSeries?" + urlencode(params), token)
    return {row["resource"]["labels"]["job_name"]: sum(float(point["value"].get("doubleValue", 0)) for point in row["points"])
            for row in result.get("timeSeries", [])}


def allocate(rows, mapping, cpu_seconds, memory_seconds, enrolled):
    totals = defaultdict(lambda: [0.0, 0.0])
    allocated = defaultdict(lambda: {"executions": 0, "cpu_seconds": 0.0, "gib_seconds": 0.0, "gross_compute_usd": 0.0})
    for row in rows:
        sums = totals[row["profile"]]
        sums[0] += row["cpu_weight"]
        sums[1] += row["memory_weight"]
    assigned = defaultdict(lambda: [0.0, 0.0])
    for row in rows:
        profile = row["profile"]
        owner = mapping.get(row["execution"], "unattributed")
        if owner not in enrolled:
            owner = "unattributed"
        stats = allocated[owner]
        stats["executions"] += 1
        weights = totals[profile]
        actual_cpu = cpu_seconds.get(profile, 0)
        actual_memory = memory_seconds.get(profile, 0)
        cpu_share = row["cpu_weight"] * actual_cpu / max(weights[0], actual_cpu) if actual_cpu else 0
        memory_share = row["memory_weight"] * actual_memory / max(weights[1], actual_memory) if actual_memory else 0
        stats["cpu_seconds"] += cpu_share
        stats["gib_seconds"] += memory_share
        assigned[profile][0] += cpu_share
        assigned[profile][1] += memory_share
    # A partial execution inventory cannot account for unobserved resource time.
    for profile in set(cpu_seconds) | set(memory_seconds):
        allocated["unattributed"]["cpu_seconds"] += max(0, cpu_seconds.get(profile, 0) - assigned[profile][0])
        allocated["unattributed"]["gib_seconds"] += max(0, memory_seconds.get(profile, 0) - assigned[profile][1])
    for name in enrolled:
        allocated[name]
    for stats in allocated.values():
        stats["gross_compute_usd"] = round(stats["cpu_seconds"] * CPU_RATE + stats["gib_seconds"] * MEMORY_RATE, 6)
    return dict(sorted(allocated.items(), key=lambda x: x[1]["gross_compute_usd"], reverse=True))


def main():
    global PROJECT, REGION, PROFILES, CPU_RATE, MEMORY_RATE
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project", required=True)
    p.add_argument("--region", default="us-central1")
    p.add_argument("--profiles", nargs="+", default=["taikun-ci-runner", "taikun-ci-runner-pr"])
    p.add_argument("--cpu-rate", type=float, default=CPU_RATE)
    p.add_argument("--memory-rate", type=float, default=MEMORY_RATE)
    p.add_argument("--hours", type=int, default=24)
    p.add_argument("--end", help="Exact UTC end time, defaults to five minutes before now")
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    if not 1 <= args.hours <= 24:
        p.error("Use a window of 1–24 hours")
    PROJECT, REGION, PROFILES = args.project,args.region,args.profiles
    CPU_RATE, MEMORY_RATE = args.cpu_rate,args.memory_rate
    end = utc(args.end) if args.end else datetime.now(timezone.utc) - timedelta(minutes=5)
    if end.tzinfo is None:
        p.error("End time must include a UTC offset")
    end = end.replace(microsecond=0)
    start = end - timedelta(hours=args.hours)
    # The SDK is used only with the invoking reader's already-authorized identity.
    token = gcloud("auth", "print-access-token")
    mapping = exact_mapping(receipts(start - timedelta(hours=2), end))
    enrolled = set(mapping.values())
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = [row for group in pool.map(lambda name: executions(name, start, end, token), PROFILES) for row in group]
    cpu_seconds, memory_seconds = measured("cpu", start, end, token),measured("memory", start, end, token)
    cpu_seconds = {k:v for k,v in cpu_seconds.items() if k in PROFILES}
    memory_seconds = {k:v for k,v in memory_seconds.items() if k in PROFILES}
    total = sum(cpu_seconds.values()) * CPU_RATE + sum(memory_seconds.values()) * MEMORY_RATE
    report = {"window_start": stamp(start), "window_end": stamp(end), "currency": "USD",
              "method": "Cloud Monitoring allocated vCPU/GiB seconds at selected gross list rates. Repository allocations are estimates; unmatched usage stays unattributed. Net invoice and non-runner fees are outside this report.",
              "gross_direct_compute_usd": round(total,6), "invoice_net_usd": None,
              "repositories": allocate(rows,mapping,cpu_seconds,memory_seconds,enrolled)}
    result = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.write_text(result)
    else:
        print(result, end="")


if __name__ == "__main__":
    main()
