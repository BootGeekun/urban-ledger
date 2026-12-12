"""Bounded Wait timer experiment. The only dispatch target is the clock probe."""
from datetime import datetime, timedelta, timezone
import json
import os
import re
import subprocess
import sys
import time

REPO = "BootGeekun/urban-ledger"
TIMER = "probe-wait-202612.yml"
CONTROL = "probe-wait-watch-202612.yml"
# Ten 5m, six 30m, six 60m, four 180m. The first handoff is intentionally lost.
PLAN = (5,) * 10 + (30, 60, 180) * 4 + (30, 60) * 2
END = datetime(2026, 12, 15, 0, tzinfo=timezone.utc)
JST = timezone(timedelta(hours=9))
TITLE = re.compile(r"Wait probe ([1-9][0-9]?)")


def api(path, method="GET", payload=None):
    args = ["gh", "api", "-H", "X-GitHub-Api-Version: 2026-03-10",
            "--method", method, f"repos/{REPO}/{path}"]
    if payload is not None:
        args += ["--input", "-"]
    # Never retry an ambiguous dispatch. A subsequent check reads the run list.
    data = subprocess.check_output(args, input=json.dumps(payload).encode(), timeout=30)
    return json.loads(data) if data.strip() else {}


def note(line):
    print(line, flush=True)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as stream:
        print(line, file=stream)


def output(key, value):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as stream:
        print(f"{key}={value}", file=stream)


def stamp(t):
    return datetime.fromtimestamp(t, JST).strftime("%m/%d %H:%M:%S")


def verify(minutes):
    name = f"test-wait-{minutes}m"
    env = api(f"environments/{name}")
    rules = env["protection_rules"]
    if (env["name"] != name or len(rules) != 1 or rules[0]["type"] != "wait_timer"
            or rules[0]["wait_timer"] != minutes):
        raise ValueError(f"Incorrect environment rules for {name}. Stopping.")


def history():
    result = api(f"actions/workflows/{TIMER}/runs?branch=main&event=workflow_dispatch&per_page=100")
    rows = result["workflow_runs"]
    if len(rows) != result["total_count"] or len(rows) >= 100:
        raise ValueError("Incomplete history")
    for r in rows:
        match = TITLE.fullmatch(r["display_title"])
        if not match or int(match[1]) > len(PLAN) or r["run_attempt"] != 1:
            raise ValueError("Unexpected slot or rerun. Inspect the experiment.")
        r["slot"] = int(match[1])
    return sorted(rows, key=lambda r: r["run_number"])


def next_slot(rows, current=None):
    """Only the current successful clock may advance while still in progress."""
    if not rows:
        return 1
    last = rows[-1]
    if current is not None:
        if last["id"] != current:
            return None
        return last["slot"] + 1
    if any(r["status"] != "completed" for r in rows):
        return None
    if last["conclusion"] == "success":
        return last["slot"] + 1
    # A single retry for an interrupted sample. A bad configuration cannot loop.
    if (last["conclusion"] in ("failure", "cancelled", "timed_out")
            and sum(r["slot"] == last["slot"] for r in rows) == 1):
        return last["slot"]
    return None


def guard(rows, slot, run):
    own = next(r for r in rows if r["id"] == run)
    if own["slot"] != slot or not 1 <= slot <= len(PLAN):
        raise ValueError("Invalid sample")
    # If two reservations were created, only the first may open an environment.
    prior = [r for r in rows if r["run_number"] < own["run_number"]]
    if prior and prior[-1]["slot"] == slot:
        if next_slot(prior) != slot:
            raise ValueError("Duplicate sample")
    elif slot != (prior[-1]["slot"] + 1 if prior else 1):
        raise ValueError("Out-of-order sample")
    minutes = PLAN[slot - 1]
    verify(minutes)
    output("minutes", minutes)
    note(f"第{slot}回 / {minutes}分。Environmentの設定を確認。")


def observe(slot, run):
    minutes = PLAN[slot - 1]
    for _ in range(20):
        deps = api(f"actions/runs/{run}/pending_deployments")
        for dep in deps:
            if dep["environment"]["name"] != f"test-wait-{minutes}m":
                continue
            if dep["wait_timer"] != minutes:
                raise ValueError("Unexpected wait timer")
            start = dep.get("wait_timer_started_at")
            if start:
                since = int(datetime.fromisoformat(start).timestamp())
                output("since", since)
                note(f"待機開始 {stamp(since)} → 予定 {stamp(since + minutes * 60)}（日本時間）")
                return
        time.sleep(3)
    raise RuntimeError("No wait_timer_started_at. Do not estimate it from run creation.")


