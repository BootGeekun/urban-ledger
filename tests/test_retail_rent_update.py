import contextlib
import io
import json
from pathlib import Path
import shutil
import sys
from subprocess import CalledProcessError
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import check_retail_rent_update as check
import fetch_retail_rent as fetch
import prepare_retail_rent_update as prepare
from extract_retail_rent import RetailTable, read_table


def viewer_html(months, areas=("27140",), published="2024-05-31 08:30"):
    axes = {"1": areas, "2": months, "4": ("03001",)}
    return (
        '<script>var statDispId = "0003421913";</script>'
        f"<table><tr><th>公開年月日時分</th><td>{published}</td></tr></table>"
        + "".join(
            f'<option data-matter_id="{matter}" data-total="{len(codes)}"></option>'
            + "".join(f'<option data-matter_id="{matter}" data-code="{code}"></option>' for code in codes)
            for matter, codes in axes.items()
        )
    ).encode()


class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.metadata = fetch.parse_metadata(viewer_html(("2000000101", "2000000202")))
        self.previous = {
            "sources": [{"first_month": "2000-01", "last_month": "2000-02", "area_count": 1}],
            "source_metadata": self.metadata,
        }

    def test_last_month_and_official_timestamp_are_distinct(self):
        self.assertEqual(self.metadata["latest_month"], "2000-02")
        self.assertEqual(self.metadata["published_at"], "2024-05-31T08:30:00+09:00")
        self.assertEqual(self.metadata["revision"], "2000-02-20240531T083000JST")

    def test_detects_same_month_correction_and_unchanged_revision(self):
        self.assertFalse(fetch.revision_changed(self.previous, self.metadata))
        revised = fetch.parse_metadata(viewer_html(("2000000101", "2000000202"), published="2024-06-01 08:30"))
        self.assertTrue(fetch.revision_changed(self.previous, revised))

    def test_stale_or_missing_coverage_requires_human_review(self):
        stale = fetch.parse_metadata(viewer_html(("2000000101", "2000000202"), published="2024-05-30 08:30"))
        short = fetch.parse_metadata(viewer_html(("2000000101",)))
        for metadata in (stale, short):
            with self.assertRaisesRegex(ValueError, "human review"):
                fetch.revision_changed(self.previous, metadata)
        with self.assertRaisesRegex(ValueError, "monthly axis"):
            fetch.parse_metadata(viewer_html(("2000000101", "2000000303")))

    def test_checker_outputs_json_without_price_download(self):
        output = io.StringIO()
        with (patch.object(check, "read_current", return_value=self.previous),
              patch.object(fetch, "get_response", return_value=viewer_html(("2000000101", "2000000202"))) as call,
              patch.object(sys, "argv", ["check_retail_rent_update.py"]),
              contextlib.redirect_stdout(output)):
            check.main()
        call.assert_called_once_with(fetch.SOURCE_URL)
        self.assertFalse(json.loads(output.getvalue())["changed"])

    def test_checker_distinguishes_source_failures_from_local_errors(self):
        for status, local, upstream in (
            (65, None, ValueError("invalid schema")),
            (75, None, HTTPError(fetch.SOURCE_URL, 503, "unavailable", {}, None)),
            (1, None, HTTPError(fetch.SOURCE_URL, 403, "denied", {}, None)),
            (1, ValueError("invalid local archive"), None),
        ):
            with (self.subTest(status=status, local=local, upstream=upstream),
                  patch.object(check, "read_current", return_value=self.previous, side_effect=local),
                  patch.object(check, "read_metadata", side_effect=upstream),
                  patch.object(sys, "argv", ["check_retail_rent_update.py"]),
                  contextlib.redirect_stderr(io.StringIO()),
                  self.assertRaises(SystemExit) as result):
                check.main()
            self.assertEqual(result.exception.code, status)

    def test_preparation_propagates_only_candidate_child_statuses(self):
        for child, candidate, status in ((65, True, 65), (75, True, 75), (2, True, 1), (65, False, 1)):
            with (self.subTest(child=child, candidate=candidate),
                  patch.object(prepare, "run", side_effect=CalledProcessError(child, ["python"])),
                  patch.object(prepare, "prepare", side_effect=lambda args: prepare.script(
                      "extract_retail_rent.py", candidate=candidate,
                  )),
                  patch.object(sys, "argv", ["prepare_retail_rent_update.py", "--patch", "/tmp/update.patch"]),
                  contextlib.redirect_stderr(io.StringIO()),
                  self.assertRaises(SystemExit) as result):
                prepare.main()
            self.assertEqual(result.exception.code, status)

    def test_http_retry_uses_metadata_get(self):
        response = io.BytesIO(b"metadata")
        response.headers = {}
        with (patch.object(fetch, "urlopen", side_effect=[URLError("temporary"), response]) as call,
              patch.object(fetch, "sleep") as sleep):
            self.assertEqual(fetch.get_response(fetch.SOURCE_URL), b"metadata")
        self.assertEqual(call.call_count, 2)
        self.assertEqual(call.call_args.args[0].get_method(), "GET")
        sleep.assert_called_once_with(fetch.RETRY_DELAYS[0])

    def test_retry_after_prevents_an_early_local_retry(self):
        failure = HTTPError(fetch.SOURCE_URL, 429, "unavailable", {"Retry-After": "300"}, None)
        with (patch.object(fetch, "urlopen", side_effect=failure) as call,
              patch.object(fetch, "sleep") as sleep,
              self.assertRaises(HTTPError)):
            fetch.get_response(fetch.SOURCE_URL)
        call.assert_called_once()
        sleep.assert_not_called()


