"""Exercise the public file readers with real HTTPResponse framing, offline."""

from http.client import HTTPResponse
from io import BytesIO
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.request import HTTPSHandler

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from market_download import fetch_listing
from observatory.inputs import Reader
import reins_listing
from source_update_errors import ManualReview, RetrySource, source_transport, validate_source
import update_regional_reins


class StatisticsHttpTest(unittest.TestCase):
    url = reins_listing.SOURCE
    html = b'<a href="./first">First</a>'
    chunked = b"%x\r\n" % len(html) + html + b"\r\n0\r\n\r\n"

    def readers(self):
        return {
            "observations": Reader([self.url]),
            "family/market": fetch_listing,
            "monthly": reins_listing.fetch,
            "regional": lambda url: update_regional_reins.request(url)[0],
        }

    def download(self, read, headers, body):
        sock = Mock()
        sock.makefile.return_value = BytesIO(b"HTTP/1.1 200 OK\r\n" + headers + b"\r\n" + body)
        response = HTTPResponse(sock)
        response.begin()
        response.url = self.url
        with patch.object(HTTPSHandler, "https_open", return_value=response), validate_source(), source_transport():
            return read(self.url)

    def test_parseable_prefix_is_not_recorded_when_framing_is_ambiguous(self):
        size = str(len(self.html)).encode()
        length = b"Content-Length: " + size + b"\r\n"
        for headers, body in (
            (length + b"Content-Length: 999\r\n", self.html),
            (b"Transfer-Encoding: chunked \r\n", b"200\r\n" + self.html),
            (b"Transfer-Encoding: chunked\r\n" + length, self.chunked),
        ):
            readers = self.readers()
            for name, read in readers.items():
                with self.subTest(name=name, headers=headers):
                    with self.assertRaises(ManualReview):
                        self.download(read, headers, body)
                    if isinstance(read, Reader):
                        self.assertEqual(read.sources, {})

    def test_short_read_retries_and_complete_chunked_body_is_decoded(self):
        readers = self.readers()
        for name, read in readers.items():
            with self.subTest(name=name):
                with self.assertRaises(RetrySource):
                    self.download(read, b"Content-Length: 999\r\n", self.html)
                with self.assertRaises(RetrySource):
                    self.download(read, b"Transfer-Encoding: chunked\r\n", b"200\r\n" + self.html)
        self.assertEqual(readers["observations"].sources, {})
        for name, read in readers.items():
            with self.subTest(name=name):
                self.assertEqual(self.download(read, b"Transfer-Encoding: Chunked\r\n", self.chunked), self.html)
        self.assertEqual(readers["observations"].sources[self.url]["bytes"], len(self.html))
