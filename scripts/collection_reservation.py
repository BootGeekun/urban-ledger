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
RUNS = f"actions/workflows/{WORKFLOW}"
TITLE = re.compile(r"Scheduler ([1-9][0-9]*)/(0|[1-9][0-9]*)m")
# Bound the age of a lost runner as well as the wait itself. A delayed stale
# run must revalidate ownership even if the recovery has already completed.
GRACE = timedelta(hours=2)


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
    if minutes not in TIMERS:
        raise ValueError("Unknown timer")
    name = f"scheduler-{minutes // 60}h13m"
    env = api(f"environments/{name}")
    rules = env["protection_rules"]
    if (env["name"] != name or len(rules) != 1 or rules[0]["type"] != "wait_timer"
            or rules[0]["wait_timer"] != minutes):
        raise ValueError(f"Unexpected wait settings for {name}")
    return name


def latest_reservation(page, now):
    """Ignore manual checks. Once superseded, an old timer cannot return to life."""
    rows = page["workflow_runs"]
    if not isinstance(rows, list) or len(rows) != page["total_count"]:
        raise ValueError("Incomplete scheduler history")
    seen = set()
    latest = None
    for row in sorted(rows, key=lambda r: r["run_number"]):
        match = TITLE.fullmatch(row["display_title"])
        if not match or row["actor"]["login"] != "github-actions[bot]":
            continue
        parent, minutes = map(int, match.groups())
        if minutes not in (0, *TIMERS):
            raise ValueError("Unknown timer in history")
        # Only the first child of each issuer can own this reservation.
        if parent in seen:
            continue
        seen.add(parent)
        expires = timestamp(row["created_at"]) + timedelta(minutes=minutes) + GRACE
        if row["status"] == "completed" or row["run_attempt"] != 1 or now >= expires:
            latest = None
        else:
            latest = row
    return latest


def owner():
    now = datetime.now(timezone.utc)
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
    for number in range(2, (total + 99) // 100 + 1):
        more = api(f"{path}&page={number}")
        if more["total_count"] != total:
            raise ValueError("Scheduler history changed during pagination")
        rows.extend(more["workflow_runs"])
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Overlapping scheduler history pages")
    return latest_reservation(page, now)


def dispatch(minutes):
    """Do not resend an ambiguous POST. The next watchdog can reconcile it."""
    key = f"{os.environ['GITHUB_RUN_ID']}/{minutes}m"
    payload = {"ref": os.environ["DEFAULT_BRANCH"],
               "inputs": {"source": "all", "scheduled": True, "reservation": key}}
    result = api(f"{RUNS}/dispatches", payload)
    rid = result["workflow_run_id"]
    note(f"[次回の実行 {rid}]({result['html_url']}) を予約しました。待機 {minutes} 分。")
    for _ in range(10):
        active = owner()
        if active and active["id"] == rid and active["display_title"] == f"Scheduler {key}":
            return
        time.sleep(2)
    raise RuntimeError("Cannot confirm reservation. No immediate resend.")


def main(command):
    env = os.environ
    if (env["GITHUB_REF"] != "refs/heads/" + env["DEFAULT_BRANCH"]
            or env["GITHUB_RUN_ATTEMPT"] != "1" or env["SOURCE"] != "all"):
        raise ValueError("Expected a fresh run on the default branch for all sources")
    key = env["RESERVATION"]
    active = owner()
    if not key:
        if command != "admit" or env["RECOVER"] != "true":
            raise ValueError("Missing scheduler reservation")
        if active:
            note(f"有効な予約または収集があります（実行 {active['id']}）。復旧を省略します。")
            return
        # A missing Environment would be auto-created without a wait rule.
        for minutes in TIMERS:
            environment(minutes)
        note("有効な予約がないため、現在の期限を確認します。")
        dispatch(0)
        return

    if (env["RECOVER"] == "true" or env["SCHEDULED"] != "true"
            or env["GITHUB_ACTOR"] != "github-actions[bot]"):
        raise ValueError("Invalid automatic dispatch")
    if not active or str(active["id"]) != env["GITHUB_RUN_ID"] or active["display_title"] != f"Scheduler {key}":
        note("重複、失効、または後続の予約を確認したため処理を省略します。")
        return
    minutes = int(TITLE.fullmatch(active["display_title"])[2])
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
    else:
        raise ValueError("Unknown operation")


if __name__ == "__main__":
    main(sys.argv[1])
