"""Commit one source's timing decision under its existing Actions lock."""

import json
import os
from pathlib import Path
import sys
from time import time
from zoneinfo import ZoneInfo

from collection_retry import HOLD, Retry, SECONDS, failure, is_retry_status


def fetch_failure(hint_path, exit_code):
    """Read only local, sanitized signals from a failed source command."""
    if hint_path.is_file():
        hint = json.loads(hint_path.read_bytes())
        status, after = hint["http_status"], hint["not_before"]
        if (not is_retry_status(status)
                or type(after) is not int or not 0 <= after < 10**10
                or hint["kind"] != ("denied" if status == 403 else "transient")):
            raise ValueError("Invalid collection retry hint")
        return status, after
    # Older adapters also indicate a temporarily unavailable edition via exit 75.
    return {"75": (0, 0), "77": (403, 0), "124": (0, 0)}.get(exit_code)


def write_output(name, value):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"{name}={value}", file=output)


def summarize(state):
    if state.early:
        decision = "待機中の確認のため失敗回数には加算しません。"
    elif state.reportable:
        decision = "障害の報告対象です。"
    else:
        decision = "Issueの起票は保留します。"
    deadline = ("次回確認可能時刻は " + state.deadline.astimezone(ZoneInfo("Asia/Tokyo")).strftime("%Y-%m-%d %H:%M:%S JST")
                if state.deadline != HOLD else "アクセス条件の確認と手動での復旧確認が必要です。")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        count = f"{state.failures}回" + ("以上" if state.reportable else "")
        print(f"連続失敗 {count}。{decision} {deadline}", file=summary)


def main(stage):
    if stage not in ("check", "prepare", "review", "collect"):
        raise ValueError("Unknown collection stage")
    folder = Path(os.environ["RUNNER_TEMP"])
    target = folder / ("project-collection-check" if stage == "collect" else "source-check-time")
    raw = target.read_text(encoding="ascii").strip() if target.exists() else os.getenv("PREVIOUS", "")
    now = int(time())
    previous = Retry.decode(raw, now, source=os.environ["SOURCE"])
    success = int(raw) if SECONDS.fullmatch(raw) and int(raw) <= now else 0
    fetched = os.getenv("COLLECTION_FETCH_SUCCEEDED") == "true"
    remaining = previous.without(stage) if previous else None
    if (stage == "check" and os.getenv("FORWARD_STATE") == "true") or (stage == "prepare" and fetched):
        # Hand the next runner the state *after* this stage. Explicitly signal
        # an empty preparation state so review cannot revive a resolved hold.
        carry = remaining if fetched else previous
        last = previous.last_success if previous else success
        write_output("previous", carry.encode() if carry else last or ("retry" if stage == "prepare" else ""))
        if carry and carry.deadline == HOLD:
            write_output("held_stage", next(item.stage for item in carry.stages() if not item.due))
    exit_code = os.getenv("COLLECTION_EXIT_CODE")
    problem = fetch_failure(folder / "collection-retry.json", exit_code) if exit_code else None
    if problem:
        status, after = problem
        retry = failure(stage, status, now, previous=previous, last_success=success, not_before=after,
                        started_at=int(os.environ.get("COLLECTION_STARTED_AT", now)))
        # A second, bounded record survives cache eviction for the incident audit.
        # Report even a probe suppressed by a different held stage.
        print(f"Collection retry state: {retry.encode()}")
        if retry.stage != stage:
            # Leave the held stage's marker intact after another stage's failed probe.
            return
        summarize(retry)
        state = retry.encode()
    elif previous and previous.deadline == HOLD and (
            exit_code or (stage != "collect" and not fetched) or (remaining and remaining.deadline == HOLD)):
        # A format error, skipped download or another stage's success cannot
        # release a refusal. Do not mislabel a new permanent error as a 403.
        if stage in ("collect", "review"):
            write_output("preserve", "true")
        return
    elif stage == "check":
        if os.getenv("COMPLETE") == "true":
            state = os.environ["CHECKED_AT"]
        elif not exit_code and previous and (remaining == previous or not fetched):
            # Leave the latest cache intact until the affected stage actually
            # runs. A cancelled handoff must retain its deadline and count.
            return
        elif remaining:
            state = remaining.encode()
        else:
            state = "retry"
        if not (state == "retry" or SECONDS.fullmatch(state) or Retry.decode(state, now)):
            raise ValueError("Invalid source check timestamp")
    elif stage == "collect":
        state = str(now)
    elif previous and (exit_code or fetched) and remaining != previous:
        state = remaining.encode() if remaining else "retry"
    else:
        return
    target.write_text(state + "\n", encoding="ascii")
    if stage == "collect":
        pending = os.getenv("PENDING_PUBLICATION") == "true"
        write_output("suffix", "-" + state if problem else "-reset" if exit_code or pending else "")
    else:
        write_output("state", state)


if __name__ == "__main__":
    main(sys.argv[1])
