"""Cheaper failure paths must preserve the same retry and access rules as a healthy scheduler."""

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collection_checkpoint as clocks
import collection_schedule as scheduler
import project_collection_schedule as projects
import record_collection_retry as record
import statistics_schedule as stats
from collection_failure_signals import COMPARE
from collection_retry import failure, HOLD, Retry
from test_collection_checkpoint import archive, REF, marker
from test_report_collection_incidents import FakeGitHub, job, report


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
NOW = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)


def release(ident, rows):
    raw, digest = archive(rows)
    run = {"id": ident, "head_sha": "a" * 40, "head_branch": "main", "head_repository_id": 11}
    artifact = {"id": ident, "name": clocks.NAME, "workflow_run": run, "expired": False,
                "created_at": NOW.isoformat(), "digest": digest, "size_in_bytes": len(raw)}
    details = {**run, "path": ".github/workflows/check-data-updates.yml", "event": "workflow_dispatch",
               "actor": {"login": "github-actions[bot]"}, "display_title": "Scheduler 99/0m", "run_attempt": 1}
    return artifact, json.dumps(details), raw


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(redirect_stderr(StringIO()))
        clocks.previous.cache_clear()
        self.addCleanup(clocks.previous.cache_clear)
        self.enterContext(patch.dict(os.environ, COLLECTION_CLOCKS="v1", GITHUB_REF=REF, BASE_BRANCH="main",
                                     GITHUB_REPOSITORY_ID="11", GITHUB_REPOSITORY="example/ledger"))
        self.enterContext(patch.object(clocks, "datetime")).now.return_value = NOW
        self.enterContext(patch.object(scheduler, "datetime")).now.return_value = NOW
        self.enterContext(patch.object(scheduler, "access_holds", return_value=set()))
        self.remote = self.enterContext(patch.object(clocks, "api"))
        self.caches = self.enterContext(patch.object(subprocess, "check_output"))

    def serve(self, *editions):
        entries = [artifact for artifact, _, _ in editions]
        calls = {f"artifacts?name={clocks.NAME}&per_page=20":
                 json.dumps({"artifacts": entries, "total_count": len(entries)})}
        for artifact, run, raw in editions:
            calls[f"runs/{artifact['id']}"] = run
            calls[f"artifacts/{artifact['id']}/zip"] = raw
        self.remote.side_effect = lambda endpoint: calls[endpoint]

    def test_artifact_outage_keeps_known_clocks_and_defers_unknown_ones(self):
        self.remote.side_effect = subprocess.TimeoutExpired("artifact", 5)
        fresh = marker(NOW)
        due = {**fresh, "key": "source-check-v1-retail-rent-1-1-initial-retry", "id": 2}
        project = {**fresh, "key": "project-collection-retry-v1-aichi-eia-7-1-reset", "id": 3}

        def read(args, **kwargs):
            rows = [fresh, due] if "key=source-check-v1-" in args else [project]
            return json.dumps({"total_count": len(rows), "actions_caches": rows}).encode()

        self.caches.side_effect = read
        now, stats_due, notices, _ = scheduler.read_deadlines(REF)
        self.assertEqual(scheduler.batch(now, stats_due, notices)[:2], (["retail-rent"], ["aichi-eia"]))
        self.assertEqual(stats_due["land-prices"], NOW + timedelta(days=30))
        self.assertEqual(scheduler.next_timer(REF), 73)
        self.assertEqual(self.remote.call_count, 1)
        with TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            args = ["projects", "--mode", "force", "--family", "all", "--source", "tokyo-eia",
                    "--state-file", str(state)]
            with patch.object(sys, "argv", args), redirect_stderr(StringIO()) as log, self.assertRaises(SystemExit):
                projects.main()
            self.assertIn("checkpoint", log.getvalue())
            with self.assertRaisesRegex(ValueError, "checkpoint"):
                clocks.restore("housing-starts", REF, state)
            self.assertFalse(state.exists())
            clocks.save()

    def test_invalid_latest_archive_recovers_an_earlier_verified_retry_and_is_replaced(self):
        retry = failure("check", 429, int(NOW.timestamp()), not_before=int(NOW.timestamp()) + 9 * 86400)
        row = marker(NOW, retry.encode())
        good = release(20, [row])
        newest, run, raw = release(21, [marker(NOW)])
        self.serve((newest, run, raw + b"!"), good)
        self.caches.return_value = b'{"total_count":0,"actions_caches":[]}'
        with TemporaryDirectory() as tmp, patch.dict(os.environ, RUNNER_TEMP=tmp, GITHUB_OUTPUT=tmp + "/out"):
            state = Path(tmp) / "state"
            clocks.restore("land-prices", REF, state)
            self.assertEqual(state.read_text().strip(), retry.encode())
            self.assertFalse(stats.locked_due("land-prices", state, NOW + timedelta(days=8)))
            clocks.save()
            replacement = json.loads((Path(tmp) / clocks.FILE).read_text())
            self.assertEqual(replacement["clocks"], [row])
        self.assertEqual(self.remote.call_count, 5)

    def test_bound_total_probes_and_never_overwrite_missing_retry_state(self):
        unavailable = []
        for ident in range(1, 13):
            item, details, raw = release(ident, [marker(NOW)])
            unavailable.append((item, details, raw + b"!"))
        self.serve(*unavailable)
        with TemporaryDirectory() as tmp, patch.dict(os.environ, RUNNER_TEMP=tmp, GITHUB_OUTPUT=tmp + "/out"):
            clocks.save()
            self.assertFalse((Path(tmp) / clocks.FILE).exists())
        self.assertEqual(self.remote.call_count, 7)
        self.assertIsNone(clocks.previous(REF)[0])

    def test_a_temporary_error_cannot_republish_an_older_success_over_retry_after(self):
        old = release(39, [marker(NOW - timedelta(days=31))])
        failed = NOW - timedelta(days=8)
        current = failure("check", 429, int(failed.timestamp()), not_before=int(NOW.timestamp()) + 30 * 86400)
        newest = release(40, [marker(failed, current.encode())])
        self.caches.return_value = b'{"total_count":0,"actions_caches":[]}'
        for unavailable in ("runs/40", "artifacts/40/zip"):
            with self.subTest(unavailable=unavailable), TemporaryDirectory() as tmp, \
                    patch.dict(os.environ, RUNNER_TEMP=tmp, GITHUB_OUTPUT=tmp + "/out"):
                clocks.previous.cache_clear()
                self.serve(newest, old)
                fetch = self.remote.side_effect

                def outage(endpoint):
                    if endpoint == unavailable:
                        raise subprocess.TimeoutExpired("gh", 6)
                    return fetch(endpoint)

                self.remote.side_effect = outage
                clocks.save()
                self.assertFalse((Path(tmp) / clocks.FILE).exists())
                self.assertNotIn("land-prices", scheduler.read_deadlines(REF)[1])
                self.assertIsNone(clocks.previous(REF)[0])
                self.remote.side_effect = fetch
                clocks.previous.cache_clear()
                self.assertEqual(scheduler.read_deadlines(REF)[1]["land-prices"], current.deadline)

    def test_retiring_one_collector_does_not_disable_other_clocks_or_hide_invalid_entries(self):
        current = marker(NOW)
        former = {**marker(NOW, ident=2), "key": current["key"].replace("land-prices", "housing-starts")}
        former_notice = {**current, "id": 3, "key": "project-collection-success-v1-aichi-eia-42-1"}
        rows = [current, former, former_notice]
        self.serve(release(20, rows))
        self.caches.return_value = b'{"total_count":0,"actions_caches":[]}'
        self.assertEqual(len(clocks.unpack(*archive(rows), REF, NOW)), 3)
        keys = {k: v for k, v in clocks.CLOCKS.items() if k != "housing-starts"}
        phases = {k: v for k, v in projects.BOOTSTRAP_PHASES.items() if k != "aichi-eia"}
        with patch.dict(clocks.CLOCKS, keys, clear=True), patch.dict(projects.BOOTSTRAP_PHASES, phases, clear=True):
            self.assertEqual(clocks.previous(REF)[0], [current])
            self.assertEqual(scheduler.read_deadlines(REF)[1]["land-prices"], NOW + timedelta(days=30))
            for invalid in (current, marker(NOW, "corrupt"), {**former, "key": former["key"] + "-corrupt"}):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    clocks.unpack(*archive([current, invalid]), REF, NOW)

    def test_restore_a_third_failure_before_a_probe_then_report_the_fourth_only_once(self):
        first = failure("check", 403, int(NOW.timestamp()) - 8 * 86400)
        second = failure("check", 403, first.due, previous=first)
        third = failure("check", 403, second.due, previous=second, not_before=int(NOW.timestamp()))
        self.serve(release(33, [marker(datetime.fromtimestamp(third.last, timezone.utc), third.encode())]))
        self.caches.return_value = b'{"total_count":0,"actions_caches":[]}'
        observed = {**job(8, "land-prices"), "name": "check (land-prices) / check", "steps": [
            {"name": COMPARE, "conclusion": "failure"},
            {"name": "Save this source's timing state", "conclusion": "success"},
        ]}
        api = FakeGitHub(jobs=[observed])
        with TemporaryDirectory() as tmp, patch.dict(os.environ, RUNNER_TEMP=tmp, GITHUB_OUTPUT=tmp + "/out",
                GITHUB_STEP_SUMMARY=tmp + "/summary", SOURCE="land-prices", COLLECTION_EXIT_CODE="77"):
            state = Path(tmp) / "source-check-time"
            clocks.restore("land-prices", REF, state, recheck_cache=True)
            self.assertFalse(stats.locked_due("land-prices", state, NOW - timedelta(seconds=1)))
            self.assertTrue(stats.locked_due("land-prices", state, NOW))
            for offset, expected in ((-1, "not counted"), (0, "recorded in issue")):
                with patch.object(record, "time", return_value=int(NOW.timestamp()) + offset):
                    record.main("check")
                value = state.read_text().strip()
                api.caches = [{"ref": REF, "key": "source-check-v1-land-prices-43-2-initial-" + value}]
                self.assertIn(expected, report(api)[0])
            self.assertEqual(Retry.decode(value, NOW.timestamp()).deadline, HOLD)
            self.assertFalse(stats.locked_due("land-prices", state, NOW + timedelta(days=100)))
            self.assertIn("recorded in issue", report(api)[0])
            self.assertEqual(len(api.issues), 1)

    def test_missed_cache_download_does_not_erase_a_newer_retry_after(self):
        old = marker(NOW - timedelta(days=5))
        current = failure("prepare", 429, int(NOW.timestamp()), not_before=int(NOW.timestamp()) + 35 * 86400)
        live = marker(NOW, current.encode(), ident=2)
        self.serve(release(13, [old]))
        self.caches.return_value = json.dumps({"total_count": 1, "actions_caches": [live]}).encode()
        with TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            clocks.restore("land-prices", REF, state, recheck_cache=True)
            self.assertEqual(state.read_text().strip(), current.encode())
            self.assertFalse(stats.locked_due("land-prices", state, NOW + timedelta(days=29)))

    def test_locked_check_reconciles_a_restored_but_stale_cache_with_the_archive(self):
        oldest = NOW - timedelta(days=5)
        recent = NOW - timedelta(days=2)
        first = failure("check", 429, int(oldest.timestamp()))
        second = failure("check", 429, int(recent.timestamp()), previous=first,
                         not_before=int(NOW.timestamp()) + 86400)
        old = marker(oldest, first.encode())
        self.serve(release(13, [marker(recent, second.encode(), ident=2)]))
        self.caches.return_value = json.dumps({"total_count": 1, "actions_caches": [old]}).encode()
        with TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.write_text(first.encode() + "\n")
            clocks.restore("land-prices", REF, state, recheck_cache=True)
            self.assertEqual(state.read_text().strip(), second.encode())
            self.assertFalse(stats.locked_due("land-prices", state, NOW))

    def test_a_recent_local_refusal_survives_an_out_of_date_cache_listing(self):
        prior = marker(NOW - timedelta(days=33))
        self.serve(release(13, [prior]))
        self.caches.return_value = json.dumps({"total_count": 1, "actions_caches": [prior]}).encode()
        with TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            fresh = failure("prepare", 403, int(NOW.timestamp()))
            state.write_text(fresh.encode() + "\n")
            clocks.restore("land-prices", REF, state, recheck_cache=True)
            self.assertEqual(state.read_text().strip(), fresh.encode())
            self.assertFalse(stats.locked_due("land-prices", state, NOW))

    def test_one_thousand_clocks_with_pending_stages_still_fit_the_bounded_archive(self):
        directory = {f"municipal-statistics-{i:04d}": f"municipal-statistics-{i:04d}" for i in range(1000)}
        entries = []
        for i, source in enumerate(directory):
            first = failure("check", 429, int(NOW.timestamp()) - i, last_success=int(NOW.timestamp()) - i - 3600)
            retry = replace(first, pending=(replace(first, stage="prepare"), replace(first, stage="review")))
            entries.append({**marker(NOW, ident=i + 1), "key":
                            f"source-check-v1-{source}-{12345678910+i}-1-initial-{retry.encode()}"})
        self.serve()
        self.caches.return_value = b"\n".join(
            json.dumps({"total_count": len(entries), "actions_caches": entries[i:i+100]}).encode()
            for i in range(0, len(entries), 100)
        )
        with patch.dict(clocks.CLOCKS, directory, clear=True), TemporaryDirectory() as tmp, \
                patch.dict(os.environ, RUNNER_TEMP=tmp, GITHUB_OUTPUT=tmp + "/out"):
            clocks.save()
            payload = (Path(tmp) / clocks.FILE).read_bytes()
            self.assertGreater(len(payload), 128 * 1024)
            self.assertLess(len(payload), 512 * 1024)
            for body in (payload, payload.ljust(512 * 1024 + 1)):
                buffer = BytesIO()
                with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as target:
                    target.writestr(clocks.FILE, body)
                raw = buffer.getvalue()
                digest = "sha256:" + sha256(raw).hexdigest()
                if body == payload:
                    self.assertEqual(clocks.unpack(raw, digest, REF, NOW), entries)
                else:
                    with self.assertRaisesRegex(ValueError, "archive"):
                        clocks.unpack(raw, digest, REF, NOW)

    def test_do_not_expand_an_empty_matrix_during_an_outage(self):
        self.remote.side_effect = OSError("unavailable")
        self.caches.return_value = b'{"total_count":0,"actions_caches":[]}'
        self.assertEqual(scheduler.read_deadlines(REF)[1:3], ({}, {}))
        self.assertEqual(scheduler.next_timer(REF), 73)
        self.caches.side_effect = OSError("cache service also unavailable")
        self.assertEqual(scheduler.read_deadlines(REF)[1:3], ({}, {}))

    def test_a_real_first_check_is_still_eligible_and_an_untrusted_upload_is_not_a_clock(self):
        item, details, raw = release(9, [marker(NOW)])
        self.serve((item, details.replace("workflow_dispatch", "pull_request"), raw))
        self.caches.return_value = b'{"total_count":0,"actions_caches":[]}'
        with TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            clocks.restore("land-prices", REF, state)
            self.assertTrue(stats.locked_due("land-prices", state, NOW))
            self.assertTrue("land-prices" in scheduler.read_deadlines(REF)[1])
        self.assertEqual(self.remote.call_count, 2)

    def test_reruns_and_manual_dispatch_restore_timing_before_contacting_the_source(self):
        workflow = (WORKFLOWS / "update-source.yml").read_text()
        check, tail = workflow.split("\n  prepare:\n")
        prepare, review = tail.split("\n  review:\n")
        self.assertIn("scripts/collection_checkpoint.py restore", check.split("id: fetch")[0])
        self.assertIn("!inputs.due_only", check)
        self.assertIn("scripts/collection_checkpoint.py restore", review.split("id: recheck")[0])
        self.assertIn('test -s "$RUNNER_TEMP/source-check-time"', prepare.split("id: prepare")[0])
        self.assertNotIn("actions: read", prepare)
        advance = (WORKFLOWS / "check-data-updates.yml").read_text().split("  advance:\n")[1].split("  audit:\n")[0]
        self.assertEqual(advance.count("timeout-minutes: 1\n"), 2)


