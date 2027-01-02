"""A dated site closure must never stand in for a report or change its revision."""
from datetime import datetime, timedelta, timezone
from email.message import Message
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from collection_retry import failure
import reins_listing as listing
from source_update_errors import RetrySource, record_retry_hint
from statistics_schedule import state_deadline
from test_reins_listing import Response


ROOT = listing.ORIGIN + "/"
JST = timezone(timedelta(hours=9))
START = datetime(2026, 12, 25, 17, tzinfo=JST)
END = datetime(2027, 1, 5, 10, tzinfo=JST)
PAGE = """<h1>Webサイト休止のお知らせ</h1>
<h2>■Webサイト休止期間</h2>
<p class="date"><span>12/25（金）17:00～</span><span>1/5（火）10:00</span></p>
<p class="holiday">年末年始休業期間<br>12/29（火）～1/3（日）</p>
<p class="sign">令和8年12月25日<br>（公財）不動産流通推進センター</p>"""


def redirect(*targets, url=listing.SOURCE, code=302):
    headers = Message()
    for target in targets:
        headers["Location"] = target
    return HTTPError(url, code, "Found", headers, BytesIO())


def notice(page=PAGE):
    return Response(ROOT, page.encode(), **{"Content-Type": "text/html; charset=UTF-8"})


class SitePauseTests(TestCase):
    def test_both_monthlies_defer_to_site_reopening_under_existing_retry_lock(self):
        for dataset in listing.TITLE:
            with (
                self.subTest(dataset=dataset), TemporaryDirectory() as tmp,
                patch.object(listing, "time", return_value=START.timestamp(), create=True),
                patch.object(listing, "build_opener") as opener,
                patch.dict(os.environ, COLLECTION_RETRY_HINT=str(Path(tmp) / "hint")),
            ):
                request = opener.return_value.open
                request.side_effect = [redirect(ROOT), notice()]
                with self.assertRaises(RetrySource) as caught:
                    listing.latest_month(dataset)
                self.assertEqual(caught.exception.exit_status, 75)
                record_retry_hint(caught.exception)
                hint = json.loads((Path(tmp) / "hint").read_text())
                self.assertEqual(hint, {"http_status": 0, "kind": "transient", "not_before": int(END.timestamp())})
                state = failure("check", 0, int(START.timestamp()), not_before=hint["not_before"])
                self.assertEqual(state_deadline(dataset, state.encode(), START), END)
                self.assertFalse(state.reportable)
                self.assertEqual([c.args[0].full_url for c in request.call_args_list], [listing.SOURCE, ROOT])

    def test_redirects_are_not_followed(self):
        pdf = listing.report_url("reins-activity", "2026-11")
        for error in (redirect(ROOT + "elsewhere"), redirect("https://example.org/"), redirect(ROOT, ROOT),
                      redirect(ROOT, code=301), redirect(ROOT, url=pdf)):
            with self.subTest(error=error), patch.object(listing, "build_opener") as opener:
                opener.return_value.open.side_effect = error
                with self.assertRaises(HTTPError):
                    listing.fetch(error.url)
                self.assertEqual(opener.return_value.open.call_count, 1)

    def test_ambiguous_stale_or_unrelated_notices_cannot_delay_collection(self):
        conflict = PAGE.replace('<p class="date">', '<p class="date">12/25（金）17:00～12/26（土）10:00</p><p>')
        body, sign = PAGE.split('<p class="sign">')
        misplaced = '<p class="sign">' + sign + body
        for page, now in [(conflict, START), (misplaced, START),
                          (PAGE, START - timedelta(seconds=1)), (PAGE, END), (PAGE, END + timedelta(days=365)),
                          (PAGE + PAGE, START), (PAGE.replace("（火）", "（金）"), START),
                          (PAGE.replace("1/5", "1/45"), START), (PAGE.replace("令和8", "令和7"), START),
                          (PAGE.replace("推進センター", "別団体"), START), ("<h1>お知らせ</h1>", START),
                          (PAGE.replace("Webサイト休止期間", "電話対応休止期間"), START)]:
            with (
                self.subTest(page=page, now=now),
                patch.object(listing, "time", return_value=now.timestamp(), create=True),
                patch.object(listing, "build_opener") as opener,
            ):
                opener.return_value.open.side_effect = [redirect(ROOT), notice(page)]
                with self.assertRaises(HTTPError) as caught:
                    listing.fetch(listing.SOURCE)
                self.assertEqual(caught.exception.code, 302)

    def test_notice_read_does_not_follow_a_second_redirect(self):
        with patch.object(listing, "build_opener") as opener:
            opener.return_value.open.side_effect = [redirect(ROOT), redirect(ROOT, url=ROOT)]
            with self.assertRaises(HTTPError):
                listing.fetch(listing.SOURCE)
            self.assertEqual(opener.return_value.open.call_count, 2)