class IngestionTests(unittest.TestCase):
    def test_retraction_requires_review_but_price_corrections_pass(self):
        previous = RetailTable({"27140": "堺市", "13100": "東京都区部"}, {"2000-01": ("500", "***")})
        corrected = RetailTable({"13100": "東京都区部", "27140": "堺市"}, {"2000-01": ("700", "600")})
        fetch.verify_retained_history(previous, corrected)
        for replacement in ("***", "-", "…", ""):
            with self.subTest(replacement=replacement), self.assertRaisesRegex(ValueError, "2000-01 / 27140"):
                fetch.verify_retained_history(previous, RetailTable(previous.areas, {"2000-01": (replacement, "***")}))
        with self.assertRaisesRegex(ValueError, "removed retained months or area codes"):
            fetch.verify_retained_history(previous, RetailTable({"13100": "東京都区部"}, {"2000-01": ("700",)}))

    def test_metadata_only_revision_is_archived_once(self):
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory)
            shutil.copytree(fetch.ROOT, raw, dirs_exist_ok=True)
            previous = fetch.read_current(raw)
            (source,) = previous["sources"]
            body = fetch.read_input(raw, source)
            model = fetch.read_input(raw, previous["model"])
            table = read_table(json.loads(body), fetch.STAT_DATA_ID)
            metadata = {
                "url": fetch.SOURCE_URL, "revision": source["last_month"] + "-20201201T083000JST",
                "published_at": "2020-12-01T08:30:00+09:00", "first_month": source["first_month"],
                "latest_month": source["last_month"], "month_count": source["month_count"],
                "area_codes": sorted(table.areas),
            }
            legacy = {key: value for key, value in previous.items() if key != "source_metadata"}
            self.assertTrue(fetch.revision_changed(legacy, metadata))
            with (patch.object(fetch, "read_metadata", return_value=metadata),
                  patch.object(fetch, "get_response", side_effect=[model, body, model, body])):
                current, status = fetch.update(raw, legacy, metadata["revision"])
                self.assertEqual(status, "archived")
                self.assertEqual(current["sources"], previous["sources"])
                self.assertEqual(current["model"], previous["model"])
                self.assertEqual(current["source_metadata"], metadata)
                self.assertFalse(fetch.revision_changed(current, metadata))
                self.assertEqual(fetch.update(raw, current), (current, "unchanged"))
            with (patch.object(fetch, "read_metadata", return_value=metadata),
                  patch.object(fetch, "get_response") as table_fetch):
                with self.assertRaisesRegex(ValueError, "retry from the check step"):
                    fetch.update(raw, current, "already-superseded")
                table_fetch.assert_not_called()
