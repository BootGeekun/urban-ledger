"""Report a proven contradiction from an attested data PR, never from CI log text."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from collection_incident_issues import BOT_ID, BOT_LOGIN
import data_admission as admission
from project_history_review import PUBLISHED, SNAPSHOT, accepted_files, append_only_changes
from project_periods import RULE, SOURCE, ReversedPeriod, endpoint, reference_end, reversed_periods
from project_update_policy import DISCOVERY_FIELDS, IDENTITY, snapshot
from source_update_pr import SHA, git, sha


REPO = "BootGeekun/urban-ledger"
MARKER = f"<!-- data-defect:v1:{SOURCE}:{RULE} -->"
TITLE = f"[収集データの障害] {SOURCE} · 縦覧・公表期間の終了日が開始日より前"
BRANCH = admission.SOURCE_BRANCH[SOURCE]


def number(value):
    if not re.fullmatch(r"[1-9][0-9]{0,15}", str(value)) or int(value) > 2**53 - 1:
        raise ValueError("Invalid GitHub identifier")
    return int(value)


def note(message):
    """Only fixed messages and validated identifiers/dates go to the run summary."""
    print(message)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(path).open("a", encoding="utf-8") as stream:
            print(message, file=stream)


def output(key, value):
    if not isinstance(value, str) or not value or value.splitlines() != [value]:
        raise ValueError("Invalid workflow output")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        print(f"{key}={value}", file=stream)


@dataclass(frozen=True)
class Evidence:
    run: int
    pr: int
    head: str
    period: ReversedPeriod
    occurrences: int
    accepted_end: str | None = None

    def encode(self):
        return (f"{self.run}:{self.pr}:{self.head}:{self.period.start}:{self.period.end}:"
                f"{self.occurrences}:{self.accepted_end or '-'}")

    @classmethod
    def decode(cls, text):
        run, pr, head, start, end, count, prior = text.split(":")
        if not SHA.fullmatch(head):
            raise ValueError("Invalid data commit")
        return cls(number(run), number(pr), head, ReversedPeriod(start, end), number(count),
                   endpoint(prior) if prior != "-" else None)

    def body(self):
        return "\n".join((
            MARKER, f"<!-- observation-head:{self.head} -->", "",
            f"データPR #{self.pr} の追加観測に、終了日が開始日より前の期間が {self.occurrences} 箇所あります。",
            f"最初の例は {self.period.start} 開始、{self.period.end} 終了です。重複する記載も含みます。",
            *((f"同じ事業・手続・開始日の直近の採用記録では終了日は {self.accepted_end} です。",)
              if self.accepted_end else ()),
            "原因は未確定です。原資料と抽出処理の両方を確認してください。", "",
            f"[対象の差分](https://github.com/{REPO}/commit/{self.head}) · "
            f"[検証実行](https://github.com/{REPO}/actions/runs/{self.run})", "",
            "元のPRを保留し、修正が必要なら別のPRでレビューしてください。"
            "修正の採用後、公式資料を再取得して期間と資料の対応を確認するまで、このIssueを閉じません。",
        ))


def trusted_run():
    """The owner may inspect a still-open pre-rollout PR by specifying its original run ID."""
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    require = admission.require
    require(os.environ["GITHUB_REPOSITORY"] == event["repository"]["full_name"] == REPO
            and event["repository"]["default_branch"] == "main"
            and os.environ["GITHUB_REF"] == "refs/heads/main" and os.environ["GITHUB_RUN_ATTEMPT"] == "1"
            and sha(git("rev-parse", "HEAD")) == os.environ["GITHUB_SHA"], "Expected trusted main")
    manual = os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch"
    if manual:
        require(os.environ["GITHUB_ACTOR"] == REPO.split("/")[0], "Owner dispatch only")
        run_id = number(event["inputs"]["verify_run_id"])
    else:
        require(os.environ["GITHUB_EVENT_NAME"] == "workflow_run" and event["action"] == "completed",
                "Expected completed workflow")
        trigger = event["workflow_run"]
        run_id = number(trigger["id"])
    run = admission.api(f"actions/runs/{run_id}")
    require(run["id"] == run_id and run["head_branch"] in admission.BRANCHES
            and run["conclusion"] in {"success", "failure"}, "Not a registered data check")
    if not manual:
        require(trigger["head_sha"] == run["head_sha"] and trigger["run_attempt"] == run["run_attempt"]
                and trigger["conclusion"] == run["conclusion"] == "failure", "Stale or unrelated check")
    _, _, candidate = admission.publisher_context(run, REPO)
    return run_id, candidate


def observations(candidate):
    """Check only the appended blobs. The submitted tree is never checked out."""
    admission.fetch_publication(candidate)
    paths = {f"{PUBLISHED}/{SOURCE}": SNAPSHOT}
    additions = append_only_changes(candidate.base, candidate.head, paths, SOURCE)
    accepted = accepted_files(os.environ["GITHUB_SHA"], paths)
    if not accepted or not additions:
        raise ValueError("Expected both accepted and new observations")
    latest = max(accepted)
    prior = snapshot(latest, accepted[latest])
    records = []
    for path, blob in sorted(additions.items()):
        current = snapshot(path, blob)
        if (path <= latest or current.keys() != DISCOVERY_FIELDS or current["source"] != SOURCE
                or type(current["schemaVersion"]) is not int or current["schemaVersion"] != 1
                or any(prior[k] != current[k] for k in IDENTITY - {"observedAt"})):
            raise ValueError("Unexpected project history")
        records.append(current)
    return prior, records


def inspect(run_id, candidate):
    prior, records = observations(candidate)
    defects = [period for record in records for period in reversed_periods(record)]
    if defects:
        # A mixed batch gets one incident and a human review, never a guessed reproducer.
        prior_end = reference_end(prior, records[0]) if len(records) == len(set(defects)) == 1 else None
        return Evidence(run_id, candidate.number, candidate.head, defects[0], len(defects), prior_end)
    return None


def decode(text):
    if text.startswith("collector:"):
        from repair_cases import Case
        return Case.decode(text)
    return Evidence.decode(text)


def live_evidence():
    evidence = decode(os.environ["EVIDENCE"])
    if getattr(evidence, "incident", 0):
        from repair_cases import from_diagnosis
        admission.require(from_diagnosis() == evidence, "収集障害の状態が変わりました")
        return evidence
    run_id, candidate = trusted_run()
    admission.require((run_id, candidate.number, candidate.head) == (evidence.run, evidence.pr, evidence.head),
                      "The verified observation changed")
    if isinstance(evidence, Evidence):
        admission.require(candidate.source == SOURCE, "Unexpected collector")
    else:
        from repair_cases import rebuild
        admission.require(rebuild(run_id, candidate) == evidence, "再生成の失敗を確認できません")
    return evidence


def authored(issue):
    user = issue.get("user") or {}
    return ("pull_request" not in issue and user.get("type") == "Bot"
            and user.get("id") == BOT_ID and user.get("login") == BOT_LOGIN)


def open_issue(issue, evidence):
    if not isinstance(evidence, Evidence):
        return evidence.matches(issue)
    return (authored(issue) and issue["state"] == "open" and issue["locked"] is False
            and issue["title"] == TITLE and issue["body"] == evidence.body())


def prior_issue(evidence):
    marker = getattr(evidence, "marker", MARKER)
    title = getattr(evidence, "title", TITLE)
    # No search-index delay. A closed issue suppresses replays of the very same head.
    for page in range(1, 101):
        batch = admission.api(f"issues?state=all&creator=github-actions%5Bbot%5D&per_page=100&page={page}")
        if type(batch) is not list:
            raise ValueError("Incomplete issue history")
        for issue in batch:
            if not authored(issue):
                continue
            lines = (issue.get("body") or "").splitlines()
            if (marker in lines or issue.get("title") == title) and (
                    issue["state"] == "open" or f"<!-- observation-head:{evidence.head} -->" in lines):
                return number(issue["number"])
        if len(batch) < 100:
            return None
    raise ValueError("Issue history exceeds the scan limit")


def record(evidence):
    if getattr(evidence, "incident", 0):
        output("created", str(evidence.incident))
        note(f"既存の収集障害 #{evidence.incident} を再利用します。")
        return
    previous = prior_issue(evidence)
    if previous:
        note(f"同じ障害は #{previous} に記録済みです。新規の起票・修復はありません。")
        return
    payload = json.dumps({"title": getattr(evidence, "title", TITLE), "body": evidence.body()}).encode()
    # Never retry a POST whose result is ambiguous. Reconcile from GitHub on the next check.
    response = subprocess.run(["gh", "api", f"repos/{REPO}/issues", "--method", "POST", "--input", "-"],
                              input=payload, capture_output=True, check=True, timeout=30)
    issue = json.loads(response.stdout)
    if not open_issue(issue, evidence):
        raise ValueError("Issue creation not confirmed")
    created = number(issue["number"])
    output("created", str(created))
    note(f"障害を #{created} に記録しました。")


def main():
    if sys.argv[1:] == ["inspect"]:
        try:
            if os.environ.get("DIAGNOSIS") == "true":
                from repair_cases import from_diagnosis
                evidence = from_diagnosis()
            else:
                run_id, candidate = trusted_run()
                evidence = inspect(run_id, candidate) if candidate.source == SOURCE else None
                if evidence is None:
                    from repair_cases import rebuild
                    evidence = rebuild(run_id, candidate)
        except admission.Hold as exc:
            note(f"起票対象外 · {exc}")
            return
        if evidence:
            output("collector", getattr(evidence, "source", SOURCE))
            output("evidence", evidence.encode())
            if getattr(evidence, "incident", 0):
                note(f"{evidence.source} の収集障害 #{evidence.incident} を確認しました。")
            else:
                note(evidence.body())
        else:
            note("修復に進める障害はありません。")
    elif sys.argv[1:] == ["record"]:
        if os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch":
            event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
            admission.require(event["inputs"].get("record") == "true", "Read-only dispatch")
        record(live_evidence())
    else:
        raise SystemExit("Expected inspect or record")


if __name__ == "__main__":
    main()
