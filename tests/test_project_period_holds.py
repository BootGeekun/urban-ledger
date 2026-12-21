"""Public dates are never reconstructed from a suspect interval."""
from copy import deepcopy
from datetime import datetime
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collect_development_discovery as discovery
from project_periods import REASON, reversed_periods
from project_update_policy import ProjectReviewRequired, check_discovery
from verify_project_history import verify_discovery

FIRST = "2026-01-01T00:00:00Z"
SECOND = "2026-01-08T00:00:00Z"
THIRD = "2026-01-15T00:00:00Z"
URL = "https://www.pref.aichi.jp/site/assessment/"
GOOD = "縦覧期間 2026年1月6日～2026年2月6日（2月20日 住民意見の提出期限）"
BAD = GOOD.replace("2026年2月", "2025年2月")
REPAIRED = GOOD.replace("2月6日", "2月8日")


def page(line):
    return f'<div id="main"><h1>事業</h1><h2>方法書手続</h2><p>{line}</p></div>'.encode()


def listing(*ids):
    return [{"id": key, "title": "事業", "trackUrl": URL + key + ".html"} for key in ids]


class Periods(unittest.TestCase):
    def test_only_matching_endpoints_are_compared(self):
        start, end = "2026-01-06", "2025-02-06"
        examples = [
            ("nagoya-eia", {"detail": {"facts": {"events": [
                {"stage": "準備書", "event": "縦覧・閲覧期間", "date": start, "endDate": end},
                {"stage": "準備書", "event": "開催", "date": start, "endDate": end}]}}}),
            ("nagoya-planning-notices", {"startDate": start, "endDate": end}),
            ("nagoya-planning-notices", {"detail": {"facts": {"startDate": start, "endDate": end}}}),
            ("osaka-city-planning-inspections", {"startsOn": start, "endsOn": end}),
            ("yokohama-planning-inspections", {"inspectionStartsOn": start, "inspectionEndsOn": end}),
        ]
        for source, row in examples:
            with self.subTest(source=source, row=row):
                data = {"source": source, "schemaVersion": 1, "baselineObservedAt": FIRST, "projects": [row]}
                self.assertEqual(len(reversed_periods(data)), 1)
                with self.assertRaisesRegex(ValueError, REASON):
                    verify_discovery(data, None, datetime.fromisoformat(FIRST), {})
                with self.assertRaisesRegex(ProjectReviewRequired, REASON):
                    check_discovery(source, {}, data, "example.org")
        notices = [{"noticeId": "1", "inspectionStartsOn": start, "inspectionEndsOn": end}]
        self.assertEqual(len(reversed_periods({"source": "osaka-city-retail-inspections",
                                              "facts": {"notices": notices}})), 1)
        self.assertFalse(reversed_periods({"source": "nagoya-planning-notices", "projects": [
            {"startDate": start, "detail": {"facts": {"startDate": end}}},
            {"startDate": end, "endDate": start}, {"startDate": end, "endDate": end}, {}]}))
        with self.assertRaises(ValueError):
            reversed_periods({"source": "nagoya-planning-notices",
                              "projects": [{"startDate": start, "endDate": "2026-02-30"}]})

    def build(self, previous, observed, pages, *, limit=12):
        source = "aichi-eia"
        coverage = discovery.ObservationCoverage()
        warnings = []
        def fetch(url):
            value = pages[Path(url).stem]
            if isinstance(value, Exception):
                raise value
            return page(value)
        with patch.object(discovery.PARSER[source], "collect", return_value=listing(*pages)), \
                patch.object(discovery, "DETAIL_LIMIT", limit):
            result = discovery.build(source, previous, observed, fetch, None, warnings.append, coverage)
        return result, coverage.summary(source, failed=False), warnings

    def test_only_suspect_detail_is_held_and_a_live_retry_is_required(self):
        baseline, _, _ = self.build({}, FIRST, {"x": GOOD, "y": GOOD})
        copy = deepcopy(baseline)
        held, summary, messages = self.build(baseline, SECOND, {"x": BAD, "y": REPAIRED})
        self.assertEqual(copy, baseline)
        self.assertNotIn("2025-02-20", json.dumps(held))
        self.assertEqual(held["projects"][0]["detail"], baseline["projects"][0]["detail"])
        self.assertEqual(held["projects"][1]["detail"]["factsObservedAt"], SECOND)
        self.assertFalse(reversed_periods(held))
        self.assertIn("Result **partial**", summary)
        self.assertIn("explicit", summary)
        self.assertEqual(len(messages), 1)
        for msg in [summary, *messages]:
            self.assertNotIn("https://", msg)
            self.assertNotIn("住民意見", msg)
        for line, limit in [(BAD, 12), (TimeoutError(), 12), (GOOD, 0), ("公表期間 2026年1月6日～2月7日", 12),
                            ("縦覧期間 2026年3月1日～4月1日", 12)]:
            with self.subTest(line=line, limit=limit):
                same, summary, warnings = self.build(held, THIRD, {"x": line, "y": REPAIRED}, limit=limit)
                self.assertEqual(same, held)
                self.assertIn("Result **partial**", summary)
                if not isinstance(line, Exception):
                    self.assertFalse(warnings)
        good, summary, _ = self.build(held, THIRD, {"x": GOOD, "y": REPAIRED})
        self.assertIn("Result **successful**", summary)
        self.assertNotIn("periodHold", good["projects"][0])
        self.assertIn("released **1**", summary)

    def test_new_project_has_no_invented_detail_or_date(self):
        result, summary, _ = self.build({}, FIRST, {"x": "縦覧期間 2026年12月2日〜1月6日"})
        item, = result["projects"]
        self.assertNotIn("detail", item)
        self.assertIn("periodHold", item)
        self.assertIn("unconfirmed", summary)
        good, _, _ = self.build(result, SECOND, {"x": "縦覧期間 2026年12月2日〜2027年1月6日"})
        self.assertEqual(good["projects"][0]["detail"]["factsObservedAt"], SECOND)
        self.assertNotIn("periodHold", good["projects"][0])

    def test_one_bad_detail_does_not_create_a_complete_attestation(self):
        source = "aichi-eia"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (patch.object(discovery.PARSER[source], "collect", return_value=listing("x")),
                  patch.object(discovery, "official_fetch", return_value=lambda url: page(BAD)),
                  patch.object(sys, "argv", ["collector", "--source", source, "--history-dir", tmp, "--record-coverage"]),
                  patch("sys.stderr", StringIO()), patch("sys.stdout", StringIO())):
                discovery.main()
            self.assertFalse((root / ".complete").exists())
            item, = (root / source).glob("*.json")
            held = json.loads(item.read_bytes())
            self.assertIn("periodHold", held["projects"][0])
            with self.assertRaisesRegex(ProjectReviewRequired, "held"):
                check_discovery(source, held, held, "www.pref.aichi.jp")

    def test_prior_facts_cannot_be_changed_or_released_by_just_removing_the_flag(self):
        def check(data, stamp, previous):
            return verify_discovery({**data, "observedAt": stamp}, datetime.fromisoformat(stamp),
                                    datetime.fromisoformat(FIRST), previous)
        initial = self.build({}, FIRST, {"x": GOOD})[0]
        prior = check(initial, FIRST, {})
        held = self.build(initial, SECOND, {"x": BAD})[0]
        pending = check(held, SECOND, prior)
        updated = self.build(held, THIRD, {"x": REPAIRED})[0]
        check(updated, THIRD, pending)
        with self.assertRaisesRegex(ValueError, "recovery evidence"):
            check(initial, THIRD, pending)
        for mode in ("date", "detail", "text", "duplicate"):
            item = deepcopy(held)
            row = item["projects"][0]
            ranges = row["periodHold"]["ranges"]
            if mode == "date":
                ranges[0]["end"] = ranges[0]["start"]
            elif mode == "detail":
                row["detail"]["factsObservedAt"] = SECOND
            elif mode == "text":
                ranges[0]["message"] = "not a public field"
            else:
                ranges.append(ranges[0])
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                check(item, SECOND, prior)

    def test_nagoya_independent_details_and_unconfirmed_evidence(self):
        line = "縦覧期間：令和８年１月６日から令和７年２月６日"
        for source, details in [
            ("nagoya-eia", {"events": [{"event": "縦覧期間", "stage": "公表", "date": "2026-01-06",
                                         "endDate": "2025-02-06"}]}),
            ("nagoya-planning-notices", {"startDate": "2026-01-06", "endDate": "2025-02-06"}),
        ]:
            for text, expected in [(line, "explicit"), (f"<script>{line}</script>", "unconfirmed"),
                                   (GOOD, "unconfirmed")]:
                module = discovery.PARSER[source]
                with (self.subTest(source=source, text=text),
                      patch.object(module, "collect", return_value=listing("x")),
                      patch.object(module, "extract_detail", return_value=details)):
                    data = discovery.build(source, {}, FIRST, lambda url: page(text), None, lambda _: None)
                    item, = data["projects"]
                    self.assertNotIn("detail", item)
                    self.assertEqual(item["periodHold"]["ranges"][0]["evidence"], expected)

    def test_bad_register_does_not_mark_unreadable_projects_as_delisted(self):
        source = "nagoya-planning-notices"
        register = [{"id": "x", "title": "案", "startDate": "2026-07-12", "endDate": "2026-07-10"}]
        with (patch.object(discovery.PARSER[source], "collect", return_value=register),
              self.assertRaisesRegex(ValueError, REASON)):
            discovery.build(source, {}, FIRST, None, None, None)

    def test_previous_bad_candidate_cannot_be_republished_or_used_for_tracking(self):
        from project_history_review import validate_inspection
        data = self.build({}, FIRST, {"x": GOOD})[0]
        data["projects"][0]["detail"]["facts"]["procedures"][0]["events"][0]["dates"][1] = "2025-02-06"
        content = json.dumps({**data, "observedAt": FIRST}).encode()
        name = FIRST.replace(":", "-") + ".json"
        with self.assertRaisesRegex(ValueError, REASON):
            validate_inspection(data["source"], content, name)
        with tempfile.TemporaryDirectory() as tmp:
            history = Path(tmp)
            (history / data["source"]).mkdir()
            (history / data["source"] / name).write_bytes(content)
            with self.assertRaisesRegex(ValueError, "pending observation"):
                discovery.collect(data["source"], history, None, datetime.fromisoformat(SECOND),
                                  lambda _: self.fail("must not reuse the pending observation"))
            self.assertEqual((history / data["source"] / name).read_bytes(), content)

    def test_another_reversal_cannot_replace_the_first_hold(self):
        first = self.build({}, FIRST, {"x": BAD})[0]
        second_line = BAD.replace("2025年", "2024年")
        second = self.build(first, SECOND, {"x": second_line})[0]
        # A changed end can otherwise form a chain leading to an unrelated good pair.
        unrelated = self.build(second, THIRD, {"x": second_line.replace("2026年", "2023年")})[0]
        self.assertEqual(unrelated, second)
        self.assertEqual(len(second["projects"][0]["periodHold"]["ranges"]), 2)
        restored = self.build(second, THIRD, {"x": GOOD})[0]
        self.assertNotIn("periodHold", restored["projects"][0])

    def test_release_needs_one_complete_page_and_partial_deletion_fails_verification(self):
        other = "公表期間 2026年3月1日～2025年3月15日"
        first = self.build({}, FIRST, {"x": BAD + " " + other})[0]
        previous = verify_discovery({**first, "observedAt": FIRST}, datetime.fromisoformat(FIRST),
                                    datetime.fromisoformat(FIRST), {})
        self.assertEqual(len(previous["x"]["periodHold"]["ranges"]), 2)
        forged = deepcopy(first)
        forged["projects"][0]["periodHold"]["ranges"].pop()
        with self.assertRaisesRegex(ValueError, "recovery evidence"):
            verify_discovery({**forged, "observedAt": SECOND}, datetime.fromisoformat(SECOND),
                             datetime.fromisoformat(FIRST), previous)
        # If one range is still withheld, the old detail cannot prove any partial release.
        partial = self.build(first, SECOND, {"x": GOOD + " " + other})[0]
        self.assertEqual(partial, first)
        one = other.replace("2025年", "2026年")
        self.assertEqual(self.build(partial, THIRD, {"x": one})[0], first)
        restored = self.build(partial, THIRD, {"x": GOOD + " " + one})[0]
        self.assertNotIn("periodHold", restored["projects"][0])
        verify_discovery({**restored, "observedAt": THIRD}, datetime.fromisoformat(THIRD),
                         datetime.fromisoformat(FIRST), previous)
