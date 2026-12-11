from hashlib import sha256
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import discovery_fetch as fetch


SOURCE = "https://city.example/index.html"
DOCUMENT = "https://city.example/meeting.pdf"


class Response:
    def __init__(self, prefix, size=None, declared=None, max_piece=None):
        self.status = 200
        self.prefix = prefix
        self.size = len(prefix) if size is None else size
        self.headers = {} if declared is None else {"Content-Length": str(declared)}
        self.offset = 0
        self.largest_read = 0
        self.max_piece = max_piece

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def read(self, count):
        self.largest_read = max(self.largest_read, count)
        if self.max_piece is not None:
            count = min(count, self.max_piece)
        count = min(count, self.size - self.offset)
        prefix = self.prefix[self.offset:self.offset + count]
        self.offset += count
        return prefix + b"x" * (count - len(prefix))


class OfficialFetchTest(unittest.TestCase):
    def test_large_pdf_is_streamed_and_is_never_an_original(self):
        size = fetch.MAX_BYTES + 31
        streaming = Response(b"%PDF-1.5", size, size)
        original = Response(b"%PDF-1.5", size, size)
        transport = fetch.official_fetch(SOURCE)
        with patch.object(transport.opener, "open", side_effect=[streaming, original]):
            result = transport.fingerprint(DOCUMENT)
            with self.assertRaisesRegex(ValueError, "20 MiB"):
                transport(DOCUMENT)
        digest = sha256(b"%PDF-1.5")
        for amount in range(0, size - 8, fetch.CHUNK_BYTES):
            digest.update(b"x" * min(fetch.CHUNK_BYTES, size - 8 - amount))
        self.assertEqual(result, {"sha256": digest.hexdigest(), "bytes": size})
        self.assertLessEqual(streaming.largest_read, fetch.CHUNK_BYTES)
        self.assertEqual(original.largest_read, 0)

    def test_pdf_bounds_without_length_and_truncation_are_enforced(self):
        transport = fetch.official_fetch(SOURCE)
        with patch.object(fetch, "MAX_PDF_BYTES", 19), patch.object(fetch, "CHUNK_BYTES", 8):
            for fake, error in (
                (Response(b"%PDF-1.5", size=20), "PDF exceeds"),
                (Response(b"%PDF-1.5", declared=9), "truncated"),
                (Response(b"<html>", size=15), "no longer serves"),
                (Response(b"%PD"), "no longer serves"),
            ):
                with self.subTest(error=error), patch.object(transport.opener, "open", return_value=fake):
                    with self.assertRaisesRegex(ValueError, error):
                        transport.fingerprint(DOCUMENT)
        with patch.object(transport.opener, "open", return_value=Response(b"%PDF-1.5", max_piece=2)):
            self.assertEqual(transport.fingerprint(DOCUMENT)["bytes"], 8)

    def test_allowlist_checks_requests_and_redirect_destinations(self):
        transport = fetch.official_fetch(SOURCE, extra_hosts=("documents.example",))
        handler = next(item for item in transport.opener.handlers if isinstance(item, fetch.OfficialRedirect))
        request = Request(SOURCE)
        redirect = handler.redirect_request(request, None, 302, "Found", {}, "https://documents.example/資料.pdf")
        self.assertIn("%E8%B3%87", redirect.full_url)
        for url in ("https://other.example/a", "http://city.example/a",
                    "https://city.example@other.example/a", "https://city.example:443/a"):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "HTTPS hosts"):
                transport(url)
            with self.subTest(redirect=url), self.assertRaisesRegex(ValueError, "HTTPS hosts"):
                handler.redirect_request(request, None, 302, "Found", {}, url)

    def test_small_objects_use_lru_and_reuse_archive_pdf_bytes(self):
        transport = fetch.official_fetch(SOURCE)
        body = b"%PDF-small"
        with patch.object(fetch, "CACHE_ENTRIES", 2), patch.object(
            transport.opener, "open", side_effect=lambda *_args, **_kwargs: Response(body)
        ) as opened:
            self.assertEqual(transport(DOCUMENT), body)
            transport(SOURCE)
            self.assertEqual(transport.fingerprint(DOCUMENT)["sha256"], sha256(body).hexdigest())
            self.assertEqual(opened.call_count, 2)
            transport(SOURCE + "?second=yes")
            transport(DOCUMENT)
            self.assertEqual(opened.call_count, 3)
            transport(SOURCE)
            self.assertEqual(opened.call_count, 4)
