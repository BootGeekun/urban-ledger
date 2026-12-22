"""One chain of Wait timers and fresh default-branch collection runs.

The workflow serializes only admission and handoff. A reservation is named
after its issuer's run ID and carries either a fixed timer or zero (collect).
"""

from datetime import datetime, timedelta, timezone
import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import urlencode

from collection_schedule import TIMERS, next_timer
from project_collection_schedule import timestamp


WORKFLOW = "check-data-updates.yml"
WORKFLOW_NAME = "Check public data sources"
RUNS = f"actions/workflows/{WORKFLOW}"
TITLE = re.compile(r"Scheduler ([1-9][0-9]*)/(0|[1-9][0-9]*)m")
ENVIRONMENTS = {minutes: f"scheduler-{minutes // 60}h13m" for minutes in TIMERS}
LIVE_STATES = {"in_progress", "pending", "queued", "requested", "waiting"}
CLOCK_GRACE = timedelta(hours=2)


def api(path, payload=None):
    args = ["gh", "api", "-H", "X-GitHub-Api-Version: 2026-03-10",
            f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"]
    body = None
    if payload is not None:
        args.extend(["--method", "POST", "--input", "-"])
        body = json.dumps(payload).encode()
    raw = subprocess.check_output(args, input=body, timeout=30)
    return json.loads(raw)


def note(message):
    print(message, flush=True)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as summary:
        print(message, file=summary)


def output(key, value):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as stream:
        print(f"{key}={value}", file=stream)


def environment(minutes):
    if minutes not in ENVIRONMENTS:
        raise ValueError("Unknown timer")
    name = ENVIRONMENTS[minutes]
    env = api(f"environments/{name}")
    rules = env["protection_rules"]
    if (env["name"] != name or len(rules) != 1 or rules[0]["type"] != "wait_timer"
            or rules[0]["wait_timer"] != minutes):
        raise ValueError(f"Unexpected wait settings for {name}")
    return name


def latest_reservation(rows, now, *, completed_clock_id=None):
    """Ignore manual checks. Once superseded, an old timer cannot return to life."""
    seen = set()
    latest = None
    for row in sorted(rows, key=lambda r: r["run_number"]):
        match = TITLE.fullmatch(row["display_title"] or "")
        if not match or row["actor"]["login"] != "github-actions[bot]":
            continue
        parent, delay = map(int, match.groups())
        if delay not in (0, *TIMERS):
            raise ValueError("Unknown timer in history")
        # Only the first child of each issuer can own this reservation.
        if parent in seen:
            continue
        seen.add(parent)
        latest, minutes = row, delay
    if latest is None or latest["status"] == "completed":
        return None
    if latest["status"] not in LIVE_STATES:
        raise ValueError("Unknown scheduler run status")
    attempt = latest["run_attempt"]
    if type(attempt) is not int or attempt < 1:
        raise ValueError("Invalid scheduler run attempt")
    if not minutes:
        # An admitted collector can still be queued or processing source jobs.
        return latest
    if attempt != 1:
        return None
    created = timestamp(latest["created_at"])
    duration = timedelta(minutes=minutes) + CLOCK_GRACE
    # After clock succeeds, pending_deployments no longer contains its start.
    # If recovery won the mutex first, the newer reservation still wins above.
    if latest["id"] == completed_clock_id or now < created + duration:
        return latest
    if latest["status"] != "waiting":
        return None
    deployments = api(f"actions/runs/{latest['id']}/pending_deployments")
    matching = [dep for dep in deployments if dep["environment"]["name"] == ENVIRONMENTS[minutes]]
    if (len(matching) != 1 or matching[0]["wait_timer"] != minutes
            or not matching[0].get("wait_timer_started_at")):
        raise ValueError("Cannot verify the pending scheduler wait timer")
    started = timestamp(matching[0]["wait_timer_started_at"])
    if not created <= started <= now:
        raise ValueError("Invalid scheduler wait timer start")
    return latest if now < started + duration else None


def run_history(now):
    # Use a 48-hour reconciliation window for GitHub-hosted jobs.
    start = (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    query = urlencode(dict(branch=os.environ["DEFAULT_BRANCH"], event="workflow_dispatch",
                           created=f">={start}", per_page=100))
    path = f"{RUNS}/runs?{query}"
    page = api(path)
    # The API caps a filtered search at 1,000 results. Do not infer absence
    # from a truncated page or pages shifted by a concurrent manual dispatch.
    total = page["total_count"]
    if total > 1000:
        raise ValueError("Too many dispatches to verify reservation history")
    rows = page["workflow_runs"]
    if not isinstance(rows, list):
        raise ValueError("Invalid scheduler history")
    for number in range(2, (total + 99) // 100 + 1):
        more = api(f"{path}&page={number}")
        if more["total_count"] != total:
            raise ValueError("Scheduler history changed during pagination")
        rows.extend(more["workflow_runs"])
    if len(rows) != total:
        raise ValueError("Incomplete scheduler history")
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Overlapping scheduler history pages")
    return rows


class PendingTitle(RuntimeError):
    """Only the dispatching parent can use its POST receipt during a queue delay."""

    def __init__(self, rows, pending):
        super().__init__("Scheduler run title is still pending. No immediate resend.")
        self.rows = rows
        self.pending = pending

    def matches_receipt(self, rid, issuer):
        if len(self.pending) != 1:
            return False
        child = self.pending[0]
        if (child["id"] != rid or child["status"] not in ("requested", "pending", "queued")
                or child["run_attempt"] != 1):
            return False
        # No competing successor or earlier dispatch by this very parent.
        return all(row["run_number"] < child["run_number"]
                   and not (row["display_title"] or "").startswith(f"Scheduler {issuer}/")
                   for row in self.rows if row["actor"]["login"] == "github-actions[bot]" and row["id"] != rid)


def owner(expected_id=None, *, completed_clock=False):
    attempts = 10
    for attempt in range(attempts):
        now = datetime.now(timezone.utc)
        rows = run_history(now)
        # GitHub may list a new dispatch under the static workflow name before
        # evaluating run-name. Recovery must not mistake it for an empty queue.
        pending_title = [
            row for row in rows if row["actor"]["login"] == "github-actions[bot]"
            and row["status"] in LIVE_STATES and row["display_title"] in (None, "", WORKFLOW_NAME)
        ]
        if not pending_title and (expected_id is None or any(row["id"] == expected_id for row in rows)):
            return latest_reservation(rows, now, completed_clock_id=expected_id if completed_clock else None)
        if attempt + 1 < attempts:
            time.sleep(2)
    if pending_title:
        raise PendingTitle(rows, pending_title)
    raise RuntimeError(f"Scheduler run {expected_id} is missing from history")


def dispatch(minutes):
    """Do not resend an ambiguous POST. The next watchdog can reconcile it."""
    issuer = os.environ["GITHUB_RUN_ID"]
    key = f"{issuer}/{minutes}m"
    payload = {"ref": os.environ["DEFAULT_BRANCH"],
               "inputs": {"source": "all", "scheduled": True, "reservation": key}}
    result = api(f"{RUNS}/dispatches", payload)
    rid = result["workflow_run_id"]
    if type(rid) is not int or rid < 1:
        raise ValueError("Invalid dispatch receipt. No immediate resend.")
    note(f"[次回の実行 {rid}]({result['html_url']}) の受付を確認しました。待機 {minutes} 分。")
    try:
        active = owner(rid)
    except PendingTitle as exc:
        if not exc.matches_receipt(rid, issuer):
            raise
        note(f"実行 {rid} は受付済みで起動待ちです。予約名は子の開始時に照合します。")
        return
    if not active or active["id"] != rid or active["display_title"] != f"Scheduler {key}":
        raise RuntimeError("Cannot confirm reservation. No immediate resend.")


def main(command):
    if command not in ("admit", "advance", "confirm"):
        raise ValueError("Unknown operation")
    env = os.environ
    if (env["GITHUB_REF"] != "refs/heads/" + env["DEFAULT_BRANCH"]
            or env["GITHUB_RUN_ATTEMPT"] != "1" or env["SOURCE"] != "all"):
        raise ValueError("Expected a fresh run on the default branch for all sources")
    key = env["RESERVATION"]
    if not key:
        if command != "admit" or env["RECOVER"] != "true":
            raise ValueError("Missing scheduler reservation")
        active = owner()
        if active:
            note(f"有効な予約または収集があります（実行 {active['id']}）。復旧を省略します。")
            return
        # A missing Environment would be auto-created without a wait rule.
        for minutes in TIMERS:
            environment(minutes)
        note("有効な予約がないため、現在の期限を確認します。")
        dispatch(0)
        return

    title = f"Scheduler {key}"
    match = TITLE.fullmatch(title)
    if (env["RECOVER"] == "true" or env["SCHEDULED"] != "true"
            or env["GITHUB_ACTOR"] != "github-actions[bot]" or not match):
        raise ValueError("Invalid automatic dispatch")
    minutes = int(match[2])
    if command == "confirm" and minutes:
        raise ValueError("Expected a collection reservation")
    rid = int(env["GITHUB_RUN_ID"])
    active = owner(rid, completed_clock=command == "advance" and minutes > 0)
    if not active or active["id"] != rid or active["display_title"] != title or active["run_attempt"] != 1:
        if command == "confirm":
            raise RuntimeError("This run no longer owns the collection reservation")
        note("重複、失効、または後続の予約を確認したため処理を省略します。")
        return
    if command == "admit":
        if minutes:
            output("timer", environment(minutes))
            output("not_before", int(time.time()) + minutes * 60)
        else:
            output("collect", "true")
    elif command == "advance":
        if minutes:
            if time.time() < int(env["NOT_BEFORE"]):
                raise RuntimeError("Timer ended too early. Refusing to start the collection.")
            # Refresh the workflow and scripts from the current default branch after waiting.
            dispatch(0)
        else:
            delay = next_timer(env["GITHUB_REF"])
            environment(delay)
            dispatch(delay)


if __name__ == "__main__":
    main(sys.argv[1])
