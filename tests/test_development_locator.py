"""Synthetic Files API messages only. No network, journal or credentials."""
from contextlib import redirect_stderr, redirect_stdout
from email import policy
from email.parser import BytesParser
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from development_drafts import costs, locator, provider

TRACE = "a1" * 32
FILE_ID = "file-private"
RESPONSE_ID = "resp_private"
BODY = {"trace": TRACE, "response_id": RESPONSE_ID}
CONTENT = provider.packed(BODY).encode()
NOW = 1_800_000_000
RECORD = {"id": FILE_ID, "object": "file", "filename": f"ledger-response-{TRACE}.json",
          "purpose": "user_data", "created_at": NOW, "expires_at": NOW + 86400, "bytes": len(CONTENT)}
LIST = "/files?purpose=user_data&limit=100&order=desc"
DEFAULT_ORDER = "/files?purpose=user_data&limit=100"
GET = f"/files/{FILE_ID}/content"


def page(*items, more=False):
    return {"object": "list", "data": list(items), "has_more": more,
            "last_id": items[-1]["id"] if items else None}


class LocatorTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(locator, "time", return_value=NOW))
        self.client = Mock()
        self.args = TRACE, provider.digest(FILE_ID), provider.digest(RESPONSE_ID)

    def test_round_trip_with_synthetic_file_proves_download_not_only_listing(self):
        def exchange(endpoint, **kwargs):
            if endpoint == "/files":
                marker = b'Content-Type: application/json\r\n\r\n'
                raw = kwargs['body'].split(marker)[1].split(b'\r\n')[0]
                content = provider.parse_json(raw)
                self.assertIn("probe", content["response_id"])
                self.assertEqual(set(content), {"trace", "response_id"})
                self.assertNotIn(RESPONSE_ID.encode(), raw)
                self.raw = raw
                self.record = RECORD | {"filename": f'ledger-response-{content["trace"]}.json', "bytes": len(raw)}
                return self.record
            if endpoint == LIST:
                return page(self.record)
            if endpoint == GET:
                if self.refused:
                    raise provider.RequestError(400)
                return self.raw
            raise AssertionError(endpoint)

        self.client._send.side_effect = exchange
        self.refused = False
        locator.probe(self.client)
        self.assertEqual([c.args[0] for c in self.client._send.call_args_list], ["/files", LIST, GET])
        self.refused = True
        with self.assertRaises(provider.RequestError):
            locator.probe(self.client)

    def test_single_file_has_only_the_binding_and_expires_after_one_day(self):
        self.client._send.return_value = RECORD
        self.assertEqual(locator.save(self.client, TRACE, RESPONSE_ID), provider.digest(FILE_ID))
        self.client._send.assert_called_once()
        sent = self.client._send.call_args
        self.assertEqual(sent.args, ("/files",))
        self.assertEqual(sent.kwargs["request_id"], provider.digest(["locator", TRACE]))
        data = b"Content-Type: " + sent.kwargs["content_type"].encode() + b"\r\n\r\n" + sent.kwargs["body"]
        form = BytesParser(policy=policy.default).parsebytes(data)
        fields = list(form.iter_parts())
        self.assertEqual([p.get_param("name", header="content-disposition") for p in fields],
                         ["purpose", "expires_after[anchor]", "expires_after[seconds]", "file"])
        self.assertEqual([p.get_payload() for p in fields[:-1]], ["user_data", "created_at", "86400"])
        self.assertEqual(fields[-1].get_filename(), RECORD["filename"])
        self.assertEqual(fields[-1].get_content_type(), "application/json")
        self.assertEqual(fields[-1].get_payload(decode=True), CONTENT)

    def test_gets_only_the_bound_file_even_when_filenames_match(self):
        other = RECORD | {"id": "file-another"}
        self.client._send.side_effect = [page(other, more=True), page(RECORD), CONTENT]
        self.assertEqual(locator.retrieve(self.client, *self.args), RESPONSE_ID)
        self.assertEqual(self.client._send.call_args_list,
                         [call(LIST), call(LIST + "&after=file-another"), call(GET, raw=True)])

    def test_first_listing_400_can_omit_order_once_and_keeps_the_same_file_commitment(self):
        other = RECORD | {"id": "file-unrelated"}
        self.client._send.side_effect = [
            provider.RequestError(400), page(other, more=True), page(RECORD), CONTENT]
        self.assertEqual(locator.retrieve(self.client, *self.args), RESPONSE_ID)
        self.assertEqual(self.client._send.call_args_list, [
            call(LIST), call(DEFAULT_ORDER), call(DEFAULT_ORDER + "&after=file-unrelated"), call(GET, raw=True)])

    def test_no_second_fallback_on_400_and_no_retry_on_other_errors_or_later_pages(self):
        other = RECORD | {"id": "file-unrelated"}
        for errors, queries, status in (
            ([provider.RequestError(400)] * 2, [LIST, DEFAULT_ORDER], 400),
            ([provider.RequestError(403)], [LIST], 403),
            ([provider.RequestError(503)], [LIST], 503),
            ([page(other, more=True), provider.RequestError(400)], [LIST, LIST + "&after=file-unrelated"], 400),
            ([provider.RequestError(400), page(other)], [LIST, DEFAULT_ORDER], None),
            ([provider.RequestError(400), page(RECORD | {"purpose": "batch"})], [LIST, DEFAULT_ORDER], None),
        ):
            self.client._send.side_effect = errors
            with self.assertRaises(locator.ListingError) as caught:
                locator.retrieve(self.client, *self.args)
            self.assertEqual(caught.exception.status, status)
            self.assertEqual(self.client._send.call_args_list, [call(q) for q in queries])
            self.client.reset_mock()

    def test_validate_every_argument_before_network(self):
        for value in ("a" * 63, "A" * 64, "a" * 64 + "\n", "a" * 65, None, 1):
            with self.assertRaises(costs.DraftError):
                locator.save(self.client, value, RESPONSE_ID)
            for index in range(3):
                args = list(self.args)
                args[index] = value
                with self.assertRaises(costs.DraftError):
                    locator.retrieve(self.client, *args)
        for bad in (None, "resp_", "file-example", "resp_/path", "resp_abc\n", "resp_" + "a" * 177):
            with self.assertRaises(costs.DraftError):
                locator.save(self.client, TRACE, bad)
        self.client._send.assert_not_called()

    def test_incorrect_metadata_stops_before_downloading_or_reuploading(self):
        for edit in ({"object": "list"}, {"purpose": "batch"}, {"filename": "other.json"}, {"status": "error"},
                     {"created_at": True}, {"created_at": NOW + 600, "expires_at": NOW + 87000},
                     {"expires_at": None}, {"expires_at": NOW + 86401}, {"expires_at": NOW + 86399},
                     {"created_at": NOW - 86400, "expires_at": NOW}, {"bytes": None}, {"bytes": True},
                     {"bytes": 0}, {"bytes": 1_000_000}, {"id": "file-../private"}):
            with self.subTest(edit=edit):
                record = RECORD | edit
                self.client._send.side_effect = [record, page(record)]
                with self.assertRaises(costs.DraftError):
                    locator.save(self.client, TRACE, RESPONSE_ID)
                with self.assertRaises(costs.DraftError):
                    locator.retrieve(self.client, *self.args)
                self.assertEqual(self.client._send.call_count, 2)
                self.client.reset_mock()

    def test_unavailable_duplicate_or_malformed_index_does_not_fetch_content(self):
        for reply in (page(), page(RECORD | {"id": "file-other"}), page(RECORD, RECORD),
                      page(more=True), page(RECORD) | {"has_more": 1}, {"data": []}, None,
                      page(RECORD | {"id": "file-other"}, more=True) | {"last_id": "file-wrong"}):
            self.client._send.side_effect = [reply]
            with self.assertRaises(costs.DraftError):
                locator.retrieve(self.client, *self.args)
            self.client._send.assert_called_once_with(LIST)
            self.client.reset_mock()
        self.client._send.side_effect = [page({"id": "file-" + str(i)}, more=True) for i in range(5)]
        with self.assertRaises(costs.DraftError):
            locator.retrieve(self.client, *self.args)
        self.assertEqual(self.client._send.call_count, 5)

    def test_size_and_full_payload_are_checked_including_both_bindings(self):
        self.client._send.return_value = RECORD | {"bytes": len(CONTENT) + 1}
        with self.assertRaises(costs.DraftError):
            locator.save(self.client, TRACE, RESPONSE_ID)
        for raw in (CONTENT + b" ", CONTENT[:-1] + b',"response_id":"resp_private"}', b"{}",
                    provider.packed(BODY | {"trace": "b" * 64}).encode(),
                    provider.packed(BODY | {"draft": "never transmit"}).encode(),
                    provider.packed(BODY | {"response_id": "resp_another"}).encode(),
                    provider.packed(BODY | {"response_id": "resp_bad/path"}).encode()):
            self.client._send.side_effect = [page(RECORD | {"bytes": len(raw)}), raw]
            with self.assertRaises(costs.DraftError):
                locator.retrieve(self.client, *self.args)
        self.client._send.side_effect = [page(RECORD), CONTENT[:-1]]
        with self.assertRaises(costs.DraftError):
            locator.retrieve(self.client, *self.args)

    def test_read_errors_do_not_repeat_requests_or_expose_private_identifiers(self):
        out = StringIO()
        for error in (provider.RequestError(401), RuntimeError(FILE_ID + RESPONSE_ID + TRACE)):
            self.client._send.side_effect = [page(RECORD), error]
            with redirect_stdout(out), redirect_stderr(out), self.assertRaises(costs.DraftError) as caught:
                locator.retrieve(self.client, *self.args)
            if isinstance(error, provider.RequestError):
                self.assertEqual(caught.exception.status, 401)
            for private in (FILE_ID, RESPONSE_ID, TRACE):
                self.assertNotIn(private, str(caught.exception))
            self.assertEqual(self.client._send.call_args_list, [call(LIST), call(GET, raw=True)])
            self.client.reset_mock()
        self.assertEqual(out.getvalue(), "")

    def test_lost_upload_reply_is_never_retried_or_logged(self):
        out = StringIO()
        self.client._send.side_effect = RuntimeError(TRACE + FILE_ID + RESPONSE_ID)
        with redirect_stdout(out), redirect_stderr(out), self.assertRaises(costs.DraftError) as caught:
            locator.save(self.client, TRACE, RESPONSE_ID)
        self.client._send.assert_called_once()
        for private in (TRACE, FILE_ID, RESPONSE_ID):
            self.assertNotIn(private, str(caught.exception))
        self.assertEqual(out.getvalue(), "")
