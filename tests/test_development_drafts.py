"""Protocol regression tests with deliberately reordered, synthetic replies."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from development_drafts import costs, desk, editorial, journal, planner, provider, report


NOW = datetime(2026, 12, 20, 2, tzinfo=timezone.utc)
STATEMENT = {"as_of": NOW.isoformat(), "project_usd": "0.25", "other_usd": "0.25",
             "other_pending_usd": "0", "other_planned_usd": "5", "priority_planned_usd": None}


def fixture(n):
    return {"id": str(n), "area": "自治体", "name": "駅前広場", "observation": "2026-12-19",
            "source": "https://example.jp/doc.pdf", "source_digest": "a" * 64,
            "sources": {"庁": {}, "県": {}}, "evidence_id": provider.digest(n),
            "facts": {"area": "広場10㎡", "lane": "歩道の整備を予定"},
            "question": "商店が選ぶ場所は？" if n % 2 else "いつ歩くか？"}


def usage(model, output=0):
    return {"model": model, "usage": {"input_tokens": 1000, "output_tokens": output,
                                     "input_tokens_details": {"cached_tokens": 0}}}


def answer(row):
    step = row["custom_id"].split("-")[0]
    result = {"evidence": ["area", "lane"]}
    if step in editorial.REVIEW:
        result.update(verdict="pass", reason="通行の条件を仮定と区別した")
    else:
        result.update(verdict="candidate", headline="広場", reading="広場に歩道を整備する予定",
                      alternative="駅の中で移動が終わることも", check="店先を観察する",
                      if_true="店先へ下りれば出店", if_false="通らなければ駅内を候補に")
    msg = {"type": "message", "status": "completed", "role": "assistant",
           "content": [{"type": "output_text", "text": provider.packed(result)}]}
    body = usage(row["body"]["model"], 500) | {"status": "completed", "output": [msg]}
    return {"custom_id": row["custom_id"], "response": {"status_code": 200, "body": body}}


class Stub:
    def __init__(self):
        self.traces = []
        self.uploads = {}
        self.batches = {}
        self.responses = {}

    def decide(self, payload, trace):
        self.traces.append(trace)
        return usage(costs.LUNA) | {"answers": [
            {"type": "predicate", "name": q["name"], "probability": 0.76} for q in payload["questions"]]}

    def upload(self, rows, trace):
        name = "file-input" + str(len(self.uploads))
        self.uploads[name] = rows
        return name

    def submit(self, input_id, trace):
        bid = "batch_" + str(len(self.batches))
        out = "file-output" + str(len(self.batches))
        self.batches[bid] = {
            "id": bid, "endpoint": "/v1/responses", "completion_window": "24h", "input_file_id": input_id,
            "metadata": {"ledger": trace}, "status": "validating", "output_file_id": out}
        self.responses[out] = [answer(r) for r in reversed(self.uploads[input_id])]
        return self.batches[bid]

    def finish(self):
        for group in self.batches.values():
            n = len(self.uploads[group["input_file_id"]])
            group.update(status="completed", created_at=2000, completed_at=2250,
                         request_counts={"completed": n, "failed": 0, "total": n})

    def retrieve(self, bid):
        return self.batches[bid]

    def content(self, file_id):
        return b"\n".join(provider.packed(row).encode() for row in self.responses[file_id])


class PrivateReadingTest(unittest.TestCase):
    def setUp(self):
        self.at = NOW
        self.service = Stub()
        self.saved = self.state = journal.fresh()
        self.cases = [fixture(i) for i in (1, 2, 3)]
        self.work = desk.Desk(self.state, self.save, self.service, self.cases, now=lambda: self.at)

    def save(self):
        self.saved = deepcopy(self.state)

    def start(self):
        self.assertEqual(self.work.reserve(STATEMENT, "pilot"), [])
        self.work.send_ready(STATEMENT)

    def test_three_waves_idempotent_pilot_and_private_report(self):
        self.start()
        self.assertEqual(len(self.service.traces), 3)
        self.assertEqual([len(r) for r in self.service.uploads.values()], [2, 1])
        for rows in self.service.uploads.values():
            self.assertEqual(len({r["body"]["model"] for r in rows}), 1)
            for r in rows:
                self.assertNotIn("example.jp", provider.packed(r))
                self.assertFalse(r["body"]["store"])
                self.assertFalse(r["body"]["tools"])
        self.work.poll()
        self.work.send_ready(STATEMENT)
        self.assertEqual(len(self.service.batches), 2)
        for n in (3, 4, 4):
            self.service.finish()
            self.work.poll()
            self.work.send_ready(STATEMENT)
            self.assertEqual(len(self.service.batches), n)
        self.start()
        self.assertEqual(len(self.service.traces), 3)
        self.assertEqual([len(r) for r in self.service.uploads.values()], [2, 1, 2, 3])
        view = report.summary(self.saved, self.cases, NOW)
        self.assertEqual(view["heldUsd"], "0.000000000")
        # 3 * $0.0001 + 7 * $0.0035 + 1 * $0.014.
        self.assertEqual(view["estimatedUsd"], "0.038800000")
        self.assertEqual(sum(t["status"] == "private-review" for t in view["tasks"]), 2)
        self.assertTrue(all(b["elapsedSeconds"] == 250 for b in view["batches"]))
        self.assertNotIn("店先", provider.packed(view))
        self.assertNotIn("batch_", provider.packed(view))
        self.assertIn("店先", provider.packed(report.summary(self.saved, self.cases, NOW, private=True)))
        self.assertNotIn("店先", provider.packed(report.summary(self.saved, [], NOW, private=True)))

    def test_decisions_not_bought_without_competition_or_unreviewed_evidence_for_articles(self):
        leads = [c | {"question": ""} for c in self.cases]
        self.assertEqual(planner.select(self.state, leads[:2], mode="regular"), [])
        work = planner.select(self.state, leads, mode="regular")
        self.assertEqual([t for _, t in work], ["decision"] * 3)
        blocked = STATEMENT | {"project_usd": "19.997"}
        self.assertEqual(len(planner.book(self.state, work, blocked, NOW)), 3)
        self.assertFalse(self.state["jobs"])
        with self.assertRaises(costs.DraftError):
            editorial.request(leads[0], "normal", "prepare", {})

    def test_missing_decision_does_not_trigger_retry_or_batch(self):
        with patch.object(self.service, "decide", side_effect=provider.RequestError()):
            with self.assertRaises(provider.RequestError):
                self.start()
        self.assertTrue(any(j["parts"].get("decide", {}).get("state") == "sending"
                            for j in self.saved["jobs"].values()))
        with self.assertRaises(costs.DraftError):
            self.work.send_ready(STATEMENT)
        self.assertEqual(journal.held(self.saved, NOW)[1], planner.PILOT_LIMIT)
        self.assertFalse(self.service.batches)

    def test_fourth_read_does_not_depend_on_model_score(self):
        leads = [fixture(n) | {"question": ""} for n in range(9)]
        work = desk.Desk(self.state, self.save, self.service, leads, now=lambda: NOW)
        work.reserve(STATEMENT, "regular", seats=4)
        self.assertIsNone(planner.compare(self.state, leads, 4))
        work.send_ready(STATEMENT)
        ballot = planner.compare(self.state, leads, 4)
        self.assertEqual(len(ballot["suggested"]), 3)
        self.assertEqual(len(ballot["independent"]), 1)
        self.assertFalse(set(ballot["suggested"]) & set(ballot["independent"]))
        self.assertEqual(self.service.uploads, {})

    def test_lost_batch_response_requires_verified_recovery(self):
        submit = self.service.submit

        def lost(*args):
            submit(*args)
            raise provider.RequestError()

        with patch.object(self.service, "submit", side_effect=lost):
            with self.assertRaises(provider.RequestError):
                self.start()
        with self.assertRaises(costs.DraftError):
            self.work.send_ready(STATEMENT)
        self.assertEqual(len(self.service.batches), 1)
        original = self.service.batches["batch_0"].copy()
        self.service.batches["batch_0"].update(input_file_id="file-unrelated")
        with self.assertRaises(costs.DraftError):
            self.work.recover("batch_0")
        self.service.batches["batch_0"] = original
        self.work.recover("batch_0")
        self.work.send_ready(STATEMENT)
        self.assertEqual(len(self.service.batches), 2)

    def test_duplicate_result_quarantines_group_without_blocking_other_settlement(self):
        self.start()
        self.service.finish()
        first = self.service.responses["file-output0"]
        first.append(first[0])
        with self.assertRaises(costs.DraftError):
            self.work.poll()
        self.assertEqual([g["state"] for g in self.state["groups"].values()], ["sent", "closed"])
        first.pop()
        self.work.poll()
        self.assertTrue(all(g["state"] == "closed" for g in self.state["groups"].values()))

    def test_withdrawn_debit_preserved_no_reuse(self):
        self.start()
        self.service.finish()
        self.work.cases.clear()
        self.work.poll()
        self.work.send_ready(STATEMENT)
        view = report.summary(self.saved, [], NOW)
        self.assertEqual(len(self.service.batches), 2)
        self.assertEqual(view["estimatedUsd"], "0.021300000")
        self.assertEqual(view["heldUsd"], "0.000000000")

    def test_expired_partial_results_charged_other_receipts_held(self):
        self.start()
        self.service.finish()
        self.service.batches["batch_0"].update(status="expired")
        self.service.responses["file-output0"].pop()
        self.work.poll()
        self.assertGreater(journal.held(self.state, NOW)[1], 0)
        with self.assertRaises(costs.DraftError):
            self.work.send_ready(STATEMENT)
        self.assertEqual(len(self.service.batches), 2)
        self.at += timedelta(days=40)
        self.work.expire()
        self.assertEqual(journal.held(self.state, self.at)[1], costs.reserve("prepare"))

    def test_block_unproven_numbers_and_non_json(self):
        self.start()
        self.service.finish()
        response = self.service.responses["file-output0"][0]["response"]
        text = response["body"]["output"][0]["content"][0]
        text["text"] = text["text"].replace("店先を", "2037年に店先を")
        self.work.poll()
        view = report.summary(self.state, self.cases, NOW, private=True)
        self.assertNotIn("2037", provider.packed(view))
        self.assertEqual(sum(t["status"] == "validation" for t in view["tasks"]), 1)
        for raw in ('{"x":1,"x":2}', '[]', '{"a":NaN}', '{"a":1e999}'):
            with self.assertRaises(costs.DraftError):
                provider.parse_json(raw)

    def test_reference_page_numbers_are_not_observations(self):
        case = fixture(1)
        case["facts"] = {"area": "【自治体 p.19】広場", "lane": "【自治体 p.20】歩道"}
        result = dict.fromkeys(editorial.DRAFT_FIELDS, "比べる")
        result.update(verdict="candidate", evidence=["area", "lane"], if_false="見送る",
                      reading="事故は19件から20件に増えました")
        self.assertFalse(editorial.valid(case, "write", result))
