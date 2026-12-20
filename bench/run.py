"""Exercise duplicate delivery, concurrent edits and an interrupted SLA worker."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import statistics
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--project", default="supportsla")
parser.add_argument("--base-url", default="http://127.0.0.1:18112")
parser.add_argument("--runs", type=int, default=3)
parser.add_argument("--iterations", type=int, default=600)
parser.add_argument("--vus", type=int, default=20)
args = parser.parse_args()
if not 1 <= args.vus <= args.iterations <= 5000 or not 1 <= args.runs <= 10:
    parser.error("Use 1 to 10 runs with 1 to 5,000 iterations and VUs no higher than iterations")

compose = ["docker", "compose", "-p", args.project]


def dc(*command, **options):
    return subprocess.run(compose + list(command), check=True, timeout=120, **options)


def request(path, method="GET", payload=None, key=None):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if key is not None:
        headers["Idempotency-Key"] = str(key)
    try:
        with urlopen(Request(args.base_url + path, data=data, headers=headers, method=method), timeout=8) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        if not error.headers.get("Content-Type", "").startswith("application/json"):
            raise
        return error.code, json.load(error)


def create(key, title, seconds):
    return request("/api/tickets", "POST", {"title": title, "sla_seconds": seconds}, key)


def details(ticket_id):
    code, ticket = request(f"/api/tickets/{ticket_id}")
    assert code == 200
    return ticket


def history(ticket_id):
    code, log = request(f"/api/tickets/{ticket_id}/history")
    assert code == 200
    return log


def load():
    completed = dc("run", "--rm", "--no-deps", "-T",
                   "-e", "RUN_ID=" + uuid4().hex[:8],
                   "-e", f"TEST_VUS={args.vus}", "-e", f"TEST_ITERATIONS={args.iterations}",
                   "k6", "run", "--no-color", "--quiet", "/bench/load.js",
                   capture_output=True, text=True, encoding="utf8")
    run = json.loads(next(line for line in completed.stdout.splitlines() if line.startswith("{")))
    assert run["iterations"] == args.iterations and run["requests"] == args.iterations * 3, run
    assert run["error_rate"] == 0, run
    return run


assert request("/api/health")[0] == 200
key = uuid4()
with ThreadPoolExecutor(max_workers=20) as pool:
    duplicates = list(pool.map(lambda _: create(key, "Duplicate delivery fixture", 3600), range(100)))
assert [code for code, _ in duplicates].count(201) == 1, duplicates
assert [code for code, _ in duplicates].count(200) == 99, duplicates
assert len({row["id"] for _, row in duplicates}) == 1
ticket = duplicates[0][1]
ticket_id = ticket["id"]
assert len(history(ticket_id)) == 1
assert create(key, "Different payload", 3600)[0] == 409

with ThreadPoolExecutor(max_workers=16) as pool:
    edits = list(pool.map(
        lambda index: request(f"/api/tickets/{ticket_id}", "PATCH",
                              {"version": ticket["version"], "status": "in_progress", "assignee": f"operator-{index}"}),
        range(16),
    ))
assert sorted(code for code, _ in edits) == [200] + [409] * 15
winner = next(row for code, row in edits if code == 200)
assert winner == details(ticket_id)
assert all(row["current"] == winner for code, row in edits if code == 409)
assert [entry["version"] for entry in history(ticket_id)] == [2, 1]

# Restart only the SLA worker; MySQL, the API and the proxy stay available.
worker_id = dc("ps", "-q", "worker", capture_output=True, text=True).stdout.strip()
assert worker_id
dc("kill", "worker", stdout=subprocess.DEVNULL)
try:
    with ThreadPoolExecutor(max_workers=12) as pool:
        pending = list(pool.map(lambda i: create(uuid4(), f"Recovery fixture {i}", 2), range(50)))
    assert all(code == 201 for code, _ in pending)
    last_due = max(datetime.fromisoformat(row["due_at"]) for _, row in pending)
    time.sleep(max(0, (last_due - datetime.now(timezone.utc)).total_seconds()) + 0.2)
    assert all(details(row["id"])["breached_at"] is None for _, row in pending)
finally:
    started = time.monotonic()
    subprocess.run(["docker", "start", worker_id], check=True, timeout=20, stdout=subprocess.DEVNULL)

ids = [row["id"] for _, row in pending]
with ThreadPoolExecutor(max_workers=12) as pool:
    while time.monotonic() - started < 25:
        if all(row["breached_at"] is not None for row in list(pool.map(details, ids))):
            break
        time.sleep(0.1)
    else:
        raise RuntimeError("SLA worker did not catch up")
    recovery = round(time.monotonic() - started, 3)
    logs = list(pool.map(history, ids))
assert all([e["kind"] for e in log] == ["sla_breached", "created"] for log in logs)
assert details(ticket_id) == winner

runs = [load() for _ in range(args.runs)]
print(json.dumps({
    "identical_http_creates": 100, "tickets_created": 1, "conflicting_create_rejected": True,
    "concurrent_edits": 16, "committed_edits": 1, "stale_edits_rejected": 15,
    "sla_jobs_recovered": len(ids), "sla_events_per_recovered_ticket": 1, "recovery_seconds": recovery,
    "runs": runs,
    "median_p95_ms": {key: round(statistics.median(row["p95_ms"][key] for row in runs), 3)
                      for key in runs[0]["p95_ms"]},
}, indent=2))