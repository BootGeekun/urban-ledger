import gzip
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fetch_appraisal_roads as fetch
import publish_appraisal_roads as app
from source_update_errors import LocalUpdateError, ManualReview, PublicationPending, RetrySource, retry_hint


def site(**changes):
    record = app.Record("27144", "000", "018", "堺西", "鳳南町２丁１０１番１４", "", "150",
                        "西", "市道", "5.5", "第一種中高層住居専用地域", "2025", "135000", "0", "")
    return record._replace(**changes)


def listed(row):
    return app.road_observation([row, row], int(row.road_year) + 1, None)[1]


class AppraisalObservations(unittest.TestCase):
    def test_report_year_and_the_matching_public_land_price_are_distinct(self):
        state, value = app.road_observation([site(), site()], 2026, 176000)
        self.assertEqual(state, "priced")
        self.assertEqual(value, {"year": 2025, "reportYear": 2026, "pointNumber": "018",
                                 "roadYenPerM2": 135000, "landYenPerM2": 176000})
        self.assertIsNone(listed(site())["landYenPerM2"])
        with self.assertRaisesRegex(ValueError, "unexpected tax year"):
            app.road_observation([site(), site()], 2025, 176000)

    def test_omissions_multipliers_and_disagreements_are_not_prices(self):
        ratio = site(road_price="0", multiplier="1.1")
        special = site(road_price="0", qualifier="個別")
        for a, b, expected in (
            (ratio, ratio, "multiplier"), (special, special, "unlisted"),
            (ratio, ratio._replace(multiplier="1.3"), "conflict"),
            (ratio, special, "conflict"), (site(), site(road_price="125000"), "conflict"),
            (site(), site(direction="東"), "conflict"), (site(), site(road_year="0"), "conflict"),
            (site(road_price="0", road_year="0"), site(road_price="0", road_year="0"), "unlisted"),
            (site(multiplier="1.2"), site(multiplier="1.2"), "conflict"),
        ):
            with self.subTest(reason=expected):
                self.assertEqual(app.road_observation([a, b], 2026, 176000), (expected, None))

    def test_only_explicit_matching_predecessors_can_extend_a_series(self):
        old = site(number="201", road_year="2024", road_price="130000")
        for new, previous, same in (
            (site(), old.point, True),
            (site(), None, False),
            (site(area="27142"), old.point, False),
            (site(use="005"), old.point, False),
            (site(width_m="4.5"), old.point, False),
            (site(parcel="鳳南町２丁１０２番１４"), old.point, False),
            (site(road_year="2026"), old.point, False),
            (site(number="201", zone="商業地域"), old.point, False),
        ):
            with self.subTest(site=new, previous=previous):
                area = []
                prior = app.append_price(area, old, listed(old), None, {})
                current = app.append_price(area, new, listed(new), previous, {old.point: prior})
                self.assertEqual(len(area), 1 if same else 2)
                self.assertEqual(current["pointNumber"], new.number)
                self.assertEqual(prior["annual"][0]["pointNumber"], "201")

    def test_selector_keeps_only_fields_needed_to_match_the_site(self):
        original = {
            "価格時点": "2026", fetch.CITY + "県コード": "27", fetch.CITY + "市区町村コード": "144",
            "標準地番号 用途区分": "住宅地", "標準地番号 連番": "18", "標準地番号 地域名": "堺西",
            fetch.LOCATION + "所在地番": site().parcel, fetch.LOCATION + "仮換地番号": "",
            "標準地 地積 地積": "150", fetch.ROAD + "方位": "西", fetch.ROAD + "道路種別": "市道",
            fetch.ROAD + "道路幅員": "5.5", "標準地 法令上の規制等 用途地域": site().zone,
            "路線価 年": "2025", "路線価 相続税路線価": "135000", "路線価 倍率": "0", "路線価 倍率種別": "",
            "非採用の自由記述": "必ず除外する文字列",
        }
        self.assertEqual(fetch.extract(original, 2026, "27", "000"), site())
        for edits in ({"価格時点": "2025"}, {"路線価 年": "2026"}, {"路線価 相続税路線価": "-1"},
                      {"標準地番号 用途区分": "商業地"}, {fetch.CITY + "県コード": "13"}):
            with self.assertRaises(ValueError):
                fetch.extract({**original, **edits}, 2026, "27", "000")
        with TemporaryDirectory() as folder:
            root = Path(folder)
            data = json.dumps({"status": "OK", "data": [original, original]}).encode()
            (root / "27-2026-00.json.gz").write_bytes(gzip.compress(data))
            expected = {site().point: (site().point, 176000)}
            entry = fetch.retain_prefecture(2026, "27", expected, root, False, root)
            path = root / "27.json.gz"
            self.assertEqual(json.loads(gzip.decompress(path.read_bytes())), [list(site())] * 2)
            self.assertEqual(entry["requests"]["00"]["responseSha256"], sha256(data).hexdigest())
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                app.read_extract(path, {**entry, "sha256": "a" * 64}, "27", 2026, expected)
            with self.assertRaisesRegex(ValueError, "two reports"):
                app.read_extract(path, entry, "27", 2026, {})
            entry["requests"]["00"]["reportCount"] = 1
            with self.assertRaisesRegex(ValueError, "source metadata"):
                app.read_extract(path, entry, "27", 2026, expected)

    def test_capture_requires_credentials_and_limits_inflated_bytes(self):
        with self.assertRaisesRegex(ValueError, "REINFOLIB_API_KEY"):
            fetch.download(Path("unused"), 2026, "27", "00", "")
        with self.assertRaisesRegex(ValueError, "^A valid REINFOLIB_API_KEY is required for retrieval$"):
            fetch.download(Path("unused"), 2026, "27", "00", "invalid\nvalue")
        with self.assertRaisesRegex(ValueError, "XCT001 moved"):
            fetch.NoRedirect().redirect_request(None, None, 307, "", {}, "https://example.org/")
        with patch.object(fetch, "MAX_RESPONSE_BYTES", 8):
            with self.assertRaisesRegex(ValueError, "too large"):
                fetch.read_response(BytesIO(gzip.compress(b"123456789")))

    def test_access_log_excludes_request_secrets_and_error_bodies(self):
        with TemporaryDirectory() as folder:
            cache = Path(folder)
            target = cache / "27-2026-00.json.gz"
            error = HTTPError("unused", 503, "sensitive error", {}, None)
            with patch.object(fetch, "build_opener") as opener:
                opener.return_value.open.side_effect = error
                with self.assertRaisesRegex(RetrySource, "temporary HTTP 503") as failed:
                    fetch.download(target, 2026, "27", "00", "private-key")
                self.assertIsNone(failed.exception.__cause__)
                self.assertNotIn("sensitive error", str(failed.exception))
                self.assertFalse(target.exists())
                opener.return_value.open.side_effect = None
                response = opener.return_value.open.return_value.__enter__.return_value
                response.status = 200
                response.headers = {}
                response.geturl.return_value = fetch.API + "?year=2026&area=27&division=00"
                response.read.return_value = b'{"status":"OK","data":[{}]}'
                fetch.download(target, 2026, "27", "00", "private-key")
                self.assertEqual(gzip.decompress(target.read_bytes()), response.read.return_value)
            lines = (cache / "XCT001-requests.jsonl").read_text()
            self.assertNotIn("private-key", lines)
            self.assertNotIn("sensitive error", lines)
            self.assertNotIn("data", lines)
            self.assertEqual([json.loads(line)["status"] for line in lines.splitlines()], [503, 200])

    def test_retrieval_classifies_pending_unauthorized_and_transport_responses(self):
        with TemporaryDirectory() as folder, patch.object(fetch, "build_opener") as opener:
            target = Path(folder) / "27-2026-00.json.gz"
            for error, expected, message in (
                (HTTPError("unused", 404, "private-key", {}, None), PublicationPending, "reports are unavailable"),
                (HTTPError("unused", 401, "private-key", {}, None), LocalUpdateError, "verify API access"),
                (HTTPError("unused", 403, "private-key", {}, None), LocalUpdateError, "verify API access"),
                (HTTPError("unused", 429, "private-key", {"Retry-After": "60"}, None), RetrySource, "temporary HTTP 429"),
                (URLError("private-key"), RetrySource, "temporary communication failure"),
            ):
                with self.subTest(error=type(error).__name__, message=message):
                    opener.return_value.open.side_effect = error
                    with self.assertRaisesRegex(expected, message) as failed:
                        fetch.download(target, 2026, "27", "00", "private-key")
                    self.assertNotIn("private-key", str(failed.exception))
                    self.assertFalse(target.exists())
                    if isinstance(error, HTTPError) and error.code == 429:
                        self.assertEqual(retry_hint(failed.exception)["http_status"], 429)
                        self.assertGreater(retry_hint(failed.exception)["not_before"], 0)
                    elif isinstance(error, HTTPError):
                        self.assertIsNone(retry_hint(failed.exception))
            opener.return_value.open.side_effect = None
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 200
            response.headers = {}
            response.geturl.return_value = fetch.API + "?year=2026&area=27&division=00"
            for body in (b'{"status":"OK","reports":[]}', b'{"status":"OK","data":[{"x":"private-key"}]}'):
                response.read.return_value = body
                with self.assertRaisesRegex(ManualReview, "unexpected response format") as failed:
                    fetch.download(target, 2026, "27", "00", "private-key")
                self.assertNotIn("private-key", str(failed.exception))
                self.assertFalse(target.exists())
            self.assertNotIn("private-key", (target.parent / "XCT001-requests.jsonl").read_text())

    def test_a_new_edition_extends_history_without_dropping_old_years(self):
        with TemporaryDirectory() as folder:
            archive = Path(folder)
            for year in range(2022, 2028):
                (archive / str(year)).mkdir()
            self.assertEqual(app.report_years(archive), list(range(2022, 2028)))
            (archive / "2023").rmdir()
            with self.assertRaisesRegex(ValueError, "without gaps"):
                app.report_years(archive)


