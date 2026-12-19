"""Owner-supervised dashboard delivery without a new API key or wider scopes."""
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
import io
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).parent))

from development_drafts import console, costs, desk, handoff, journal, pilot, provider, report
from test_development_drafts import NOW, STATEMENT, Stub, answer, fixture


def rows(payload):
    return [provider.parse_json(x) for x in payload.splitlines()]


def export(payload):
    return b"\n".join(provider.packed(answer(row)).encode() for row in reversed(rows(payload)))


class ConsoleTest(unittest.TestCase):
    def setUp(self):
        self.state = journal.fresh()
        self.api = Stub()
        self.cases = [fixture(i) for i in (1, 2, 3)]
        self.work = desk.Desk(self.state, lambda: None, self.api, self.cases, now=lambda: NOW)
        self.assertFalse(self.work.reserve(STATEMENT, "pilot"))
        self.screen = deepcopy(self.state)
        ticket = handoff.authorize(self.state, self.cases, "screen", STATEMENT, "a" * 40, 7, NOW, "stub")
        receipt = handoff.run_remote(ticket, self.cases, self.api, lambda: NOW)
        handoff.accept(self.state, self.cases, receipt, NOW)

    def stage(self):
        return list(console.prepare(self.state, self.cases, STATEMENT, NOW).values())

    def test_dashboard_uses_exact_same_rows_and_no_api_fallback(self):
        identical = deepcopy(self.state)
        orders = []
        for wave in (0, 1, 2):
            if not wave:
                handoff.authorize(identical, self.cases, "submit", STATEMENT, "a" * 40, 8, NOW, "stub")
            files = self.stage()
            with self.assertRaises(costs.DraftError):
                self.work.send_ready(STATEMENT)
            with self.assertRaises(costs.DraftError):
                self.stage()
            for src in files:
                group = self.state["operator"][sha256(src).hexdigest()]
                self.assertEqual(group["state"], "awaiting-console")
                self.assertEqual(journal.stamp(group["submitBy"]), NOW + timedelta(minutes=20))
                if not wave:
                    self.assertEqual(identical["bookedGroups"][provider.digest(rows(src))], group["members"])
                orders.append(len(rows(src)))
                console.collect(self.state, self.cases, NOW, src, export(src))
                with self.assertRaises(costs.DraftError):
                    console.collect(self.state, self.cases, NOW, src, export(src))
        self.assertEqual(orders, [2, 1, 2, 3])
        self.assertEqual(journal.held(self.state, NOW)[:2], (costs.amount("0.0388"), 0))
        self.assertEqual(len(self.api.traces), 3)
        self.assertFalse(self.api.uploads)
        with self.assertRaises(costs.DraftError):
            self.stage()
        self.assertNotIn("店先", provider.packed(report.summary(self.state, self.cases, NOW)))

    def test_mismatch_does_not_release_or_reexport(self):
        a, b = self.stage()
        ok = export(a)
        left, right = ok.splitlines()
        original = deepcopy(self.state)
        for src, reply in ((b, ok), (a + b" ", ok), (a, left), (a, b""),
                           (a, left + b"\n" + left), (a, ok.replace(b"200", b"400")),
                           (a, ok.replace(b"input_tokens", b"other", 1))):
            with self.assertRaises(costs.DraftError):
                console.collect(self.state, self.cases, NOW, src, reply)
            self.assertEqual(self.state, original)
        console.collect(self.state, self.cases, NOW, a, ok)
        with self.assertRaises(costs.DraftError):
            self.stage()

    def test_older_evidence_can_be_settled_but_not_used(self):
        first, second = self.stage()
        for src in (first, second):
            console.collect(self.state, [], NOW + timedelta(hours=2), src, export(src))
        self.assertEqual(journal.held(self.state, NOW)[:2], (costs.amount("0.0213"), 0))
        self.assertNotIn("店先", provider.packed(report.summary(self.state, [], NOW, private=True)))

    def test_missing_screen_wrong_evidence_stale_statement_and_budget_no_export(self):
        for state, cases, statement, now in (
                (self.screen, self.cases, STATEMENT, NOW),
                (self.state, self.cases[:2], STATEMENT, NOW),
                (self.state, self.cases, STATEMENT, NOW + timedelta(hours=25)),
                (self.state, self.cases, STATEMENT | {"project_usd": "19.80",
                                                      "as_of": (NOW + timedelta(minutes=1)).isoformat()},
                 NOW + timedelta(minutes=1))):
            with self.assertRaises(costs.DraftError):
                console.prepare(deepcopy(state), cases, statement, now)

    def test_denied_batch_get_prevents_input_upload(self):
        client = provider.OpenAI("dummy")
        with patch.object(client, "_send", side_effect=provider.RequestError(401)) as call:
            with self.assertRaises(provider.RequestError):
                client.upload(rows(self.stage()[0]), "1" * 64)
        call.assert_called_once_with("/batches?limit=1")

    def test_zip_from_github_connector_matches_run_and_archive_digest(self):
        payload = io.BytesIO()
        with ZipFile(payload, "w") as z:
            z.writestr("receipt.der", b"receipt")
        data = payload.getvalue()
        archive = Path(self.enterContext(TemporaryDirectory())) / "original.zip"
        archive.write_bytes(data)
        record = {"name": "private-receipt", "id": 81, "workflow_run": {"id": 5}, "expired": False,
                  "size_in_bytes": len(data), "digest": "sha256:" + sha256(data).hexdigest()}
        with patch.object(pilot, "github", return_value={"artifacts": [record]}) as call:
            self.assertEqual(pilot.download(5, archive), b"receipt")
            call.assert_called_once_with("actions/runs/5/artifacts")
            with self.assertRaises(costs.DraftError):
                pilot.download(6, archive)
            archive.write_bytes(data[:-1] + b"$")
            with self.assertRaises(costs.DraftError):
                pilot.download(5, archive)

    def test_dashboard_deadline_never_exceeds_the_budget_statement(self):
        state = deepcopy(self.state)
        late = NOW + timedelta(hours=23, minutes=59)
        with self.assertRaises(costs.DraftError):
            console.prepare(self.state, self.cases, STATEMENT, late)
        self.assertFalse(self.state.get("operator"))
        now = NOW + timedelta(hours=23, minutes=50)
        console.prepare(state, self.cases, STATEMENT, now)
        self.assertTrue(all(journal.stamp(g["submitBy"]) == NOW + timedelta(days=1)
                            for g in state["operator"].values()))

    def test_complete_export_with_errors_accounts_for_every_submitted_item(self):
        first, second = self.stage()
        # The normal article failed and the deep article's preparation succeeded.
        failed, ok = export(first).splitlines()
        cid = provider.parse_json(failed)["custom_id"]
        errors = provider.packed({"custom_id": cid, "error": {"code": "request_timeout"}}).encode()
        with self.assertRaises(costs.DraftError):
            console.collect(self.state, self.cases, NOW, first, ok, failed)
        console.collect(self.state, self.cases, NOW, first, ok, errors)
        console.collect(self.state, self.cases, NOW, second, export(second))
        normal, = [j for j in self.state["jobs"].values() if j["track"] == "normal"]
        self.assertEqual(normal["parts"]["prepare"]["state"], "unknown")
        self.assertNotIn("debit", normal["parts"]["prepare"])
        self.assertEqual(normal["parts"]["write"]["state"], "unused")
        self.assertEqual(normal["parts"]["verify"]["debit"], 0)
        self.assertEqual(journal.held(self.state, NOW)[0], costs.amount("0.0178"))
        with self.assertRaises(costs.DraftError):
            self.stage()
