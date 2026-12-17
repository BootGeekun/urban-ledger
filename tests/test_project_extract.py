from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import gzip
from hashlib import sha256
from io import BytesIO, StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from insights import project_extract as extract
from insights.project_sales import summarize_sales
from insights.project_tables import _packet


CODE = "12345"
KEY = "fixture-secret"
MARKER = "fictional-individual-property"
STAMP = datetime(2026, 12, 17, 21, 0, tzinfo=timezone.utc)


class Response(BytesIO):
    def __init__(self, url, data, *, status=200, encoding="identity"):
        super().__init__(data)
        self.url = url
        self.status = status
        self.headers = {"Content-Length": str(len(data)), "Content-Encoding": encoding}

    def geturl(self):
        return self.url


class ProjectExtractTest(unittest.TestCase):
    def setUp(self):
        self.out = Path(self.enterContext(TemporaryDirectory())) / "private-extracts"
        self.opener = Mock()
        self.builder = self.enterContext(patch.object(extract, "build_opener", return_value=self.opener))
        self.environment = self.enterContext(patch.object(extract, "getenv", return_value=KEY))
        self.pause = self.enterContext(patch.object(extract, "sleep"))
        self.enterContext(patch.object(extract, "datetime", Mock(now=lambda tz: STAMP.astimezone(tz))))
        self.raw_by_year = {}

    def args(self, *districts):
        args = ["--code", CODE, "--end-year", "2026", "--out", str(self.out)]
        for district in districts or ("試験町",):
            args += ["--district", district]
        return args

    def response(self, request, *, timeout):
        url = urlsplit(request.full_url)
        query = parse_qs(url.query)
        year = int(query["year"][0])
        self.assertEqual(request.get_header("Ocp-apim-subscription-key"), KEY)
        self.assertEqual((url.scheme, url.hostname, url.path),
                         ("https", "www.reinfolib.mlit.go.jp", "/ex-api/external/XIT001"))
        self.assertEqual(query, {"year": [str(year)], "priceClassification": ["02"], "city": [CODE]})
        self.assertEqual(timeout, 30)
        quarters = range(1, 4) if year == STAMP.year else range(1, 5)
        data = [{"MunicipalityCode": CODE, "PriceCategory": "成約価格情報", "Type": "中古マンション等",
                 "Period": f"{year}年第{quarter}四半期", "DistrictName": district, "Area": "50",
                 "TradePrice": "35000000", "ExampleRecord": MARKER}
                for quarter in quarters for district in ("試験町", "試験町東") for _ in range(5)]
        body = json.dumps({"status": "OK", "data": data}, ensure_ascii=False).encode()
        self.raw_by_year[year] = body
        return Response(request.full_url, gzip.compress(body), encoding="gzip")

    def test_five_requests_share_receipts_and_write_packet_pins_the_reader_can_use(self):
        self.opener.open.side_effect = self.response
        stdout = StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(extract.main(self.args("試験町", "試験町東")), 0)
        self.assertEqual(self.opener.open.call_count, 5)
        self.assertEqual(list(self.raw_by_year), list(range(2022, 2027)))
        self.assertEqual([call.args for call in self.pause.call_args_list], [(1,)] * 4)
        self.environment.assert_called_once_with("REINFOLIB_API_KEY", "")
        self.assertIsNone(self.builder.call_args.args[1].redirect_request(None, None, 302, "", {}, "https://example.test"))
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o700)
        self.assertEqual({file.name for file in self.out.iterdir()}, {"12345-0.packet", "12345-1.packet", "references.json"})
        refs = json.loads((self.out / "references.json").read_bytes())
        receipt_sets = []
        for spec in refs:
            packet = self.out / spec["path"]
            body = packet.read_bytes()
            self.assertEqual(spec["sha256"], sha256(body).hexdigest())
            self.assertNotIn(MARKER.encode(), body)
            self.assertNotIn(KEY.encode(), body)
            self.assertEqual(packet.stat().st_mode & 0o777, 0o600)
            trace = {}
            indexed = _packet(spec, self.out, CODE, "試験市", STAMP + timedelta(seconds=1), trace)
            self.assertEqual(list(indexed), list(range(2022, 2027)))
            self.assertEqual(indexed[2026]["half"]["district"]["median"], 70.0)
            self.assertIsNone(indexed[2026]["annual"]["district"]["median"])
            receipts = trace["mlit-xit001"]["receipts"]
            self.assertEqual([r["hash"] for r in receipts], [sha256(raw).hexdigest() for raw in self.raw_by_year.values()])
            receipt_sets.append(receipts)
        self.assertEqual(*receipt_sets)
        self.assertNotIn(KEY, stdout.getvalue())

    def test_http_errors_stop_without_retrying_or_leaving_partials(self):
        for status in (302, 401, 429, 503):
            with self.subTest(status=status):
                self.opener.open.reset_mock()
                error = HTTPError("https://example.test", status, KEY, {"Location": f"https://example.test/{KEY}"},
                                  BytesIO(MARKER.encode()))
                self.opener.open.side_effect = [self.response(MockRequest(2022), timeout=30), error]
                stderr = StringIO()
                with redirect_stderr(stderr), self.assertRaises(SystemExit):
                    extract.main(self.args())
                self.assertEqual(self.opener.open.call_count, 2)
                self.assertFalse(self.out.exists())
                self.assertEqual(list(self.out.parent.iterdir()), [])
                self.assertIn(f"HTTP {status}", stderr.getvalue())
                self.assertNotIn(KEY, stderr.getvalue())
                self.assertNotIn(MARKER, stderr.getvalue())

    def test_bounds_wire_and_expanded_responses_and_checks_response_url(self):
        with patch.multiple(extract, WIRE_LIMIT=128, BODY_LIMIT=256):
            for response in (
                Response("https://example.test", b"x" * 129),
                Response("https://example.test", gzip.compress(b"x" * 4096), encoding="gzip"),
                Response("https://different.test", b"{}"),
                Response("https://example.test", b"{}", encoding="deflate"),
                Response("https://example.test", b"\x1f\x8b"),
            ):
                with self.subTest(response=response), self.assertRaises((ValueError, EOFError)):
                    extract._body(response, "https://example.test")

    def test_unexpected_municipality_in_a_later_response_leaves_no_extract(self):
        def response(request, *, timeout):
            if "year=2026&" in request.full_url:
                body = {"status": "OK", "data": [{"MunicipalityCode": "12346", "unexpected": KEY}]}
                return Response(request.full_url, json.dumps(body).encode())
            return self.response(request, timeout=timeout)

        self.opener.open.side_effect = response
        with redirect_stderr(StringIO()) as stderr, self.assertRaises(SystemExit):
            extract.main(self.args())
        self.assertEqual(self.opener.open.call_count, 5)
        self.assertEqual(list(self.out.parent.iterdir()), [])
        self.assertNotIn(KEY, stderr.getvalue())

    def test_extract_rejects_an_open_quarter_even_in_a_different_property_category(self):
        def response(request, *, timeout):
            if "year=2026&" in request.full_url:
                body = {"status": "OK", "data": [{"MunicipalityCode": CODE, "Type": "宅地(土地)",
                                                   "PriceCategory": "成約価格情報", "Period": "2026年第4四半期"}]}
                return Response(request.full_url, json.dumps(body).encode())
            return self.response(request, timeout=timeout)

        self.opener.open.side_effect = response
        with redirect_stderr(StringIO()) as stderr, self.assertRaises(SystemExit):
            extract.main(self.args())
        self.assertEqual(self.opener.open.call_count, 5)
        self.assertIn("quarter that has yet to end in Japan", stderr.getvalue())
        self.assertEqual(list(self.out.parent.iterdir()), [])

    def test_packet_checks_a_quarter_against_receipt_in_japan_even_without_a_median(self):
        path = self.out.parent / "test.packet"
        record = {"MunicipalityCode": CODE, "PriceCategory": "成約価格情報", "Type": "中古マンション等",
                  "Period": "2025年第2四半期", "DistrictName": "試験町東", "Area": "50", "TradePrice": "35000000"}
        summary = summarize_sales([record], CODE, 2025, "試験町")
        url = f"{extract.ENDPOINT}?year=2025&city={CODE}&priceClassification=02"
        for stamp, accepted in (("2025-02-01T00:00:00+09:00", False),
                                ("2025-06-30T14:59:59Z", False), ("2025-06-30T15:00:00Z", True)):
            with self.subTest(stamp=stamp):
                body = json.dumps({"series": [summary], "receipts": [{"request": url, "at": stamp, "hash": "0" * 64}]})
                path.write_text(body, encoding="utf-8")
                spec = {"district": "試験町", "path": path.name, "sha256": sha256(path.read_bytes()).hexdigest()}
                trace = {}
                if accepted:
                    indexed = _packet(spec, path.parent, CODE, "試験市", STAMP, trace)
                    self.assertEqual(indexed[2025]["half"]["peers"]["count"], 1)
                    self.assertIsNone(indexed[2025]["half"]["peers"]["median"])
                else:
                    with self.assertRaisesRegex(ValueError, "predates the end"):
                        _packet(spec, path.parent, CODE, "試験市", STAMP, trace)
                    self.assertEqual(trace, {})

    def test_refuses_existing_places_invalid_selection_and_future_year_before_retrieval(self):
        self.out.mkdir()
        for args in (self.args(), self.args("同じ", "同じ"), self.args("一", "二", "三", "四", "五"),
                     ["2027" if arg == "2026" else arg for arg in self.args()]):
            with self.subTest(args=args), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                extract.main(args)
        self.environment.assert_not_called()
        self.builder.assert_not_called()
        self.assertEqual(list(self.out.iterdir()), [])

    def test_write_failure_leaves_no_publication_or_staging_directory(self):
        self.opener.open.side_effect = self.response
        with patch.object(extract, "write_private", side_effect=OSError(KEY)), redirect_stderr(StringIO()) as stderr:
            with self.assertRaises(SystemExit):
                extract.main(self.args())
        self.assertEqual(self.opener.open.call_count, 5)
        self.assertEqual(list(self.out.parent.iterdir()), [])
        self.assertNotIn(KEY, stderr.getvalue())


class MockRequest:
    def __init__(self, year):
        self.full_url = f"{extract.ENDPOINT}?year={year}&city={CODE}&priceClassification=02"

    def get_header(self, name):
        return KEY


if __name__ == "__main__":
    unittest.main()
