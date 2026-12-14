import argparse
from contextlib import redirect_stderr
from email.message import Message
from email.utils import formatdate
from http.client import IncompleteRead, RemoteDisconnected
from io import StringIO
import json
import os
from pathlib import Path
from ssl import SSLCertVerificationError
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import source_update_errors as errors


NOW = 1797240000


def response(status, retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers["retry-after"] = retry_after
    return HTTPError("https://publisher.example/private", status, "private message", headers, None)


class SourceUpdateErrorsTest(unittest.TestCase):
    def setUp(self):
        self.hint = Path(self.enterContext(TemporaryDirectory())) / "retry.json"
        self.enterContext(patch.dict(os.environ, {errors.RETRY_HINT_ENV: str(self.hint)}))
        self.enterContext(patch.object(errors, "time", return_value=NOW))

    def test_terminal_response_writes_only_retry_metadata(self):
        for status, header, kind, when in (
            (403, None, "denied", 0),
            (429, "120", "transient", NOW + 120),
            (429, "000000000000120", "transient", NOW + 120),
            (503, formatdate(NOW + 900, usegmt=True), "transient", NOW + 900),
            (408, formatdate(NOW - 900, usegmt=True), "transient", 0),
            (425, "-30", "transient", 0),
            (502, "private malformed value", "transient", 0),
            (503, formatdate(NOW + 900, usegmt=True) + " invalid", "transient", 0),
            (503, formatdate(errors.MAX_RETRY_TIMESTAMP + 1, usegmt=True), "transient", 0),
            (429, str(errors.MAX_RETRY_TIMESTAMP - NOW), "transient", errors.MAX_RETRY_TIMESTAMP),
            (429, str(errors.MAX_RETRY_TIMESTAMP - NOW + 1), "transient", 0),
        ):
            with self.subTest(status=status, header=header):
                errors.record_retry_hint(response(status, header))
                self.assertEqual(json.loads(self.hint.read_text()), {
                    "kind": kind, "not_before": when, "http_status": status,
                })

    def test_legacy_adapter_status_survives_a_public_denial_hint(self):
        wrapped = errors.ManualReview("unexpected official response")
        wrapped.__cause__ = response(403)
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as result:
            errors.fail(argparse.ArgumentParser(), wrapped)
        self.assertEqual(result.exception.code, 65)
        self.assertEqual(json.loads(self.hint.read_text())["kind"], "denied")

    def test_transport_errors_can_reach_the_terminal_handler_through_explicit_wrappers(self):
        for error in (IncompleteRead(b"private"), RemoteDisconnected("private"),
                      URLError(TimeoutError("private"))):
            with self.subTest(error=type(error).__name__):
                with self.assertRaises(errors.RetrySource) as failure, errors.source_transport():
                    raise error
                self.assertEqual(failure.exception.exit_status, 75)
                errors.record_retry_hint(failure.exception)
                self.assertEqual(json.loads(self.hint.read_text()), {
                    "kind": "transient", "not_before": 0, "http_status": 0,
                })

    def test_wrapped_public_failures_remain_recognizable_if_cache_storage_fails(self):
        from collection_failure_signals import classify_failure, FailedJob
        for status in (403, 429, 503):
            with self.subTest(status=status):
                error = errors.ManualReview("Unexpected transport response from a private URL")
                error.__cause__ = response(status)
                log = StringIO()
                with redirect_stderr(log), self.assertRaises(SystemExit) as result:
                    errors.fail(argparse.ArgumentParser(prog="update_annual_property.py"), error)
                self.assertNotIn("private", log.getvalue())
                failed = FailedJob(72, "property-assessments", "check", "compare-source", "failure")
                cause = classify_failure(failed, log.getvalue() +
                                         f"##[error]Process completed with exit code {result.exception.code}.")
                self.assertEqual((cause.label, cause.transient), (f"http-{status}", True))

    def test_other_failures_and_a_successful_fallback_have_no_retry_hint(self):
        authenticated = errors.LocalUpdateError("verify API access")
        authenticated.__cause__ = response(403)
        for error in (authenticated, response(401), response(404), response(407),
                      URLError(SSLCertVerificationError("certificate verification")),
                      errors.ManualReview("invalid workbook")):
            with self.subTest(error=error):
                errors.record_retry_hint(error)
                self.assertFalse(self.hint.exists())
        with self.assertRaises(errors.RetrySource), errors.source_transport():
            raise response(429, "120")
        self.assertFalse(self.hint.exists())
        try:
            raise response(503)
        except HTTPError:
            try:
                raise ValueError("invalid fallback workbook")
            except ValueError as error:
                errors.record_retry_hint(error)
        self.assertFalse(self.hint.exists())


if __name__ == "__main__":
    unittest.main()