def reserve(slot):
    if slot is None or slot > len(PLAN) or datetime.now(timezone.utc) >= END:
        raise ValueError("Reservation outside the experiment")
    verify(PLAN[slot - 1])
    new = api(f"actions/workflows/{TIMER}/dispatches", "POST",
              {"ref": "main", "inputs": {"slot": str(slot)}})
    rid = new["workflow_run_id"]
    note(f"第{slot}回を[新規予約]({new['html_url']})。実行ID {rid}。")
    for _ in range(10):
        if any(r["id"] == rid and r["slot"] == slot for r in history()):
            return
        time.sleep(2)
    raise RuntimeError("Reservation not yet visible. No immediate resend.")


def report(rows):
    note("### Wait timer の実測（日本時間）")
    note("差はタイマー終了予定からランナーの最初の時刻記録まで。ランナーの割り当て時間を含みます。\n")
    note("|回|分|待機開始|終了予定|時刻記録|差（秒）|結果|")
    note("|---:|---:|---|---|---|---:|---|")
    measured = {}
    for row in rows:
        slot, rid = row["slot"], row["id"]
        minutes = PLAN[slot - 1]
        result = row["conclusion"] or row["status"]
        data = "—|—|—|—"
        if result == "success":
            jobs = api(f"actions/runs/{rid}/jobs")["jobs"]
            name = next((j["name"] for j in jobs if j["name"].startswith("Sample ")), "")
            match = re.fullmatch(r"Sample (\d+) (\d+)", name)
            if match:
                since, at = map(int, match.groups())
                due = since + minutes * 60
                data = f"{stamp(since)}|{stamp(due)}|{stamp(at)}|{at - due:+}"
                if slot in measured or at < due:
                    raise ValueError("Duplicate or early sample")
                measured[slot] = at - due
        note(f"|[{slot}]({row['html_url']})|{minutes}|{data}|{result}|")
    note(f"\n確認済み {len(measured)} / {len(PLAN)} 件。")
    if measured:
        note(f"最大の遅れ {max(measured.values())} 秒。")
    return len(measured) == len(PLAN)


def supervise(rows, mode):
    if mode == "report":
        report(rows)
        return
    if mode not in ("start", "recover"):
        raise ValueError("Unknown controller mode")
    if not rows and mode != "start":
        note("開始指示がないので復旧しません。")
        return
    if rows and mode == "start":
        note(f"実験は開始済みです。起動を重複させません。実行ID {rows[-1]['id']}。")
        return
    slot = next_slot(rows)
    if slot is None:
        last = rows[-1]
        note(f"予約は追加しません。直近の[第{last['slot']}回]({last['html_url']}) {last['status']}。")
        if all(r["status"] == "completed" for r in rows):
            raise RuntimeError("Retry limit or unexpected terminal state")
        return
    if slot > len(PLAN):
        if not report(rows):
            raise RuntimeError("Incomplete measurements")
        note("全測定終了。新規予約を停止します。")
        return
    if mode == "start":
        for minutes in sorted(set(PLAN)):
            verify(minutes)
    else:
        note(f"後続の予約がないため、第{slot}回から自動復旧します。")
    reserve(slot)


def main(command):
    if (os.environ["GITHUB_REPOSITORY"] != REPO or os.environ["GITHUB_REF"] != "refs/heads/main"
            or os.environ["GITHUB_RUN_ATTEMPT"] != "1"):
        raise ValueError("Only first attempts on the original main branch are allowed")
    run = int(os.environ["GITHUB_RUN_ID"])
    if command == "observe":
        return observe(int(os.environ["SLOT"]), run)
    if command == "supervise":
        mode = os.environ["MODE"]
        if datetime.now(timezone.utc) >= END and mode != "report":
            note("実験の予約期限を過ぎました。")
            if os.environ["GITHUB_EVENT_NAME"] == "schedule":
                api(f"actions/workflows/{CONTROL}/disable", "PUT")
            return
        return supervise(history(), mode)
    slot = int(os.environ["SLOT"])
    if datetime.now(timezone.utc) >= END:
        raise ValueError("Experiment expired")
    rows = history()
    if command == "guard":
        return guard(rows, slot, run)
    if command != "advance":
        raise ValueError("Unknown operation")
    since, at = int(os.environ["SINCE"]), int(os.environ["ACTUAL"])
    minutes = PLAN[slot - 1]
    due = since + 60 * minutes
    note(f"第{slot}回（{minutes}分）開始 {stamp(since)} / 予定 {stamp(due)} / 記録 {stamp(at)} JST / 差 {at-due:+} 秒。")
    if at < due:
        raise RuntimeError("Fired before the expected time")
    if slot == 1:
        note("復旧試験のため初回の引き継ぎを省略。監視処理が第2回を予約します。")
    elif slot < len(PLAN):
        target = next_slot(rows, current=run)
        if target == slot + 1:
            reserve(target)
        else:
            note("別の予約があるため追加しません。")
    else:
        note("最終回。監視処理で集計します。")


if __name__ == "__main__":
    main(sys.argv[1])
