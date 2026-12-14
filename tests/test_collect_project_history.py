from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collect_project_history as history_collector
from collect_project_history import HISTORY, SOURCES, append_observation


START = datetime(2026, 12, 11, tzinfo=timezone.utc)


def osaka(target):
    return ('<p id="tmp_update">更新日：2024年11月1日</p><h1>なにわ筋線</h1>'
            '<h2>なにわ筋線の概要</h2><p>開業目標：' + target + '</p>').encode()


def koto(target):
    return ('<p id="tmp_update">更新日：2026年11月27日</p><h1>有楽町線の延伸（豊洲～住吉）</h1>'
            '<h2>整備概要</h2><p>' + target + 'の開業を目指し、事業を進めています。</p>'
            '<h2>過去の発表</h2><p>2030年の開業を目指していました。</p>').encode()


def progress(month):
    return (f'<a href="/yurakucho/pdf/progress/2026/{month:02}.pdf">'
            f'<p>工事進捗のお知らせ（2026年{month}月時点）</p></a>').encode()


class ProjectHistoryTest(unittest.TestCase):
    def setUp(self):
        self.history = Path(self.enterContext(TemporaryDirectory()))

    def test_cli_reports_unchanged_required_source_check(self):
        source = "osaka-naniwasuji"
        body = osaka("2032年度末")
        append_observation(source, self.history, body, START)
        summary = self.history / "summary.md"
        argv = ["collector", "--source", source, "--history-dir", str(self.history)]
        with (
            patch.object(sys, "argv", argv),
            patch.object(history_collector, "fetch_page", return_value=body),
            patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}),
            redirect_stdout(StringIO()) as output,
            redirect_stderr(StringIO()) as errors,
        ):
            history_collector.main()
        self.assertEqual(output.getvalue(), f"{source}: 前回と同じ公表内容です\n")
        self.assertEqual(errors.getvalue(), summary.read_text())
        self.assertIn("大阪府 (`pref.osaka.lg.jp`) · `osaka-naniwasuji`", errors.getvalue())
        self.assertIn("Required source check succeeded **1**. Observation **unchanged**.", errors.getvalue())

    def test_cli_records_denied_required_source_without_origin_details(self):
        source = "osaka-naniwasuji"
        hint = self.history / "retry.json"
        argv = ["collector", "--source", source, "--history-dir", str(self.history)]
        failure = HTTPError("https://publisher.example/private", 403, "private message", {}, None)
        with (
            patch.object(sys, "argv", argv),
            patch.object(history_collector, "fetch_page", side_effect=failure),
            patch.dict(os.environ, {"COLLECTION_RETRY_HINT": str(hint)}),
            redirect_stderr(StringIO()) as errors,
            self.assertRaises(SystemExit) as result,
        ):
            history_collector.main()
        self.assertEqual(result.exception.code, 1)
        self.assertIn("Required source check failed **1**.", errors.getvalue())
        self.assertNotIn("private", errors.getvalue())
        self.assertEqual(json.loads(hint.read_text()), {"kind": "denied", "not_before": 0, "http_status": 403})

    def test_osaka_changes_and_reversion_preserve_first_observation(self):
        a, b = osaka("2031年春（2030年度末）"), osaka("2032年度末")
        def add(html, day):
            return append_observation("osaka-naniwasuji", self.history, html, START + timedelta(days=day))
        first = add(a, 0)
        saved = first.read_bytes()
        # Moving an unrelated item or changing only the page edit date does not mean the goal changed.
        self.assertIsNone(add(a.replace(b"2024", b"2025") + b"<p>other</p>", 1))
        second = add(b, 2)
        self.assertEqual(json.loads(second.read_bytes())["facts"]["openingTarget"], "2032年度末")
        with self.assertRaises(ValueError):
            add(a, 2)
        third = add(a, 3)
        self.assertNotEqual(first, third)
        self.assertEqual(first.read_bytes(), saved)
        self.assertEqual(json.loads(saved)["sourceUpdatedOn"], "2024-11-01")
        with self.assertRaises(ValueError):
            add(osaka(""), 4)
        self.assertEqual(len(list(first.parent.iterdir())), 3)

    def test_koto_only_current_section_target_and_precision(self):
        first = append_observation("tokyo-yurakucho", self.history, koto("2030年代半ば"), START)
        self.assertEqual(json.loads(first.read_bytes())["facts"], {"openingTarget": "2030年代半ば"})
        with self.assertRaises(ValueError):
            append_observation("tokyo-yurakucho", self.history, koto("東京または2035年"), START)
        self.assertEqual(len(list(first.parent.iterdir())), 1)

    def test_progress_index_order_new_notice_and_invalid_url(self):
        def add(body, day):
            return append_observation("tokyo-yurakucho-progress", self.history, body, START + timedelta(days=day))
        first = add(progress(3) + progress(5), 0)
        self.assertIsNone(add(progress(5) + progress(3), 1))
        next_file = add(progress(3) + progress(4) + progress(5), 2)
        reports = json.loads(next_file.read_bytes())["facts"]["listedReports"]
        self.assertEqual([r["asOfMonth"] for r in reports], ["2026-03", "2026-04", "2026-05"])
        for invalid in (progress(3).replace(b'03.pdf', b'01.pdf'), b"<html>unavailable</html>"):
            with self.assertRaises(ValueError):
                add(invalid, 3)
        self.assertEqual(len(list(first.parent.iterdir())), 2)

    def test_published_observations_have_attribution_time_and_ordered_facts(self):
        for source in SOURCES:
            files = sorted((HISTORY / source).glob("*.json"))
            self.assertTrue(files, source)
            previous = None
            for file in files:
                with self.subTest(source=source, observation=file.name):
                    record = json.loads(file.read_bytes())
                    self.assertEqual(record["source"], source)
                    self.assertTrue(record["publisher"] and record["project"])
                    self.assertTrue(record["url"].startswith("https://"))
                    self.assertTrue(record["areaCodes"])
                    when = datetime.strptime(record["observedAt"], "%Y-%m-%dT%H:%M:%SZ")
                    self.assertEqual(file.stem, when.strftime("%Y-%m-%dT%H-%M-%SZ"))
                    self.assertRegex(record["pageSha256"], r"^[a-f0-9]{64}$")
                    facts = record["facts"]
                    if source != "osaka-city-retail-inspections":
                        self.assertNotEqual(previous, facts)
                    if source == "tokyo-yurakucho-progress":
                        months = [r["asOfMonth"] for r in facts["listedReports"]]
                        self.assertTrue(months)
                        self.assertEqual(months, sorted(set(months)))
                    elif source == "osaka-city-retail-inspections":
                        self.assertTrue(facts["notices"])
                        self.assertEqual(record["license"], history_collector.osaka_city_retail.LICENSE)
                        self.assertRegex(record["workbook"]["sha256"], r"^[a-f0-9]{64}$")
                    elif source == "osaka-retail-new-fy2026":
                        self.assertEqual(facts["fiscalYear"], 2026)
                        self.assertIsInstance(facts["notices"], list)
                    else:
                        datetime.strptime(record["sourceUpdatedOn"], "%Y-%m-%d")
                        self.assertTrue(facts["openingTarget"])
                    previous = facts
