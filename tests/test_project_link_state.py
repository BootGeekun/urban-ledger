"""Exercise changes to small, synthetic adopted histories and a disposable private ledger."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import draft_regional_insight as draft
from insights import budget
import project_history_index as indexes
from project_links import __main__ as cli
from project_links import records, state
from project_links.provider import Voter
from project_links.report import build_report


TITLE = "水辺交流施設開発計画"
TOKYO = "tokyo-eia"
MLIT = "mlit-urban-certifications"
PDF = "https://example.invalid/outline.pdf"
DETAIL = "https://example.invalid/assessment"
FIRST = "a" * 40
SECOND = "b" * 40


def observation(**changes):
    return {"id": "1", "title": TITLE, "listed": True, "location": "江東区", **changes}


def locate(source, coverage, row):
    field = "region" if source == MLIT else "location"
    if field not in row:
        return []
    return [{"areaCode": "13108", "relation": "municipality", "field": field, "quote": row[field]}]


def response(payload, key, reference, *, uncertain=False):
    cards = json.loads(payload["input"])
    answer = {"relation": "hold", "basis": "uncertain"} if uncertain else {"relation": "same", "basis": "name_site"}
    for side, card in cards.items():
        answer[side.lower() + "Title"] = card["title"]
        answer[side.lower() + "Place"] = card["places"][0]
    return {
        "model": payload["model"], "status": "completed", "service_tier": "default",
        "usage": {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
        "output": [{"type": "message", "role": "assistant", "content": [
            {"type": "output_text", "text": json.dumps(answer)}
        ]}],
    }


class SyntheticHistory(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory()))
        self.root, self.db_path = base / "ledger", base / "private/drafts.sqlite3"
        self.out = base / "private/current.json"
        # Use the real per-collector index verifier, with only our fixture collectors.
        # Full parser/archive verification and geography have separate test suites.
        self.domains = records.COLLECTOR_DOMAINS
        self.sources = {}
        for module in (records, indexes):
            self.enterContext(patch.object(module, "COLLECTOR_DOMAINS", self.sources))
        self.enterContext(patch.object(records, "verify"))
        geo = SimpleNamespace(areas={"13108": {"geographyType": "special_ward"}}, resolve=locate, version={})
        self.enterContext(patch.object(records, "Geography", return_value=geo))
        self.send = self.enterContext(patch.object(draft, "request_once", side_effect=response))
        self.command = self.enterContext(patch.object(state.subprocess, "check_output", side_effect=AssertionError))
        self.enterContext(patch.object(cli, "ROOT", self.root))
        self.enterContext(patch.object(cli, "state_path", return_value=self.db_path))
        self.tip = self.enterContext(patch.object(cli, "adopted_tip", return_value=FIRST))
        self.host = self.enterContext(patch.object(cli, "os"))
        self.host.environ = {"OPENAI_API_KEY": "mock-only"}

    def append(self, source, *rows, **extra):
        self.sources[source] = self.domains[source]
        index = self.root / indexes.index_path(source)
        previous = index.read_bytes() if index.exists() else None
        count = len(indexes.accepted_observations(source, previous)) if previous else 0
        stamp = f"2026-01-{count + 1:02d}T00:00:00Z"
        doc = {**records.SOURCES[source], "source": source, "observedAt": stamp, "projects": rows, **extra}
        raw = json.dumps(doc, ensure_ascii=False).encode()
        name = stamp.replace(":", "-") + ".json"
        path = self.root / indexes.PUBLISHED / source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        index.parent.mkdir(parents=True, exist_ok=True)
        index.write_bytes(indexes.index_bytes(source, [(name, raw)], previous))
        return stamp

    def pair(self):
        self.append(MLIT, {"id": "11", "title": TITLE, "region": "東京都江東区", "areaCodes": ["13000"],
                           "listed": True, "certifiedOn": "2025-06-20"})
        self.append(TOKYO, observation())

    def current(self):
        return records.inventory(self.root)["records"]

    def report(self):
        return build_report(records.inventory(self.root), Voter(None))


class HistoryTests(SyntheticHistory):
    def test_deltas_ignore_order_status_and_first_pdf_hash_but_detect_replacement_and_return(self):
        first = observation(documents=[{"url": PDF}])
        other = observation(id="2", title="別の地区の計画")
        self.append(TOKYO, first, other)
        initial = self.current()

        def revision(letter, tag):
            return self.append(TOKYO, other, dict(first, status="変更後"),
                               pdfFingerprints={PDF: {"sha256": letter * 64, "etag": tag}})

        revision("a", "first")
        revision("a", "validator-only")
        baseline = self.current()
        for key in initial:
            self.assertEqual(initial[key]["fingerprint"], baseline[key]["fingerprint"])
        self.assertNotEqual(initial["tokyo-eia:1"]["pointer"], baseline["tokyo-eia:1"]["pointer"])
        changed = revision("b", "second")
        middle = self.current()
        restored = revision("a", "first")
        final = self.current()
        self.assertEqual(middle["tokyo-eia:1"]["validSince"], changed)
        self.assertEqual(final["tokyo-eia:1"]["validSince"], restored)
        self.assertEqual(len({r["tokyo-eia:1"]["fingerprint"] for r in (initial, middle, final)}), 3)
        self.assertEqual(initial["tokyo-eia:2"]["fingerprint"], final["tokyo-eia:2"]["fingerprint"])
        self.append(TOKYO, first, other, pdfFingerprints={})
        with self.assertRaises(ValueError):
            self.current()

    def test_single_pdf_link_inside_current_detail_participates_in_identity(self):
        row = observation(trackUrl=DETAIL, detail={"url": DETAIL, "facts": {"documentUrl": PDF}})
        self.append(TOKYO, row, pdfFingerprints={PDF: {"sha256": "a" * 64}})
        first = self.current()["tokyo-eia:1"]
        stamp = self.append(TOKYO, row, pdfFingerprints={PDF: {"sha256": "b" * 64}})
        revised = self.current()["tokyo-eia:1"]
        self.assertEqual(revised["validSince"], stamp)
        self.assertNotEqual(first["fingerprint"], revised["fingerprint"])

    def test_developer_or_proponent_changes_invalidate_the_local_identity_without_copying_the_name(self):
        def detail(**fields):
            return observation(trackUrl=DETAIL, detail={"url": DETAIL, "facts": {"location": "江東区", **fields}})

        versions = []
        for changes in ({}, {"developer": "非送信の事業主"}, {"developer": "非送信の新事業主"},
                        {"proponent": "非送信の届出者"}, {"proponent": "非送信の新届出者"}, {}):
            self.append(TOKYO, detail(**changes))
            row = self.current()["tokyo-eia:1"]
            self.assertNotIn("非送信", json.dumps(row, ensure_ascii=False))
            versions.append(row["fingerprint"])
        self.assertEqual(len(set(versions)), len(versions))

    def test_pending_or_replaced_detail_never_supplies_a_stale_location(self):
        source = "nagoya-eia"
        row = {"id": "x", "listed": True, "title": TITLE, "trackUrl": DETAIL,
               "detail": {"url": DETAIL, "facts": {"location": "名古屋市港区", "officialTitle": TITLE}}}
        self.append(source, row)
        self.assertIn("detail.facts.location", self.current()["nagoya-eia:x"]["fields"])
        for change in ({"trackUrl": DETAIL + "-new"}, {"finalDetailUrl": DETAIL}):
            self.append(source, row | change)
            self.assertEqual(self.current()["nagoya-eia:x"]["fields"], {})

    def test_route_heading_recovery_after_unrecognized_page_never_restores_old_votes(self):
        source, progress = "tokyo-yurakucho", "tokyo-yurakucho-progress"
        proof = next(h for h, (issuer, _) in records.ROUTE_HEADINGS.items() if issuer == source)
        self.append(source, pageSha256=proof)
        self.append(progress, pageSha256="c" * 64)
        first = self.current()
        self.append(progress, pageSha256="d" * 64)
        updated = self.current()
        self.append(source, pageSha256="e" * 64)
        expired = self.current()
        self.append(source, pageSha256=proof)
        restored = self.current()
        for key in first:
            self.assertEqual(first[key]["fingerprint"], updated[key]["fingerprint"])
            self.assertNotIn("routeHeading", expired[key])
            self.assertEqual(restored[key]["routeHeading"]["pageSha256"], proof)
            self.assertNotEqual(first[key]["fingerprint"], restored[key]["fingerprint"])

    def test_continuity_requires_the_entire_recorded_prefix_not_only_its_last_hash(self):
        self.append(TOKYO, observation())
        path = self.root / indexes.index_path(TOKYO)
        old = path.read_bytes()
        self.append(TOKYO, observation())
        previous = self.report()
        self.append(TOKYO, observation())
        state.require_continuity(self.root, previous)
        tampered = json.loads(path.read_bytes())
        tampered["observations"][0]["sha256"] = "f" * 64
        for invalid in (old, json.dumps(tampered).encode()):
            path.write_bytes(invalid)
            with self.assertRaises(ValueError):
                state.require_continuity(self.root, previous)

    def test_withdrawn_subproject_never_resolves_a_competing_broad_title(self):
        self.pair()
        broad = {"id": "11", "title": TITLE, "region": "東京都江東区", "areaCodes": ["13000"],
                 "listed": True, "certifiedOn": "2025-06-20"}
        part = dict(broad, id="12", title=TITLE + "西地区")
        for rows in ([broad, part], [broad, dict(part, listed=False)], [broad]):
            self.append(MLIT, *rows)
            report = self.report()
            pair = next(d for d in report["decisions"] if d["left"].endswith(":11") and d["right"].endswith(":1"))
            self.assertEqual(pair["reason"], "competing_registration")
            self.assertEqual(pair["competingRecords"], [MLIT + ":12"])
            self.assertEqual(report["summary"]["linkedRecordCount"], 0)
        self.assertIn(MLIT + ":12", report["inactiveRegistrations"])
        self.assertNotIn(MLIT + ":12", report["records"])

    def test_bad_quotes_stop_new_sends_but_retain_actual_usage(self):
        self.pair()
        def wrong(*args):
            reply = response(*args)
            reply["output"][0]["content"][0]["text"] = "{}"
            return reply
        self.send.side_effect = wrong
        self.append(MLIT,
                    {"id": "11", "title": TITLE, "region": "東京都江東区", "areaCodes": ["13000"], "listed": True},
                    {"id": "12", "title": "別の水辺交流施設開発計画", "region": "東京都江東区",
                     "areaCodes": ["13000"], "listed": True})
        self.append(TOKYO, observation(), observation(id="2", title="別の水辺交流施設開発計画"))
        summary = self.paid(status=1)
        self.assertEqual(summary["requestsSent"], 1)
        self.assertEqual(summary["failedPairs"], 1)
        self.assertEqual(summary["pendingPairs"], 1)
        with budget.connect(self.db_path) as db:
            self.assertGreater(db.execute("SELECT spent FROM drafts").fetchone()[0], 0)

    def test_journal_is_idempotent_and_rejects_stale_or_incomplete_reports_atomically(self):
        self.pair()
        old = self.report()
        with budget.connect(self.db_path, create=True) as db:
            self.assertIsNone(state.last_entry(db))
            state.journal(db, self.root, old, FIRST)
            state.journal(db, self.root, old, FIRST)
            self.append(TOKYO, observation(listed=False))
            latest = self.report()
            state.journal(db, self.root, latest, SECOND)
            for invalid in (old, dict(latest, sources={MLIT: latest["sources"][MLIT]})):
                with self.assertRaises(ValueError):
                    state.journal(db, self.root, invalid, FIRST)
            self.assertEqual(state.last_entry(db)["sources"], latest["sources"])
            stored = db.execute("SELECT revision, body FROM project_link_runs ORDER BY id").fetchall()
            self.assertEqual([row["revision"] for row in stored], [FIRST, SECOND])
            self.assertEqual([json.loads(row["body"])["decisions"] for row in stored], [old["decisions"], []])
            with db:
                db.execute("UPDATE project_link_runs SET body = '{}' WHERE revision = ?", (SECOND,))
            with self.assertRaises(ValueError):
                state.last_entry(db)

    def invoke(self, *args, status=0):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                code = cli.main(list(map(str, args)))
            except SystemExit as error:
                code = error.code
        self.assertNotIn("mock-only", errors.getvalue() + output.getvalue())
        self.assertEqual(code, status, errors.getvalue())
        return output.getvalue()

    def paid(self, **options):
        return json.loads(self.invoke("--execute", "--out", self.out, **options))

    def test_panel_and_paid_outputs_do_not_collide_even_before_one_charge(self):
        self.pair()
        folder = self.out.parent / "panel"
        self.invoke("--panel", folder, "--out", self.out)
        review = self.out.read_bytes()
        self.invoke("--execute", "--out", self.out, status=2)
        self.send.assert_not_called()
        self.assertEqual(self.out.read_bytes(), review)
        self.out = self.out.with_name("adopted.json")
        self.assertEqual(self.paid()["requestsSent"], 2)
        adopted = self.out.read_bytes()
        self.invoke("--panel", folder, "--out", self.out, status=2)
        self.assertEqual(self.out.read_bytes(), adopted)

    def assert_progress(self, summary, *, pending=0, failed=0, deferred=0):
        self.assertIs(summary["complete"], not (pending or failed))
        self.assertEqual((summary["pendingPairs"], summary["failedPairs"], summary["deferredPairs"]),
                         (pending, failed, deferred))

    def test_cli_reuses_verified_votes_rebinds_observations_and_withdraws_before_relisting(self):
        self.pair()
        self.assertEqual(self.paid()["requestsSent"], 2)
        first = json.loads(self.out.read_bytes())
        self.assertEqual(first["summary"]["linkedRootCount"], 1)
        self.invoke("--verify", self.out)
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o600)
        self.append(TOKYO, observation(status="手続中"))
        self.invoke("--verify", self.out, status=2)
        self.assertEqual(self.paid()["requestsSent"], 0)
        fresh = json.loads(self.out.read_bytes())
        self.assertEqual(first["decisions"], fresh["decisions"])
        self.assertNotEqual(first["evidence"]["tokyo-eia:1"]["sha256"], fresh["evidence"]["tokyo-eia:1"]["sha256"])
        self.append(TOKYO, observation(listed=False))
        self.assertEqual(self.paid()["requestsSent"], 0)
        removed = json.loads(self.out.read_bytes())
        self.assertEqual((removed["linkedRoots"], removed["evidence"]), ([], {}))
        self.append(TOKYO, observation())
        self.assertEqual(self.paid()["requestsSent"], 2)
        restored = json.loads(self.out.read_bytes())
        self.assertNotEqual(first["decisions"][0]["caseId"], restored["decisions"][0]["caseId"])
        self.assertEqual(self.send.call_count, 4)

    def test_offline_changes_can_be_previewed_but_cannot_replace_a_recorded_result(self):
        self.pair()
        self.assertEqual(self.paid()["inputStatus"], "main_recorded")
        recorded = self.out.read_bytes()
        self.append(TOKYO, observation(listed=False))
        self.invoke("--out", self.out, status=2)
        self.assertEqual(self.out.read_bytes(), recorded)
        preview = self.out.with_name("preview.json")
        self.assertEqual(json.loads(self.invoke("--out", preview))["inputStatus"], "working_copy")
        self.invoke("--verify", preview)
        self.invoke("--verify", self.out, status=2)
        self.assertEqual(self.send.call_count, 2)

    def test_actions_summary_never_opens_private_storage_or_reads_credentials(self):
        self.pair()
        with (patch.object(self.host, "environ", None),
              patch.object(cli, "state_path", side_effect=AssertionError),
              patch.object(cli, "build_report", wraps=build_report) as build):
            text = self.invoke("--actions-summary")
        self.assertIsNone(build.call_args.args[1].db)
        self.assertNotIn(TITLE, text)
        self.assertNotIn("江東区", text)
        self.tip.assert_not_called()
        self.send.assert_not_called()

    def test_paid_requires_explicit_output_and_a_private_persistent_execution_environment(self):
        self.pair()
        for invalid in (("--execute",), ("--retry-auth",), ("--execute", "--actions-summary"),
                        ("--execute", "--verify", self.out), ("--execute", "--out", self.out, "--max-requests", 0),
                        ("--execute", "--out", self.root / "public.json")):
            self.invoke(*invalid, status=2)
        self.host.environ["RUNNER_ENVIRONMENT"] = "github-hosted"
        self.invoke("--execute", "--out", self.out, status=2)
        self.host.environ.clear()
        self.invoke("--execute", "--out", self.out, status=2)
        self.assertFalse(self.db_path.exists())
        self.assertFalse(self.out.exists())
        self.send.assert_not_called()

    def test_changed_publisher_or_unrelated_output_cannot_consume_a_reservation(self):
        self.pair()
        self.out.parent.mkdir(mode=0o700)
        self.out.write_text('{"other":true}')
        self.invoke("--execute", "--out", self.out, status=2)
        self.assertEqual(self.out.read_text(), '{"other":true}')
        self.out.unlink()
        self.append(TOKYO, observation(), publisher="別の公表者")
        with self.assertRaises(ValueError):
            self.current()
        self.invoke("--execute", "--out", self.out, status=2)
        self.assertFalse(self.out.exists())
        self.send.assert_not_called()

    def test_coherent_history_rollback_stops_before_request_and_preserves_latest_output(self):
        self.pair()
        index = self.root / indexes.index_path(TOKYO)
        previous = index.read_bytes()
        stamp = self.append(TOKYO, observation(listed=False))
        self.assertEqual(self.paid()["requestsSent"], 0)
        output = self.out.read_bytes()
        (self.root / indexes.PUBLISHED / TOKYO / (stamp.replace(":", "-") + ".json")).unlink()
        index.write_bytes(previous)
        indexes.verify_indexes(self.root)
        self.invoke("--execute", "--out", self.out, status=2)
        self.send.assert_not_called()
        self.assertEqual(output, self.out.read_bytes())
        with budget.connect(self.db_path) as db:
            self.assertEqual(state.last_entry(db)["sources"][TOKYO]["observationCount"], 2)

    def test_another_writer_blocks_requests_then_a_limited_run_resumes_from_one_vote(self):
        self.pair()
        with budget.connect(self.db_path, create=True), state.single_writer(self.db_path):
            self.invoke("--execute", "--out", self.out, status=2)
            self.invoke("--out", self.out, status=2)
        self.send.assert_not_called()
        self.assertFalse(self.out.exists())
        # Different extensions sharing a stem still need independent locks.
        self.out = self.db_path.with_suffix(".json")
        for roots in (0, 1):
            summary = json.loads(self.invoke("--execute", "--max-requests", 1, "--out", self.out))
            self.assert_progress(summary, pending=1 - roots)
            self.assertEqual(summary["requestsSent"], 1)
            self.assertEqual(summary["linkedRootCount"], roots)
            self.invoke("--verify", self.out)
        self.assertEqual(self.send.call_count, 2)

    def test_first_offline_run_protects_its_output_even_before_a_database_exists(self):
        self.pair()
        write = cli.write_private

        def during_write(path, body):
            with patch.object(cli, "write_private", write):
                self.invoke("--out", path, status=2)
            write(path, body)

        with patch.object(cli, "write_private", side_effect=during_write):
            self.invoke("--out", self.out)
        self.assertFalse(self.db_path.exists())
        self.invoke("--verify", self.out)
        self.send.assert_not_called()

    def test_interrupted_output_can_be_rebuilt_without_repeating_requests_or_journal_entry(self):
        self.pair()
        self.invoke("--out", self.out)
        before = self.out.read_bytes()
        with patch.object(cli, "write_private", side_effect=OSError):
            self.invoke("--execute", "--out", self.out, status=2)
        self.assertEqual(self.out.read_bytes(), before)
        self.assertEqual(self.paid()["requestsSent"], 0)
        self.assertEqual(self.send.call_count, 2)
        self.invoke("--verify", self.out)
        with budget.connect(self.db_path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM project_link_runs").fetchone()[0], 1)

    def test_adopted_tip_rejects_wrong_revision_or_uncommitted_input(self):
        head = FIRST.encode()
        for upstream, changes in ((SECOND.encode(), b""), (head, b" M data/input.json"), (head, b"?? scripts/new.py")):
            self.command.side_effect = [head, upstream, changes]
            with self.assertRaises(ValueError):
                state.adopted_tip(self.root)
        self.command.side_effect = [head, head, b""]
        self.assertEqual(state.adopted_tip(self.root), FIRST)

    def test_tip_change_discards_output_and_journal_but_keeps_usage_and_reusable_votes(self):
        self.pair()
        self.tip.side_effect = [FIRST, SECOND]
        self.invoke("--execute", "--out", self.out, status=2)
        self.assertFalse(self.out.exists())
        with budget.connect(self.db_path) as db:
            self.assertIsNone(state.last_entry(db))
            self.assertEqual(db.execute("SELECT count(*) FROM drafts WHERE status='saved'").fetchone()[0], 2)
        self.tip.side_effect = None
        self.tip.return_value = SECOND
        self.assertEqual(self.paid()["requestsSent"], 0)
        self.assertEqual(self.send.call_count, 2)

    def test_verified_uncertainty_counts_as_finished_but_deferred(self):
        self.pair()
        self.send.side_effect = lambda *args: response(*args, uncertain=True)
        summary = self.paid()
        self.assert_progress(summary, deferred=1)
        self.assertEqual(summary["requestsSent"], 2)
        self.assertEqual(summary["linkedRootCount"], 0)
        self.invoke("--verify", self.out)

    def test_failed_vote_is_not_a_pending_request_or_an_evidence_hold(self):
        self.pair()
        self.send.side_effect = TimeoutError
        for sent in (1, 0):
            summary = self.paid(status=1)
            self.assert_progress(summary, failed=1)
            self.assertEqual(summary["requestsSent"], sent)
        self.invoke("--verify", self.out)

    def test_budget_blocked_report_can_be_rebuilt_without_another_request(self):
        self.pair()
        with patch.object(budget, "reserve", side_effect=budget.BudgetError):
            summary = self.paid(status=1)
        self.assert_progress(summary, pending=1)
        self.assertEqual(summary["budgetBlocked"], 1)
        self.assertEqual(summary["requestsSent"], 0)
        self.invoke("--verify", self.out)
        self.send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
