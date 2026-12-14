import copy
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from hashlib import sha256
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
import collect_development_discovery as discovery


class ExampleRegister:
    def __init__(self):
        self.rows = [{"id": "1", "title": "建設計画", "trackUrl": "https://official.test/1"}]

    def collect(self, source, get):
        return copy.deepcopy(self.rows)

    def extract_detail(self, source, url, body):
        return {"stage": body.decode(), "documents": [{"title": "公表資料", "url": "https://official.test/file.pdf"}]}


class DiscoveryTests(unittest.TestCase):
    def test_register_detail_and_same_url_pdf_revisions(self):
        registry = ExampleRegister()
        contents = {"https://official.test/1": b"plan", "https://official.test/file.pdf": b"%PDF-first"}
        with TemporaryDirectory() as tmp, patch.dict(discovery.PARSER, {"tokyo-eia": registry}):
            history = Path(tmp) / "history"
            originals = Path(tmp) / "raw"
            start = datetime(2026, 1, 1, tzinfo=timezone.utc)
            coverage = discovery.ObservationCoverage()

            def collect(step):
                nonlocal coverage
                coverage = discovery.ObservationCoverage()
                path = discovery.collect("tokyo-eia", history, originals, start + timedelta(hours=step),
                                         contents.__getitem__, coverage)
                return json.loads(path.read_bytes()) if path else None

            baseline = collect(0)
            self.assertEqual(baseline["projects"][0]["firstObservedAt"], baseline["baselineObservedAt"])
            self.assertIsNone(collect(1))
            self.assertIn("Observation **unchanged**", coverage.summary("tokyo-eia", failed=False))
            self.assertEqual(coverage.details.succeeded, 1)
            self.assertEqual(coverage.details.changed, 0)
            contents["https://official.test/file.pdf"] = b"%PDF-revision"
            revised = collect(2)
            self.assertEqual(revised["pdfFingerprints"]["https://official.test/file.pdf"]["sha256"],
                             sha256(b"%PDF-revision").hexdigest())
            self.assertIn("Observation **evidence changed**", coverage.summary("tokyo-eia", failed=False))
            self.assertEqual(coverage.pdfs.changed, 1)
            registry.rows.append({"id": "2", "title": "新計画", "trackUrl": "https://official.test/2"})
            contents["https://official.test/2"] = b"proposal"
            new = collect(3)
            self.assertEqual(new["projects"][1]["detail"]["facts"]["stage"], "proposal")
            self.assertEqual(new["projects"][1]["firstObservedAt"], new["observedAt"])
            self.assertIn("Project records new **1** and updated **0**", coverage.summary("tokyo-eia", failed=False))
            del registry.rows[0]
            missing = collect(4)
            self.assertFalse(missing["projects"][0]["listed"])
            self.assertEqual(missing["projects"][0]["detail"], baseline["projects"][0]["detail"])
            self.assertIn("Project records new **0** and updated **1**", coverage.summary("tokyo-eia", failed=False))

    def test_transient_detail_error_preserves_last_good_facts(self):
        registry = ExampleRegister()
        with TemporaryDirectory() as tmp, patch.dict(discovery.PARSER, {"tokyo-eia": registry}):
            def get(url):
                return b"%PDF-one" if url.endswith(".pdf") else b"proposal"
            at = "2026-01-01T00:00:00Z"
            previous = discovery.build("tokyo-eia", {}, at, get, Path(tmp), self.fail)
            warnings = []
            def failing(url):
                raise OSError("temporary timeout")
            current = discovery.build("tokyo-eia", previous, at, failing, Path(tmp), warnings.append)
            self.assertEqual(current, previous)
            self.assertEqual(len(warnings), 2)

    def test_coverage_marker_is_only_for_a_fresh_successful_collection(self):
        with TemporaryDirectory() as tmp:
            history = Path(tmp) / "history"
            args = ["collector", "--source", "tokyo-eia", "--history-dir", str(history), "--record-coverage"]
            with (patch.dict(discovery.PARSER, {"tokyo-eia": ExampleRegister()}),
                  patch.object(discovery, "official_fetch", return_value=lambda url: b"%PDF-text"),
                  patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""}),
                  patch.object(sys, "argv", args), redirect_stdout(StringIO()), redirect_stderr(StringIO())):
                discovery.main()
                self.assertEqual((history / ".complete").read_text(), "tokyo-eia\n")
                with self.assertRaises(SystemExit):
                    discovery.main()

    def test_cli_reports_budget_and_partial_coverage_without_echoing_input(self):
        source = "tokyo-eia"
        registry = ExampleRegister()
        registry.rows = [
            {"id": str(i), "title": "private project title", "trackUrl": f"https://official.test/{i}",
             "documentUrl": f"https://official.test/{i:02}.pdf"}
            for i in range(1, 16)
        ]
        private_error = "private title from <html> https://official.test/secret\n## bogus output"
        requests = []

        def get(url):
            requests.append(url)
            if url.endswith("/15"):
                raise ValueError(private_error)
            if url.endswith("/01.pdf"):
                raise HTTPError(url, 503, private_error, {}, None)
            return b"%PDF-contents" if url.endswith(".pdf") else b"unchanged"

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            summary = root / "summary.md"
            hint = root / "retry.json"
            history = root / "history"
            originals = root / "originals"
            argv = ["collector", "--source", source, "--history-dir", str(history), "--originals-dir", str(originals), "--record-coverage"]
            with (
                patch.dict(discovery.PARSER, {source: registry}),
                patch.object(discovery, "official_fetch", return_value=get),
                patch.object(sys, "argv", argv),
                patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary), "COLLECTION_RETRY_HINT": str(hint)}),
                redirect_stdout(StringIO()) as output,
                redirect_stderr(StringIO()) as errors,
            ):
                discovery.main()
            self.assertFalse((history / ".complete").exists())
            self.assertFalse(hint.exists())
            self.assertEqual(len(requests), 18)
            observation, = (history / source).glob("*.json")
            text = summary.read_text()
            self.assertEqual(output.getvalue(), f"{observation}\n")
            self.assertIn(text, errors.getvalue())
            self.assertIn("東京都 (`metro.tokyo.lg.jp`) · `tokyo-eia`", text)
            self.assertIn("Result **partial**", text)
            self.assertIn("| Required register | 1 | 1 | 1 | 0 | 0 |", text)
            self.assertIn("| Project details | 15 | 12 | 11 | 1 | 3 |", text)
            self.assertIn("| Linked PDFs | 16 | 6 | 5 | 1 | 10 |", text)
            for hidden in ("https://", "<html>", "private title", "private project", "bogus output"):
                self.assertNotIn(hidden, output.getvalue() + errors.getvalue() + text)

    def test_register_failure_has_unknown_optional_coverage_and_nonzero_exit(self):
        source = "tokyo-eia"
        registry = ExampleRegister()
        url = "https://official.test/private"
        failure = HTTPError(url, 503, "<html>private title", {}, None)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            summary = root / "summary.md"
            hint = root / "retry.json"
            history = root / "history"
            argv = ["collector", "--source", source, "--history-dir", str(history)]
            with (
                patch.dict(discovery.PARSER, {source: registry}),
                patch.object(registry, "collect", side_effect=failure),
                patch.object(sys, "argv", argv),
                patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary), "COLLECTION_RETRY_HINT": str(hint)}),
                redirect_stdout(StringIO()),
                redirect_stderr(StringIO()) as errors,
                self.assertRaises(SystemExit) as failed,
            ):
                discovery.main()
            self.assertEqual(failed.exception.code, 1)
            self.assertEqual(json.loads(hint.read_text()), {"kind": "transient", "not_before": 0, "http_status": 503})
            text = summary.read_text()
            self.assertEqual(errors.getvalue(), f"{text}tokyo-eia: HTTP Error 503\n")
            self.assertIn("Result **failed**", text)
            self.assertIn("| Required register | 1 | 1 | 0 | 1 | 0 |", text)
            self.assertIn("| Project details | — | 0 | 0 | 0 | — |", text)
            self.assertIn("| Linked PDFs | — | 0 | 0 | 0 | — |", text)
            self.assertEqual(list(history.rglob("*.json")), [])

    def test_optional_304_succeeds_with_validator_only_snapshot(self):
        class Publisher:
            def __call__(self, url):
                return b"fixed facts"

            def observe_pdf(self, url, previous):
                if previous is None:
                    return {"sha256": "a" * 64, "bytes": 12, "etag": '"old"'}, False
                return {**previous, "etag": '"renewed"'}, True

        source = "tokyo-eia"
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with TemporaryDirectory() as tmp, patch.dict(discovery.PARSER, {source: ExampleRegister()}):
            root = Path(tmp)
            publisher = Publisher()
            previous = discovery.collect(source, root, root / "originals", start, publisher)
            coverage = discovery.ObservationCoverage()
            revised = discovery.collect(source, root, root / "originals", start + timedelta(hours=1), publisher, coverage)
            before = json.loads(previous.read_bytes())
            after = json.loads(revised.read_bytes())
            self.assertEqual(before["projects"], after["projects"])
            self.assertEqual(set(after["pdfFingerprints"]["https://official.test/file.pdf"]), {"sha256", "bytes", "etag"})
            summary = coverage.summary(source, failed=False)
            self.assertIn("Result **successful**", summary)
            self.assertIn("| Linked PDFs | 1 | 1 | 1 | 0 | 0 |", summary)
            self.assertIn("PDF content new or changed **0** and unchanged **1**, including HTTP 304 **1**", summary)
            self.assertIn("Observation **HTTP validators only**", summary)
            self.assertIn("PDF validator changes with identical content **1**", summary)
            unchanged = discovery.ObservationCoverage()
            self.assertIsNone(discovery.collect(source, root, root / "originals", start + timedelta(hours=2),
                                                publisher, unchanged))
            self.assertEqual(unchanged.pdf_not_modified, 1)
            self.assertIn("Observation **unchanged**", unchanged.summary(source, failed=False))

    def test_bounded_rotation_reaches_every_item_with_repeated_new_entries(self):
        keys = [str(i) for i in range(70)]
        covered = set()
        for slot in range(14):
            selected = discovery.selection(keys, keys[-15:], slot, 12)
            self.assertEqual(len(selected), 12)
            covered.update(selected)
        self.assertEqual(covered, set(keys))

    def test_latest_public_observations_reference_their_actual_originals(self):
        for source, metadata in discovery.SOURCES.items():
            with self.subTest(source=source):
                latest = max((discovery.HISTORY / source).glob("*.json"))
                state = json.loads(latest.read_bytes())
                self.assertEqual(state["source"], source)
                self.assertEqual(state["url"], metadata["url"])
                self.assertEqual(latest.stem, state["observedAt"].replace(":", "-"))
                self.assertLessEqual(state["baselineObservedAt"], state["observedAt"])
                identifiers = [row["id"] for row in state["projects"]]
                self.assertEqual(len(identifiers), len(set(identifiers)))
                for raw in state["originals"]:
                    path = discovery.ORIGINALS / source / (raw["sha256"] + ".pdf")
                    self.assertEqual(raw["path"], path.relative_to(discovery.ROOT).as_posix())
                    body = path.read_bytes()
                    self.assertTrue(body.startswith(b"%PDF-"))
                    self.assertEqual(len(body), raw["bytes"])
                    self.assertEqual(sha256(body).hexdigest(), raw["sha256"])

    def test_archived_registers_are_content_addressed(self):
        url = "https://www.city.osaka.lg.jp/toshikeikaku/cmsfiles/contents/0000444/444122/kakonotosikeikakuan_R8.11.12.pdf"
        with TemporaryDirectory() as tmp:
            prefix = Path(tmp)
            good = discovery.CheckCounts()
            state = discovery.osaka_originals("osaka-city-planning-inspections", {url}, lambda _: b"%PDF-test", prefix, good)
            digest = state[0]["sha256"]
            self.assertEqual((prefix / "osaka-city-planning-inspections" / (digest + ".pdf")).read_bytes(), b"%PDF-test")
            self.assertEqual(good.table_row("Required archive originals"), "| Required archive originals | 1 | 1 | 1 | 0 | 0 |")
            bad = discovery.CheckCounts()
            with self.assertRaises(ValueError):
                discovery.osaka_originals("tokyo-eia", {url}, lambda _: b"%PDF-test", prefix, bad)
            self.assertEqual(bad.table_row("Required archive originals"), "| Required archive originals | 1 | 1 | 0 | 1 | 0 |")
