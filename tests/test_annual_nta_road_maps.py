"""Exercise discovery, preparation and offline publishing with local inputs."""

from email.message import Message
from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import annual_nta_road_maps as annual
import publish_nta_road_maps as maps
from source_update_errors import LocalUpdateError, ManualReview, RetrySource


def index(latest=8, links=""):
    return ("<title>財産評価基準書｜国税庁</title>"
            f"<h2>令和{latest}年分財産評価基準を見る</h2>{links}").encode("cp932")


def map_page(era_year, pdf="../pdf/40418.pdf", ward="../g33105fr.htm"):
    return (f"<title>令和{era_year}年分 財産評価基準書 40418 - 路線価図｜国税庁</title>"
            f'<a href="{pdf}">路線価図(PDF)のみを表示</a>'
            f'<a href="{ward}">堺市西区 （町丁名索引）</a>').encode("cp932")


def pdf(content):
    return b"%PDF-1.3\n" + content + b"\n%%EOF\r\n"


class Response(io.BytesIO):
    status = 200

    def __init__(self, url, mime, content, **headers):
        super().__init__(content)
        self.url = url
        self.headers = Message()
        self.headers["Content-Type"] = mime
        for key, value in headers.items():
            self.headers[key.replace("_", "-")] = value

    def geturl(self):
        return self.url


