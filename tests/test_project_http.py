"""Exercise the actual HTTP parsers with in-memory messages and no sockets."""

from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPResponse, IncompleteRead
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib import request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collect_project_history as history
from discovery_fetch import official_fetch
import osaka_city_retail as retail
from source_update_errors import RETRY_HINT_ENV, retry_hint


SOURCE = "osaka-naniwasuji"
URL = history.SOURCES[SOURCE]["url"]


def message(url, body, headers="", status="200 OK", content_type="text/html"):
    data = f"HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\n{headers}\r\n".encode("ascii") + body
    sock = Mock()
    sock.makefile.return_value = BytesIO(data)
    response = HTTPResponse(sock)
    response.begin()
    response.url = url
    return response


class ProjectHttpTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(request, "_opener", None))
        self.http = self.enterContext(patch.object(request.HTTPSHandler, "https_open"))

    def test_truncated_read_never_appends_a_parseable_partial_page(self):
        body = ("<p id='tmp_update'>更新日：2024年11月1日</p><h1>なにわ筋線</h1>"
                "<h2>なにわ筋線の概要</h2><p>開業目標：2032年度末</p>").encode()
        self.http.return_value = message(URL, body, f"Content-Length: {len(body) + 1}\r\n")
        with TemporaryDirectory() as folder:
            hint = Path(folder) / "retry.json"
            argv = ["collector", "--source", SOURCE, "--history-dir", folder]
            with (
                patch.object(sys, "argv", argv),
                patch.dict(os.environ, {RETRY_HINT_ENV: str(hint), "GITHUB_STEP_SUMMARY": ""}),
                redirect_stderr(StringIO()) as errors, redirect_stdout(StringIO()),
                self.assertRaises(SystemExit) as failure,
            ):
                history.main()
            self.assertEqual(failure.exception.code, 1)
            self.assertEqual(json.loads(hint.read_bytes()), {"kind": "transient", "http_status": 0, "not_before": 0})
            self.assertNotIn("2032", errors.getvalue())
            self.assertFalse((Path(folder) / SOURCE).exists())

    def test_valid_declared_length_with_too_few_bytes_is_retryable(self):
        discovery = official_fetch(URL)
        for read, url in ((history.fetch_page, URL), (retail.fetch, retail.SOURCE_URL),
                          (discovery, URL), (discovery.fingerprint, URL)):
            for body in (b"%PDF-some", b""):
                with self.subTest(read=read, body=body):
                    self.http.return_value = message(url, body, "Content-Length: 15\r\n")
                    with self.assertRaises(ValueError) as caught:
                        read(url)
                    self.assertEqual(retry_hint(caught.exception)["kind"], "transient")

    def test_retry_reads_the_complete_document_instead_of_a_cached_prefix(self):
        reader = official_fetch(URL)
        workbook = "https://www.city.osaka.lg.jp/keizaisenryaku/cmsfiles/contents/0000373/373985/ju_20261211.xlsx"
        for read, url, mime in ((reader, URL, "text/html"), (retail.fetch, workbook, retail.XLSX)):
            with self.subTest(url=url):
                self.http.reset_mock()
                self.http.side_effect = [message(url, body, "Content-Length: 10\r\n", content_type=mime)
                                         for body in (b"12", b"1234567890")]
                with self.assertRaises(ValueError) as caught:
                    read(url)
                self.assertEqual(retry_hint(caught.exception)["kind"], "transient")
                self.assertEqual(read(url), b"1234567890")
                self.assertEqual(self.http.call_count, 2)

    def test_undeclared_oversize_bad_encoding_and_conflicting_framing_require_review(self):
        for read, url in ((history.fetch_page, URL), (retail.fetch, retail.SOURCE_URL), (official_fetch(URL), URL)):
            for body, header in ((b"", ""), (b"test", "Content-Encoding: gzip\r\n"),
                                 (b"0\r\n\r\n", "Content-Length: 5\r\nTransfer-Encoding: chunked\r\n")):
                with self.subTest(url=url, header=header):
                    self.http.return_value = message(url, body, header)
                    with self.assertRaises(ValueError) as caught:
                        read(url)
                    self.assertIsNone(retry_hint(caught.exception))
        self.http.return_value = message(URL, b"x" * (history.MAX_BYTES + 1))
        with self.assertRaises(ValueError) as caught:
            history.fetch_page(URL)
        self.assertIsNone(retry_hint(caught.exception))

    def test_bad_lengths_are_not_transport_errors(self):
        for length in ("0", "-1", "1_0", "1000000000", "1\r\nContent-Length: 2"):
            for read, url in ((history.fetch_page, URL), (retail.fetch, retail.SOURCE_URL),
                              (official_fetch(URL), URL)):
                with self.subTest(read=read, length=length):
                    self.http.return_value = message(url, b"1234567890", f"Content-Length: {length}\r\n")
                    with self.assertRaises(ValueError) as caught:
                        read(url)
                    self.assertIsNone(retry_hint(caught.exception))

    def test_only_single_recognized_chunked_encoding_reaches_the_parser(self):
        raw = b"4\r\ndata\r\n0\r\n\r\n"
        for encoding in ("chunked ", "gzip", "gzip, chunked", "chunked\r\nTransfer-Encoding: chunked"):
            with self.subTest(encoding=encoding):
                self.http.return_value = message(URL, raw, f"Transfer-Encoding: {encoding}\r\n")
                with self.assertRaises(ValueError) as caught:
                    history.fetch_page(URL)
                self.assertIsNone(retry_hint(caught.exception))
        self.http.return_value = message(URL, raw, "Transfer-Encoding: Chunked\r\n")
        self.assertEqual(history.fetch_page(URL), b"data")

    def test_incomplete_chunk_is_a_transport_error_in_all_three_readers(self):
        for read, url in ((history.fetch_page, URL), (retail.fetch, retail.SOURCE_URL), (official_fetch(URL), URL)):
            with self.subTest(url=url):
                self.http.return_value = message(url, b"7\r\ndata", "Transfer-Encoding: chunked\r\n")
                with self.assertRaises((ValueError, IncompleteRead)) as caught:
                    read(url)
                self.assertEqual(retry_hint(caught.exception)["kind"], "transient")

    def test_fixed_project_pages_reject_redirects_before_contacting_the_destination(self):
        for source in history.SOURCES.values():
            url = source["url"]
            with self.subTest(url=url):
                self.http.reset_mock()
                self.http.side_effect = [
                    message(url, b"", "Location: https://other.example/elsewhere\r\n", "302 Found"),
                    message("https://other.example/elsewhere", b"unexpected"),
                ]
                with self.assertRaises(ValueError):
                    history.fetch_page(url)
                self.http.assert_called_once()

    def test_fixed_project_pages_keep_valid_responses_with_and_without_length(self):
        for source in history.SOURCES.values():
            url = source["url"]
            for header in ("", "Content-Length: 4\r\n"):
                self.http.return_value = message(url, b"data", header)
                self.assertEqual(history.fetch_page(url), b"data")