class ManualMatrixTest(unittest.TestCase):
    def call(self, module, args, *, too_many=False):
        with patch.object(sys, "argv", ["schedule", *args]), \
                redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as error:
            if too_many:
                with self.assertRaises(SystemExit) as stopped:
                    module.main()
                self.assertEqual(stopped.exception.code, 2)
                self.assertEqual(output.getvalue(), "")
                for word in ("257", "256", "source", "recover=true"):
                    self.assertIn(word, error.getvalue())
            else:
                module.main()
                return json.loads(output.getvalue())

    def test_all_statistics_are_selected_or_an_actionable_error_is_returned(self):
        roster = [f"statistics-{n:03}" for n in range(257)]
        all_sources = ["--source", "all"]
        with patch.object(stats, "SCHEDULED_SOURCE_IDS", roster[:256]):
            self.assertEqual(self.call(stats, all_sources), roster[:256])
        with patch.object(stats, "SCHEDULED_SOURCE_IDS", roster):
            self.call(stats, all_sources, too_many=True)
            self.assertEqual(self.call(stats, ["--source", roster[-1]]), roster[-1:])
            # Apply the limit after due-only filtering, never against the whole registry.
            due = [*all_sources, "--due-only", "--ref", REF, "--now", NOW.isoformat()]
            with patch.object(stats, "read_cache_pages", return_value=[]), \
                    patch.object(stats, "access_holds", return_value=set()) as holds:
                self.call(stats, due, too_many=True)
                holds.return_value = {roster[0]}
                self.assertEqual(self.call(stats, due), roster[1:])

    def test_project_matrix_limit_does_not_truncate_the_history_lookup(self):
        roster = [f"collector-{n:03}" for n in range(257)]
        lookup = ["--mode", "force", "--family", "history"]
        matrix = [*lookup, "--matrix"]
        with patch.dict(projects.FAMILIES, history=roster[:256]):
            self.assertEqual(self.call(projects, matrix), roster[:256])
        with patch.dict(projects.FAMILIES, history=roster):
            self.call(projects, matrix, too_many=True)
            self.assertEqual(self.call(projects, [*matrix, "--source", roster[-1]]), roster[-1:])
            self.assertEqual(self.call(projects, lookup), roster)
        workflow = (WORKFLOWS / "collect-development-discovery.yml").read_text()
        self.assertIn("--matrix", workflow.split("history=$(")[0])
        self.assertNotIn("--matrix", workflow.split("history=$(")[1])
