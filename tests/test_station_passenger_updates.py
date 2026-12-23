import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_station_passengers_update as observer
from check_land_prices_update import OfficialPage
import prepare_station_passengers_update as preparation
from publish_retail_rent import json_bytes
from source_update_errors import ManualReview, RetrySource
from source_update_pr import UpdateError, validate_paths


def row(*cells):
    return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"


def detail(year, *, terms="オープンデータ（CC_BY_4.0）", zip_url=None, specification=observer.SPECIFICATION):
    filename = f"{observer.stem(year)}_GML.zip"
    headings = ("重複コード", "データ有無コード", "備考", "乗降客数")
    offset = 6 + 4 * (year - 2011)
    fields = "".join(row(f"{label}{year} （S12_{offset + i:03d}）", "") for i, label in enumerate(headings))
    return OfficialPage(row("このデータの使用許諾条件", terms)
                        + row("全国", "世界測地系", f"{year}年", "1.00MB", filename)
                        + f'<a href="{zip_url or observer.archive_url(year)}">ZIP</a>'
                        + f'<a href="{specification}">仕様</a><a href="{observer.TERMS}">利用条件</a>'
                        + fields)


class StationObservationTests(unittest.TestCase):
    def setUp(self):
        from datetime import datetime
        self.enterContext(patch("release_calendar.datetime")).now.return_value = datetime(2030, 5, 16)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.raw = Path(temp.name)
        self.observed = json.loads((observer.RAW / observer.OBSERVATION).read_bytes())
        self.active = json.loads((observer.RAW / "manifest.json").read_bytes())
        self.latest = self.active["years"][-1]
        (self.raw / "manifest.json").write_bytes(json_bytes(self.active))
        (self.raw / observer.OBSERVATION).write_bytes(json_bytes(self.observed))
        self.headers = {observer.archive_url(r["year"]): {k: r[k] for k in ("etag", "last_modified", "size_bytes")}
                        for r in self.observed["archives"]}
        self.news = "".join(row(r["releasedOn"].replace("-", "/"), f"駅別乗降客数データ（{r['year']}年度）の提供を開始しました。")
                            for r in self.observed["archives"])
        self.errata = row("2026.01.01", "その他", "other.zip", "修正")
        self.catalogs = {observer.catalog_url(self.latest): detail(self.latest)}
        self.requests = []

    def observe(self):
        def fetch(url):
            self.requests.append(("GET", url))
            if url == observer.NEWS:
                return OfficialPage(self.news)
            if url == observer.CORRECTIONS:
                return OfficialPage(self.errata)
            return self.catalogs[url]

        def probe(url):
            self.requests.append(("HEAD", url))
            return self.headers[url]

        return observer.check(self.raw, fetch=fetch, head=probe)

    def add_next_year(self):
        next_year = self.latest + 1
        self.news += row(f"{next_year + 1}/05/15", f"駅別乗降客数データ（{next_year}年度）の提供を開始しました。")
        self.headers[observer.archive_url(next_year)] = {**self.headers[observer.archive_url(self.latest)], "etag": '"new"'}
        self.catalogs[observer.catalog_url(next_year)] = detail(next_year)
        return next_year

    def test_unchanged_is_stable_and_cannot_download_an_archive(self):
        first = self.observe()
        second = self.observe()
        self.assertEqual(first, second)
        self.assertFalse(first["changed"])
        self.assertEqual(set(url for action, url in self.requests if action == "GET"),
                         {observer.NEWS, observer.CORRECTIONS, observer.catalog_url(self.latest)})
        self.assertEqual(set(url for action, url in self.requests if action == "HEAD"), set(self.headers))
        self.assertEqual(first["observed"], self.observed["archives"])

    def test_expired_news_rows_keep_the_pinned_dates_and_all_header_probes(self):
        latest = self.observed["archives"][-1]
        self.news = row(latest["releasedOn"].replace("-", "/"),
                        f"駅別乗降客数データ（{self.latest}年度）の提供を開始しました。")
        plan = self.observe()
        self.assertFalse(plan["changed"])
        self.assertEqual(plan["observed"], self.observed["archives"])
        self.assertEqual({url for action, url in self.requests if action == "HEAD"}, set(self.headers))

    def test_only_new_year_announced_still_tracks_header_and_erratum_for_earlier_editions(self):
        self.news = ""
        next_year = self.add_next_year()
        older = self.latest - 1
        self.errata += row(f"{next_year + 1}.05.16", f"{older}年度 駅別乗降客数",
                           f"{observer.stem(older)}_NumberOfPassengers.xml", "駅名を修正")
        self.headers[observer.archive_url(self.latest)]["etag"] = '"corrected"'
        plan = self.observe()
        self.assertEqual([(record["year"], record["action"]) for record in plan["candidates"]],
                         [(older, "observe"), (self.latest, "download"), (next_year, "download")])
        self.assertEqual([record["releasedOn"] for record in plan["observed"][:-1]],
                         [record["releasedOn"] for record in self.observed["archives"]])
        self.assertTrue(any(notice["description"] == "駅名を修正" for notice in plan["candidates"][0]["notices"]))
        self.assertEqual({url for action, url in self.requests if action == "HEAD"}, set(self.headers))

    def test_missing_all_s12_announcements_or_jumping_over_a_year_still_requires_review(self):
        skipped = self.latest + 2
        for html, expected in (
            (row("2026/05/15", "ほかのデータの提供を開始しました。"), "No recent station-passenger releases"),
            (row(f"{skipped + 1}/05/15", f"駅別乗降客数データ（{skipped}年度）の提供を開始しました。"),
             "S12 timeline requires review"),
        ):
            with self.subTest(expected=expected), self.assertRaisesRegex(ManualReview, expected):
                self.news = html
                self.observe()
        self.assertFalse(any(action == "HEAD" for action, _ in self.requests))

    def test_an_xml_correction_for_an_older_edition_is_a_review_candidate_even_with_identical_headers(self):
        year = self.latest - 1
        self.errata += row("2027.01.16", f"{year}年度 駅別乗降客数", f"{observer.stem(year)}_NumberOfPassengers.xml", "駅名を修正")
        plan = self.observe()
        [changed] = plan["candidates"]
        self.assertEqual((changed["year"], changed["action"]), (year, "observe"))
        self.assertTrue(any(notice["publishedOn"] == "2027-01-16" for notice in changed["notices"]))
        with TemporaryDirectory() as temp, patch.object(preparation, "download") as download:
            repo = Path(temp)
            root = repo / preparation.STATION_RAW
            root.mkdir(parents=True)
            for name in ("manifest.json", observer.OBSERVATION):
                (root / name).write_bytes((self.raw / name).read_bytes())
            with patch.object(preparation, "REPO", repo):
                changed_paths = preparation.prepare(plan, repo / "stage")
            self.assertEqual(changed_paths, [preparation.STATION_RAW / observer.OBSERVATION])
            download.assert_not_called()
            (self.raw / observer.OBSERVATION).write_bytes((repo / "stage" / changed_paths[0]).read_bytes())
        self.assertFalse(self.observe()["changed"])

    def test_future_publication_or_erratum_waits_before_reading_archive_headers(self):
        year = self.latest + 1
        news = row("2030/05/17", f"駅別乗降客数データ（{year}年度）の提供を開始しました。")
        correction = row("2030.05.17", f"{self.latest}年度 駅別乗降客数",
                         f"{observer.stem(self.latest)}_GML.zip", "駅名を修正")
        for name, html in (("news", news), ("errata", correction)):
            with self.subTest(name=name), patch.object(self, name, getattr(self, name) + html):
                with self.assertRaisesRegex(RetrySource, "future publication date"):
                    self.observe()
                self.assertFalse(any(action == "HEAD" for action, _ in self.requests))

    def test_current_header_correction_and_next_fiscal_year_stay_distinct(self):
        next_year = self.add_next_year()
        self.headers[observer.archive_url(self.latest)]["etag"] = '"corrected"'
        candidates = self.observe()["candidates"]
        self.assertEqual([(r["year"], r["action"], r["etag"]) for r in candidates],
                         [(self.latest, "download", '"corrected"'), (next_year, "download", '"new"')])

    def test_changed_url_schema_or_license_stops_before_collection(self):
        next_year = self.add_next_year()
        for overrides in ({"zip_url": "https://example.invalid/source.zip"},
                          {"terms": "転載不可"}, {"specification": observer.SPECIFICATION.replace("v3_3", "v4_0")}):
            with self.subTest(overrides=overrides), self.assertRaisesRegex(ManualReview, "CC BY 4.0"):
                self.catalogs[observer.catalog_url(next_year)] = detail(next_year, **overrides)
                self.observe()

    def test_real_pinned_archive_validates_schema_coverage_and_provenance(self):
        candidate = self.observed["archives"][-1]
        checked, features = preparation.inspect_archive(observer.RAW / self.active["archive"], candidate, self.active)
        self.assertEqual(checked, self.active)
        self.assertEqual(len(features), self.active["archiveCoverage"]["featureCount"])

    def test_patch_scope_accepts_all_s12_outputs_and_keeps_other_sources_out(self):
        paths = (b"data/raw/station-passengers/source-observation.json\0"
                 b"data/published/station-passengers/areas/27144.json\0"
                 b"data/published/land-station-context/areas/01202.json\0"
                 b"data/published/station-directory/current.json\0"
                 b"data/published/station-directory/index.json\0"
                 b"data/published/station-directory/shards/0001.json\0")
        entries = [b":100644 100644 abc def M\0" + path + b"\0" for path in paths.rstrip(b"\0").split(b"\0")]
        with patch("source_update_pr.git", return_value=b"".join(entries)):
            self.assertEqual(len(validate_paths("station-passengers", "base", "tree")), 6)
            with self.assertRaises(UpdateError):
                validate_paths("land-prices", "base", "tree")
        invalid = b":100644 100644 abc def M\0data/published/land-station-context/other.json\0"
        with patch("source_update_pr.git", return_value=invalid), self.assertRaises(UpdateError):
            validate_paths("station-passengers", "base", "tree")

    def test_s12_can_remove_only_a_station_directory_shard(self):
        deleted = b":100644 000000 abc def D\0data/published/station-directory/"
        with patch("source_update_pr.git", return_value=deleted + b"shards/0001.json\0"):
            self.assertEqual(len(validate_paths("station-passengers", "base", "tree")), 1)
        for path in (b"current.json", b"index.json", b"shards/001.json"):
            with patch("source_update_pr.git", return_value=deleted + path + b"\0"), self.assertRaises(UpdateError):
                validate_paths("station-passengers", "base", "tree")


if __name__ == "__main__":
    unittest.main()
