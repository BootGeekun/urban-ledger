"""Match adopted project records. No external request without --execute."""
import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import sqlite3
import subprocess

from draft_regional_insight import compact, state_path
from insights import budget
from insights.inputs import digest
from insights.projects import ROOT, private_location, write_private
from .provider import Voter
from .panel import Panel
from .records import inventory
from .report import KIND, build_report
from .state import adopted_tip, journal, last_entry, require_continuity, single_writer


def _path(path):
    private_location(path, ROOT)
    if path.is_symlink() or path.suffix != ".json":
        raise ValueError("Use a private JSON output file")
    if path.exists():
        if not path.is_file() or json.loads(path.read_bytes()).get("kind") != KIND:
            raise ValueError("Refusing to replace an unrelated file")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)


def run(args):
    if args.actions_summary:
        return build_report(inventory(ROOT), Voter(None))["summary"], 0
    if args.out:
        _path(args.out)
    if args.verify:
        private_location(args.verify, ROOT)
    db_path = None if args.panel else state_path()
    if db_path:
        private_location(db_path, ROOT)
    paid = args.execute
    key, tip = None, None
    if paid:
        if os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted":
            raise ValueError("A persistent private ledger is required for paid requests")
        tip = adopted_tip(ROOT)
        key = os.environ.get("OPENAI_API_KEY")
        if not key:
            raise ValueError("Set OPENAI_API_KEY in the private execution environment")
    data = inventory(ROOT)
    connection = (budget.connect(db_path, create=paid) if db_path and (paid or db_path.exists()) else nullcontext(None))
    panel = Panel(args.panel, verify=bool(args.verify)) if args.panel else None
    with (connection as db,
          single_writer(args.panel / "round") if panel and not args.verify else nullcontext(),
          single_writer(db_path) if args.out and db is not None else nullcontext(),
          single_writer(args.out) if args.out else nullcontext()):
        if panel:
            if args.out:
                panel.check_output(args.out)
            panel.check_history(ROOT)
        previous = None
        if args.out and args.out.exists():
            _path(args.out)
            saved = json.loads(args.out.read_bytes())
            previous = saved.get("inputStatus")
            if (previous == "local_panel" and (not panel or saved.get("panelId") != panel.round_id)
                    or previous == "main_recorded" and panel):
                raise ValueError("Use a separate output path for a local panel")
        prior = last_entry(db)
        require_continuity(ROOT, prior)
        voter = panel or Voter(db, key=key, limit=args.max_requests if paid else 0, retry_auth=args.retry_auth)
        report = build_report(data, voter)
        if panel:
            report["panelId"] = panel.round_id
        recorded = paid or (prior is not None and prior["reportDigest"] == digest(report))
        origin = "main_recorded" if recorded else "local_panel" if panel else "working_copy"
        if previous == "main_recorded" and origin != previous:
            raise ValueError("Use a separate output path to preserve the last recorded result")
        encoded = compact({**report, "inputStatus": origin}) + "\n"
        if args.verify and args.verify.read_bytes() != encoded.encode():
            raise ValueError("Report differs from current evidence, policy or verified votes")
        if paid:
            if tip != adopted_tip(ROOT):
                raise ValueError("Adopted revision changed during matching")
            journal(db, ROOT, report, tip)
        if panel and not args.verify:
            panel.save(data["sources"])
        if args.out:
            write_private(args.out, encoded)
    summary = {**report["summary"], "inputStatus": origin, "budgetBlocked": voter.blocked}
    if panel:
        summary["openQuestions"] = {role: len(q) for role, q in panel.requests.items()}
    return summary, voter.sent


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--execute", action="store_true", help="Request missing votes on the adopted main checkout")
    mode.add_argument("--verify", type=Path, help="Compare a private report with an offline rebuild")
    mode.add_argument("--actions-summary", action="store_true", help="Print aggregate counts only, offline")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--panel", type=Path, help="Private blind rounds with local reviewers, without API use")
    parser.add_argument("--max-requests", type=int, default=96, help="Bound new requests per invocation, including adjudication")
    parser.add_argument("--retry-auth", action="store_true", help="Retry only recorded, unbilled authentication rejections")
    args = parser.parse_args(argv)
    if (args.execute and not args.out or args.retry_auth and not args.execute or args.max_requests < 1
            or args.out and (args.verify or args.actions_summary) or args.panel and (args.actions_summary or args.execute)):
        parser.error("Use --execute with --out and a positive request limit. Verification and summary are read-only")
    try:
        summary, sent = run(args)
    except (OSError, TypeError, KeyError, ValueError, AttributeError, sqlite3.Error, subprocess.CalledProcessError) as err:
        # Source data, credentials and model replies must never become workflow commands.
        reason = str(err) if isinstance(err, ValueError) and not args.actions_summary else type(err).__name__
        parser.error(reason)
    if args.actions_summary:
        print("### 開発資料の照合候補（外部AIの呼び出しなし）")
        print(f"登録した{summary['sourceCount']}出典・{summary['collectorCount']}収集対象の{summary['recordCount']}行から、"
              f"所在地か端点を確認できたのは{summary['locatedRecords']}行、うち町丁目は{summary['townRecords']}行です。"
              f"候補{summary['candidatePairs']}組のうちAIで比較できるのは{summary['aiPairs']}組です。"
              f"ほかに複数の区域や区間を含む所在地{summary['compoundLocations']}行が照合対象です。"
              "地域の事業数や着工件数を示すものではありません。")
    else:
        print(json.dumps({"requestsSent": sent, **summary}, ensure_ascii=False, indent=2, sort_keys=True))
    if (args.execute or args.panel) and (summary["budgetBlocked"] or summary["failedPairs"] or summary["failedLocations"]):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