class SourceTests(unittest.TestCase):
    def setUp(self):
        temp = Path(self.enterContext(TemporaryDirectory()))
        self.repo = temp / "repo"
        self.stage = temp / "stage"
        self.raw = self.repo / maps.RAW / "manifest.json"
        self.raw.parent.mkdir(parents=True)
        self.output = self.stage / maps.PUBLISHED / "current.json"
        self.old_pdf = pdf(b"A")
        sources = []
        for year in range(2018, 2027):
            content = pdf(str(year).encode()) if year < 2026 else self.old_pdf
            revision = {"pdfBytes": len(content), "pdfSha256": sha256(content).hexdigest()}
            sources.append({**maps.source_entry(year), "revisions": [revision]})
        self.raw.write_bytes(maps.json_bytes({"schemaVersion": 1, "sources": sources}))
        self.routes = {maps.INDEX: ("text/html", index())}
        self.add_sheet(2026, self.old_pdf)
        self.requests = []
        self.open = self.enterContext(patch.object(annual, "build_opener")).return_value.open
        self.open.side_effect = self.serve

    def serve(self, request, timeout):
        url = request.full_url
        self.requests.append(url)
        route = self.routes[url]
        if isinstance(route, int):
            headers = Message()
            if route == 302:
                headers["Location"] = "https://example.invalid/other.pdf"
            raise HTTPError(url, route, "status", headers, None)
        return Response(url, *route)

    def add_sheet(self, year, content):
        entry = maps.source_entry(year)
        self.routes[entry["mapUrl"]] = ("text/html", map_page(year - 2018))
        self.routes[entry["pdfUrl"]] = ("application/pdf", content)
        return entry["mapUrl"], entry["pdfUrl"]

    def publish_next(self):
        self.routes[maps.INDEX] = ("text/html", index(9, '<a href="main_r08/index.htm">令和８年分</a>'))
        return self.add_sheet(2027, pdf(b"C"))

    def test_latest_index_and_one_sheet_when_next_year_unannounced(self):
        latest = maps.source_entry(2026)
        self.assertIsNone(annual.check(self.repo))
        self.assertEqual(self.requests, [maps.INDEX, latest["mapUrl"], latest["pdfUrl"]])
        self.assertFalse((self.repo / maps.PUBLISHED).exists())

    def test_new_year_and_same_size_pdf_replacement_are_staged_together(self):
        original = self.raw.read_bytes()
        old_url, old_pdf = self.add_sheet(2026, pdf(b"B"))
        new_url, new_pdf = self.publish_next()
        candidate = annual.check(self.repo)
        self.assertEqual(self.requests, [maps.INDEX, old_url, old_pdf, new_url, new_pdf])
        self.assertEqual(candidate["through"], 2027)
        self.assertEqual(candidate["retainedManifestSha256"], sha256(original).hexdigest())
        self.assertEqual([(row["year"], row["kind"], row["revision"]) for row in candidate["changes"]],
                         [(2026, "replacement", 2), (2027, "new-year", 1)])
        self.assertEqual(candidate["changes"][1]["mapUrl"], new_url)
        annual.prepare(self.repo, self.stage, json.loads(json.dumps(candidate)))
        retained = self.stage / maps.RAW / "manifest.json"
        self.assertEqual(self.raw.read_bytes(), original)
        changes = json.loads(retained.read_bytes())["sources"]
        self.assertEqual(changes[-2]["revisions"], [
            {"pdfBytes": len(self.old_pdf), "pdfSha256": sha256(self.old_pdf).hexdigest()},
            {"pdfBytes": len(self.old_pdf), "pdfSha256": sha256(pdf(b"B")).hexdigest()},
        ])
        self.assertEqual(self.output.read_bytes(), maps.json_bytes(maps.build_release(retained)))
        self.assertEqual({path for path in self.stage.rglob("*") if path.is_file()}, {retained, self.output})
        self.assertIsNone(annual.check(self.stage))

    def test_unchanged_edition_replaces_pdf_and_can_return_to_earlier_revision(self):
        self.add_sheet(2026, pdf(b"B"))
        candidate = annual.check(self.repo)
        self.assertEqual(candidate["through"], 2026)
        self.assertEqual(candidate["changes"][0]["kind"], "replacement")
        annual.prepare(self.repo, self.stage, candidate)
        self.assertIsNone(annual.check(self.stage))
        self.add_sheet(2026, self.old_pdf)
        candidate = annual.check(self.stage)
        self.assertEqual(candidate["changes"][0]["revision"], 3)

    def test_prepare_rechecks_the_source_and_refuses_stale_candidates(self):
        _, new_pdf = self.publish_next()
        candidate = annual.check(self.repo)
        self.routes[new_pdf] = ("application/pdf", pdf(b"D"))
        with self.assertRaises(RetrySource):
            annual.prepare(self.repo, self.stage, candidate)
        self.assertFalse(self.stage.exists())

    def test_different_edition_pdf_retries_until_correct_pdf_is_available(self):
        _, new_pdf = self.publish_next()
        valid = self.routes[new_pdf]
        candidate = annual.check(self.repo)
        self.routes[new_pdf] = ("application/pdf", self.old_pdf)
        with self.assertRaisesRegex(RetrySource, "2027.*2026"):
            annual.check(self.repo)
        with self.assertRaisesRegex(RetrySource, "2027.*2026"):
            annual.prepare(self.repo, self.stage, candidate)
        self.assertFalse(self.stage.exists())
        self.routes[new_pdf] = valid
        self.assertEqual(annual.check(self.repo), candidate)

    def test_published_latest_sheet_cannot_be_replaced_by_an_older_edition(self):
        self.add_sheet(2026, pdf(b"2025"))
        with self.assertRaisesRegex(RetrySource, "2026.*2025"):
            annual.check(self.repo)

    def test_pending_new_release_vs_missing_published_sheet(self):
        for url in self.publish_next():
            with self.subTest(url=url):
                live = self.routes[url]
                self.routes[url] = 404
                with self.assertRaises(RetrySource):
                    annual.check(self.repo)
                self.routes[url] = live
        self.routes[maps.source_entry(2026)["mapUrl"]] = 404
        with self.assertRaises(ManualReview):
            annual.check(self.repo)

    def test_refusal_never_becomes_no_change_or_a_permanent_revision_hold(self):
        original = self.raw.read_bytes()
        page_url, pdf_url = self.publish_next()
        candidate = annual.check(self.repo)
        for url in (maps.INDEX, page_url, pdf_url):
            with self.subTest(url=url):
                response = self.routes[url]
                self.routes[url] = 403
                self.requests.clear()
                with self.assertRaises(annual.AccessDenied) as error:
                    annual.check(self.repo)
                self.assertEqual(error.exception.exit_status, 77)
                self.assertEqual(self.requests[-1], url)
                with self.assertRaises(annual.AccessDenied):
                    annual.prepare(self.repo, self.stage, candidate)
                self.assertFalse(self.stage.exists())
                self.assertEqual(original, self.raw.read_bytes())
                self.routes[url] = response
        annual.prepare(self.repo, self.stage, candidate)
        self.assertEqual(json.loads(self.output.read_bytes())["through"], 2027)

    def test_wrong_or_missing_index_year_link(self):
        for link in ('<a href="https://example.invalid/main_r08/index.htm">令和８年分</a>',
                     '<a href="main_r07/index.htm">令和８年分</a>', ''):
            with self.subTest(link=link):
                self.routes[maps.INDEX] = ("text/html", index(9, link))
                self.requests.clear()
                with self.assertRaises(ManualReview):
                    annual.check(self.repo)
                self.assertEqual(self.requests, [maps.INDEX])

    def test_wrong_map_edition_ward_or_pdf_link_stops_before_pdf(self):
        map_url = maps.source_entry(2026)["mapUrl"]
        for content in (map_page(7), map_page(8, ward="../g33104fr.htm"),
                        map_page(8, pdf="../pdf/40419.pdf"), map_page(8, pdf="https://example.invalid/40418.pdf")):
            with self.subTest(content=content):
                self.routes[map_url] = ("text/html", content)
                self.requests.clear()
                with self.assertRaises(ManualReview):
                    annual.check(self.repo)
                self.assertEqual(self.requests, [maps.INDEX, map_url])

    def test_wrong_pdf_type_malformed_pdf_or_oversized_body(self):
        pdf_url = maps.source_entry(2026)["pdfUrl"]
        for route in (("text/html", self.old_pdf), ("application/pdf", b"%PDF-1.3\ntruncated"),
                      ("application/pdf", b"A" * (maps.MAX_PDF_BYTES + 1))):
            with self.subTest(mime=route[0], size=len(route[1])):
                self.routes[pdf_url] = route
                with self.assertRaises(ManualReview):
                    annual.check(self.repo)

    def test_download_rejects_unapproved_urls_redirects_and_bad_lengths(self):
        pdf_url = maps.source_entry(2026)["pdfUrl"]
        opener = annual.build_opener.return_value
        for url in (f"{pdf_url}?other=1", "https://example.invalid/40418.pdf", "http://www.rosenka.nta.go.jp/index.htm"):
            with self.subTest(url=url), self.assertRaises(ManualReview):
                annual.download(opener, url)
        self.assertEqual(self.requests, [])
        self.assertIsNone(annual.NoRedirect().redirect_request(None, None, 302, "Found", {}, pdf_url))
        self.routes[pdf_url] = 302
        with self.assertRaises(ManualReview):
            annual.download(opener, pdf_url)
        self.routes[pdf_url] = 503
        with self.assertRaises(RetrySource):
            annual.download(opener, pdf_url)
        with patch.object(opener, "open", return_value=Response(pdf_url, "application/pdf", self.old_pdf,
                                                               Content_Length=str(maps.MAX_PDF_BYTES + 1))):
            with self.assertRaises(ManualReview):
                annual.download(opener, pdf_url)
        with patch.object(opener, "open", return_value=Response(pdf_url, "application/pdf", self.old_pdf,
                                                               Content_Length=str(len(self.old_pdf) + 1))):
            with self.assertRaises(RetrySource):
                annual.download(opener, pdf_url)

    def test_invalid_retained_manifest_cannot_provide_fetch_urls(self):
        manifest = json.loads(self.raw.read_bytes())
        manifest["sources"][-1]["pdfUrl"] = "https://example.invalid/40418.pdf"
        self.raw.write_bytes(maps.json_bytes(manifest))
        with self.assertRaises(LocalUpdateError):
            annual.check(self.repo)
        self.assertEqual(self.requests, [])

    def test_invalid_retained_manifest_cannot_publish_a_pdf_under_two_years(self):
        manifest = json.loads(self.raw.read_bytes())
        manifest["sources"][-1]["revisions"] = manifest["sources"][-2]["revisions"]
        self.raw.write_bytes(maps.json_bytes(manifest))
        with self.assertRaisesRegex(ValueError, "different edition year"):
            maps.build_release(self.raw)


class PublisherTests(unittest.TestCase):
    def test_cli_rebuilds_public_current(self):
        with TemporaryDirectory() as temp:
            subprocess.run([sys.executable, str(REPO / "scripts/publish_nta_road_maps.py"), "--output", temp],
                           check=True)
            self.assertEqual((Path(temp) / "current.json").read_bytes(),
                             (REPO / maps.PUBLISHED / "current.json").read_bytes())


if __name__ == "__main__":
    unittest.main()