class AppraisalRelease(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index, cls.payloads = app.build_release()

    def test_nationwide_rebuild_and_internal_counts(self):
        app.verify_flat(app.DATA / "published" / app.DATASET, self.index, self.payloads)
        self.assertEqual(self.index["years"][:5], [2021, 2022, 2023, 2024, 2025])
        self.assertEqual(self.index["reportYears"][:5], [2022, 2023, 2024, 2025, 2026])
        self.assertEqual({area[:2] for area in self.payloads}, app.PREFECTURES)
        self.assertIn("L01-v3_1.html", self.index["yearlyVerification"][0]["landSource"])
        self.assertEqual(self.index["yearlyVerification"][0]["priced"], 19083)
        by_year = {record["reportYear"]: 0 for record in self.index["yearlyVerification"]}
        for raw in self.payloads.values():
            area = json.loads(raw)
            unique = set()
            for row in area["sites"]:
                for price in row["annual"]:
                    key = row["useCode"], price["pointNumber"], price["reportYear"]
                    self.assertNotIn(key, unique)
                    unique.add(key)
                    self.assertGreater(price["roadYenPerM2"], 0)
            for counts in area["coverage"]:
                year = counts["reportYear"]
                self.assertEqual(counts["priced"], sum(k[2] == year for k in unique))
                self.assertEqual(counts["siteCount"], sum(counts[k] for k in ("priced", "multiplier", "unlisted", "conflict")))
                by_year[year] += counts["priced"]
        self.assertEqual(by_year, {r["reportYear"]: r["priced"] for r in self.index["yearlyVerification"]})

    def test_otori_residential_and_renumbered_commercial_sites(self):
        sites = {s["address"]: s["annual"][:5] for s in json.loads(self.payloads["27144"])["sites"]
                 if s["annual"][0]["year"] == 2021}
        home = sites["鳳南町2丁101番14"]
        self.assertEqual([r["roadYenPerM2"] for r in home], [115000, 120000, 125000, 130000, 135000])
        self.assertEqual([r["landYenPerM2"] for r in home], [153000, 157000, 162000, 168000, 176000])
        business = sites["鳳東町1丁7番30"]
        self.assertEqual([r["pointNumber"] for r in business], ["201", "201", "201", "003", "003"])
        self.assertEqual([r["roadYenPerM2"] for r in business], [250000, 255000, 260000, 280000, 300000])
