"""Regression coverage for one private counterfactual after a held pilot."""
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).parent))

from development_drafts import console, costs, desk, editorial, journal, planner, provider, report
from test_development_console import rows
from test_development_drafts import NOW, STATEMENT, Stub, answer, fixture


def reply(src, *, held=False, old=False, over=False):
    result = []
    for row in rows(src):
        entry = answer(row)
        body = entry["response"]["body"]
        payload = body["output"][0]["content"][0]
        parsed = provider.parse_json(payload["text"])
        if held:
            parsed.update(verdict="hold", headline="旧版の保留理由は不明")
        if not old:
            parsed["reason"] = "判断の前に比較できる" if not held else "比較地点を特定できない"
        if over:
            body["usage"]["input_tokens"] = 32769
        payload["text"] = provider.packed(parsed)
        result.append(provider.packed(entry))
    return "\n".join(result).encode()


class ComparisonTest(unittest.TestCase):
    def setUp(self):
        self.state, self.api = journal.fresh(), Stub()
        self.cases = [fixture(n) for n in (1, 2, 3)]
        for c in self.cases:
            c["facts"] = {"area": "【庁 p.1】広場10㎡", "lane": "【県 p.3】歩道の整備を予定"}
        self.work = desk.Desk(self.state, lambda: None, self.api, self.cases, now=lambda: NOW)
        self.assertFalse(self.work.reserve(STATEMENT, "pilot"))
        for job in self.state["jobs"].values():
            if job["track"] == "decision":
                self.work._decide(job, STATEMENT)
        for src in self.stage():
            self.collect(src, held=True, old=True)
        self.initial = deepcopy(self.state)

    def stage(self, *, start=False):
        return list(console.prepare(self.state, self.cases, STATEMENT, NOW, compare_holds=start).values())

    def collect(self, src, **options):
        console.collect(self.state, self.cases, NOW, src, reply(src, **options))

    def test_control_is_immutable_no_repeat_or_automatic_spending(self):
        with self.assertRaises(costs.DraftError):
            self.stage()
        files = self.stage(start=True)
        self.assertEqual(journal.held(self.state, NOW)[1], costs.amount("2.4576"))
        self.assertLess(sum(journal.held(self.state, NOW)[:2]), planner.PILOT_LIMIT)
        self.assertEqual([len(rows(src)) for src in files], [2, 1])
        for src in files:
            for row in rows(src):
                body = row["body"]
                self.assertEqual(provider.parse_json(body["input"])["previous"], {})
                self.assertIn("reason", body["text"]["format"]["schema"]["required"])
            self.collect(src)
        self.work.send_ready(STATEMENT)
        self.assertFalse(self.api.uploads)
        self.assertEqual(len(self.api.traces), 3)
        for size in (2, 3):
            src, = self.stage()
            self.assertEqual(len(rows(src)), size)
            self.assertNotIn("旧版", src.decode())
            if size == 3:
                for r in rows(src):
                    draft = provider.parse_json(r["body"]["input"])["previous"]["write"]
                    self.assertEqual(set(draft), {*editorial.DRAFT_FIELDS, "evidence"})
            self.collect(src)
        with self.assertRaises(costs.DraftError):
            self.stage(start=True)
        with self.assertRaises(costs.DraftError):
            self.stage()
        for key, old in self.initial["jobs"].items():
            self.assertEqual(self.state["jobs"][key], old)
        result = report.summary(self.state, self.cases, NOW)
        self.assertEqual([t["status"] for t in result["tasks"] if t["edition"] == editorial.CONDITIONAL],
                         ["private-review", "private-review"])
        self.assertEqual(journal.held(self.state, NOW)[1], 0)

    def test_any_new_hold_stops_only_that_article(self):
        for src in self.stage(start=True):
            self.collect(src, held=True)
        with self.assertRaises(costs.DraftError):
            self.stage()
        self.assertEqual(journal.held(self.state, NOW)[1], 0)
        for key in self.state["comparison"]:
            job = self.state["jobs"][key]
            self.assertEqual(job["stop"], "editorial-hold")
            self.assertEqual(job["parts"]["write"]["state"], "unused")
            self.assertTrue(job["parts"]["prepare"]["result"]["reason"])

    def test_no_comparison_for_missing_receipts_other_charges_or_changed_facts(self):
        key = next(k for k, j in self.initial["jobs"].items() if j["track"] == "normal")
        for mutation in ({"state": "unknown"}, {"channel": "other"}, {"result": {}},
                         {"debit": costs.USD}, {"debit": 0}):
            state = deepcopy(self.initial)
            state["jobs"][key]["parts"]["prepare"].update(mutation)
            with self.assertRaises(costs.DraftError):
                console.prepare(state, self.cases, STATEMENT, NOW, compare_holds=True)
            self.assertNotIn("comparison", state)
        updated = deepcopy(self.cases)
        updated[0]["evidence_id"] = "b" * 64
        costly = deepcopy(self.initial)
        part = next(j["parts"]["challenge"] for j in costly["jobs"].values() if j["track"] == "deep")
        part["debit"] = part["usage"]["estimated"] = costs.amount("0.35")
        with self.assertRaisesRegex(costs.DraftError, "exceeds remaining pilot"):
            console.prepare(costly, self.cases, STATEMENT, NOW, compare_holds=True)
        later = NOW + timedelta(seconds=1)
        for cases, delta in ((updated, {}), (self.cases, {"other_planned_usd": "19"}),
                             (self.cases, {"other_pending_usd": "1"}),
                             (self.cases, {"credit_room_usd": "20",
                                           "renewal_at": (later + timedelta(days=2)).isoformat()})):
            with self.assertRaises(costs.DraftError):
                console.prepare(self.state, cases, STATEMENT | delta | {"as_of": later.isoformat()},
                                later, compare_holds=True)
            self.assertEqual(self.state, self.initial)

    def test_cannot_use_old_reasonless_rows_or_single_publisher(self):
        row = rows(self.stage(start=True)[0])[0]
        case = deepcopy(self.cases[0])
        result = provider.parse_json(answer(row)["response"]["body"]["output"][0]["content"][0]["text"])
        self.assertFalse(editorial.valid(case, "prepare", result, edition=editorial.CONDITIONAL))
        result["reason"] = "判断できる"
        case["facts"]["lane"] = "【庁 p.3】歩道の整備を予定"
        self.assertFalse(editorial.valid(case, "prepare", result, edition=editorial.CONDITIONAL))
        case["facts"]["lane"] = "【県 p.3】" + "街" * 10000
        with self.assertRaises(costs.DraftError):
            editorial.request(case, "deep", "challenge", {}, edition=editorial.CONDITIONAL)

    def test_comparison_specific_input_overrun_counts_cost_and_stops(self):
        normal, deep = self.stage(start=True)
        self.collect(deep, over=True)
        self.collect(normal, held=True)
        self.assertTrue(self.state["suspended"])
        job = next(self.state["jobs"][k] for k in self.state["comparison"]
                   if self.state["jobs"][k]["track"] == "deep")
        self.assertEqual(job["stop"], "overrun")
        self.assertEqual(report.outcome(job, next(c for c in self.cases if c["id"] == job["case"])), "overrun")
        self.assertGreater(job["parts"]["challenge"]["debit"], 0)
        with self.assertRaises(costs.DraftError):
            self.stage()

    def test_failed_earlier_order_retains_charge_even_when_hold_arrives_last(self):
        normal, deep = self.stage(start=True)
        cid = rows(deep)[0]["custom_id"]
        error = provider.packed({"custom_id": cid, "error": {"code": "failed"}}).encode()
        console.collect(self.state, self.cases, NOW, deep, b"", error)
        self.collect(normal, held=True)
        task = next(t for t in report.summary(self.state, self.cases, NOW)["tasks"]
                    if t["track"] == "deep" and t["edition"] == editorial.CONDITIONAL)
        self.assertEqual(task["status"], "unconfirmed")
        self.assertEqual(task["heldUsd"], "0.778240000")

    def test_later_uncertainty_blocks_the_next_wave(self):
        for src in self.stage(start=True):
            self.collect(src)
        then = NOW + timedelta(minutes=2)
        revised = STATEMENT | {"as_of": then.isoformat(), "other_pending_usd": "0.10"}
        with self.assertRaisesRegex(costs.DraftError, "outstanding"):
            console.prepare(self.state, self.cases, revised, then)
