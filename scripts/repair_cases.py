"""Bind generic repairs to a first, verified failure. Never parse instructions from a comment."""

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re

import data_admission as admission
from collection_failure_signals import COLLECTOR_STEPS
from collection_incident_issues import _bot_authored, _has_marker
from issue_analysis_admission import ANALYSIS, MARKER, TITLE
from issue_analysis_evidence import evidence as verify_incident
from project_sources import COLLECTOR_DOMAINS
from report_collection_incidents import GitHub
from report_data_defect import REPO, authored, number
from source_registry import SOURCES
from source_update_pr import SHA, git


REGISTERED = frozenset(SOURCES) | frozenset(COLLECTOR_DOMAINS)
REBUILD = "Rebuild and verify retained public data"


@dataclass(frozen=True)
class Case:
    source: str
    stage: str
    run: int
    pr: int
    head: str
    incident: int = 0
    binding: str = "-"

    @property
    def marker(self):
        return f"<!-- data-defect:v2:{self.source}:rebuild -->"

    @property
    def title(self):
        return f"[収集データの障害] {self.source} · 公開データ再生成の検証失敗"

    def body(self):
        return (f"{self.marker}\n<!-- observation-head:{self.head} -->\n\n"
                f"データPR #{self.pr} で再生成・照合の工程が失敗しました。原因は未確定です。"
                "検証基準は維持します。収集処理で再現しない場合は原資料・採用版・検証環境を確認してください。\n\n"
                f"[検証実行](https://github.com/{REPO}/actions/runs/{self.run})")

    def encode(self):
        return f"collector:{self.source}:{self.stage}:{self.run}:{self.pr}:{self.head}:{self.incident}:{self.binding}"

    @classmethod
    def decode(cls, raw):
        tag, source, stage, run, pr, head, incident, digest = raw.split(":")
        if tag != "collector" or source not in REGISTERED or not SHA.fullmatch(head):
            raise ValueError("Unknown collector")
        if stage == "rebuild" and incident == "0" and digest == "-":
            return cls(source, stage, number(run), number(pr), head)
        if (pr != "0" or not re.fullmatch("[0-9a-f]{64}", digest)
                or stage not in ({"collect"} if source in COLLECTOR_DOMAINS else {"check", "prepare", "review"})):
            raise ValueError("Unexpected failure stage")
        return cls(source, stage, number(run), 0, head, number(incident), digest)

    def matches(self, row):
        if not authored(row) or row["state"] != "open" or row["locked"] is not False:
            return False
        if self.incident:
            return (row["number"] == self.incident and
                    sha256(row["body"].encode()).hexdigest() == self.binding)
        return row["title"] == self.title and row["body"] == self.body()

    def context(self):
        return f"データPR #{self.pr}" if self.pr else f"収集障害 #{self.incident}"


def rebuild(run_id, candidate):
    # No PR files or logs are loaded. Dependency installation, tests and holds are not data failures.
    jobs = admission.api(f"actions/runs/{run_id}/attempts/1/jobs?per_page=2")
    if jobs["total_count"] != 1 or len(jobs["jobs"]) != 1:
        return None
    job = jobs["jobs"][0]
    if (job["run_id"] != run_id or job["run_attempt"] != 1 or job["name"] != admission.VERIFY
            or job["conclusion"] != "failure" or job["head_sha"] != candidate.head
            or not any(s["name"] == REBUILD and s["conclusion"] == "failure" for s in job["steps"])):
        return None
    return Case(candidate.source, "rebuild", run_id, candidate.number, candidate.head)


def from_diagnosis():
    """Use the existing automated diagnosis as a one-issue dispatch, never its AI verdict."""
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    trigger = event["workflow_run"]
    run_id = number(trigger["id"])
    run = admission.api(f"actions/runs/{run_id}")
    match = TITLE.fullmatch(run["display_title"])
    base = os.environ["GITHUB_SHA"]
    admission.require(
        os.environ["GITHUB_EVENT_NAME"] == "workflow_run" and os.environ["GITHUB_RUN_ATTEMPT"] == "1"
        and os.environ["GITHUB_REF"] == "refs/heads/main" and event["action"] == "completed"
        and os.environ["GITHUB_REPOSITORY"] == event["repository"]["full_name"] == REPO
        and event["repository"]["default_branch"] == "main" and git("rev-parse", "HEAD").decode().strip() == base
        and run["id"] == run_id and run["path"] == ANALYSIS
        and run["workflow_id"] == admission.api("actions/workflows/analyze-issues.yml")["id"]
        and run["head_repository"]["full_name"] == REPO and run["head_branch"] == "main"
        and run["event"] == "workflow_dispatch" and run["status"] == "completed"
        and run["head_sha"] == trigger["head_sha"] == base and run["run_attempt"] == trigger["run_attempt"] == 1
        and run["conclusion"] == trigger["conclusion"] == "success"
        and all(_bot_authored({"user": run[k]}) for k in ("actor", "triggering_actor"))
        and match and match[1] == "incident", "自動一次診断の初回実行を確認できません")
    issue = number(match[2])
    comments = admission.api(f"issues/{issue}/comments?per_page=2")
    admission.require(len(comments) == 1 and _bot_authored(comments[0]) and _has_marker(comments[0], MARKER)
                      and run["created_at"] <= comments[0]["created_at"] <= run["updated_at"],
                      "この診断による初回投稿を確認できません")
    incident = verify_incident(GitHub(os.environ["GH_TOKEN"], REPO), REPO, issue)
    facts = incident.facts
    if (facts["source"] not in REGISTERED or facts["step"] not in COLLECTOR_STEPS
            or facts["conclusion"] != "failure" or facts["cause"].startswith("http-")
            or facts["observations"].get("exit_code") in (75, 77) or "http_status" in facts["observations"]):
        return None
    row = admission.api(f"issues/{issue}")
    if ("<!-- collection-retryable:" in row["body"] or row["labels"] or row["assignees"]
            or row["comments"] != 1 or row["locked"] or row["state"] != "open"):
        return None
    case = Case(facts["source"], facts["stage"], run_id, 0, base, issue, incident.body_sha256)
    return Case.decode(case.encode()) if case.matches(row) else None
