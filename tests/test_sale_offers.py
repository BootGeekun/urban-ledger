from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import osaka_sale_offers as osaka
import shinshiro_sale_offers as shinshiro
from publish_sale_offers import digest, metadata, release
from source_update_errors import ManualReview, RetrySource
from update_sale_offers import check, observe, plan_for, prepare, write_files


LAND = "shinshiro-sale-offers"
CONDO = "osaka-sale-offers"
DAY_1 = "2026-12-01"
DAY_2 = "2026-12-02"
DAY_3 = "2026-12-03"
CSV_HEADER = "宅地番号,面積（㎡）,分譲価格（円）\n"


def offer(listing_id, area, price, status="listed"):
    return {"id": listing_id, "areaSqm": area, "priceYen": price, "status": status}


LOT_A = offer("12", "250.50", 500_000)
LOT_B = offer("15", "300.00", 600_000)
CONDO_ROWS = [
    offer("2", "70.38", 700_000, "open"),
    offer("3", "70.66", 800_000, "open"),
    offer("4", "72.38", 900_000, "open"),
]


def csv_body(*records, encoding="utf-8"):
    return (CSV_HEADER + "".join(
        f"{row['id']},{row['areaSqm']},{row['priceYen']}\n" for row in records
    )).encode(encoding)


def edition(day, *rows):
    rows = list(rows)
    return {"observedOn": day, "rows": rows, "rowsSha256": digest(rows),
            "sourceSha256": sha256(f"synthetic edition of {day}".encode()).hexdigest()}


def manifest(source, *editions):
    return {**metadata(source), "editions": list(editions)}


class SaleOfferUpdatesTest(unittest.TestCase):
    def setUp(self):
        self.existing = manifest(LAND, edition(DAY_1, LOT_A, LOT_B))
        for adapter in (shinshiro, osaka):
            self.enterContext(patch.object(adapter, "check_terms", create=True))
        confirmation = patch.object(shinshiro, "confirm")
        self.addCleanup(confirmation.stop)
        self.confirm = confirmation.start()

    def test_open_proposal_survives_a_new_change_or_a_return_to_the_original_price(self):
        second = {**LOT_A, "priceYen": 475_000}
        pending = edition(DAY_2, second, LOT_B)
        proposed = manifest(LAND, *self.existing["editions"], pending)
        same = check(LAND, self.existing, proposed, today=DAY_3, fetch=Mock(return_value=csv_body(second, LOT_B)))
        self.assertFalse(same["changed"])
        for price in (420_000, LOT_A["priceYen"]):
            with self.subTest(price=price), TemporaryDirectory() as directory:
                fetch = Mock(return_value=csv_body({**LOT_A, "priceYen": price}, LOT_B))
                plan = check(LAND, self.existing, proposed, today=DAY_3, fetch=fetch)
                self.assertTrue(plan["changed"])
                self.assertEqual(plan["pending"], [pending])
                repo, stage = Path(directory) / "repo", Path(directory) / "stage"
                paths = write_files(repo, LAND, self.existing)
                prepare(repo, stage, plan, source=LAND, today=DAY_3, fetch=fetch)
                public = json.loads((stage / paths[1]).read_bytes())
                self.assertEqual([e["rows"][0]["changeYen"] for e in public["observations"]],
                                 [None, -25_000, price - 475_000])
                with self.assertRaises(RetrySource):
                    prepare(repo, stage, {**plan, "pending": []}, source=LAND, today=DAY_3, fetch=fetch)

    def test_unsent_offer_keeps_the_original_observation_and_revision_on_retry(self):
        cheaper = {**LOT_A, "priceYen": 475_000}
        pending = edition(DAY_2, cheaper, LOT_B)
        proposed = manifest(LAND, *self.existing["editions"], pending)
        fetch = Mock(return_value=csv_body(cheaper, LOT_B))
        plan = check(LAND, self.existing, proposed, unsubmitted=True, today=DAY_3, fetch=fetch)
        self.assertTrue(plan["changed"])
        self.assertEqual(plan["revision"], plan_for(LAND, self.existing, pending)["revision"])
        self.assertEqual(plan["restore"], pending)
        with TemporaryDirectory() as directory:
            repo, stage = Path(directory) / "repo", Path(directory) / "stage"
            paths = write_files(repo, LAND, self.existing)
            prepare(repo, stage, plan, source=LAND, today=DAY_3, fetch=fetch)
            self.assertEqual(json.loads((stage / paths[0]).read_bytes()), proposed)
            fetch.return_value = csv_body(LOT_A, LOT_B)
            with self.assertRaises(RetrySource):
                prepare(repo, stage, plan, source=LAND, today=DAY_3, fetch=fetch)
            restored = check(LAND, self.existing, proposed, unsubmitted=True, today=DAY_3, fetch=fetch)
            self.assertEqual(restored["pending"], [pending])
            self.assertNotIn("restore", restored)
            prepare(repo, stage, restored, source=LAND, today=DAY_3, fetch=fetch)
            observed = json.loads((stage / paths[0]).read_bytes())["editions"]
            self.assertEqual([r["rows"][0]["priceYen"] for r in observed], [500000, 475000, 500000])

    def test_divergent_pending_history_stops_before_contacting_the_city(self):
        fetch = Mock()
        with self.assertRaises(ValueError):
            check(LAND, self.existing, manifest(LAND, edition(DAY_2, LOT_A)), today=DAY_3, fetch=fetch)
        fetch.assert_not_called()

    def test_terms_change_stops_before_collecting_prices(self):
        fetch = Mock()
        shinshiro.check_terms.side_effect = ValueError("changed licence")
        with self.assertRaises(ManualReview):
            observe(LAND, self.existing, today=DAY_2, fetch=fetch)
        fetch.assert_not_called()

    def test_initial_and_unchanged_observations(self):
        body = csv_body(LOT_B, LOT_A, encoding="utf-8-sig")
        fetch = Mock(return_value=body)
        initial = manifest(LAND)
        first = observe(LAND, initial, today=DAY_1, fetch=fetch)
        self.assertEqual(first, {
            "observedOn": DAY_1, "rows": [LOT_A, LOT_B], "rowsSha256": digest([LOT_A, LOT_B]),
            "sourceSha256": sha256(body).hexdigest(),
        })
        self.assertTrue(plan_for(LAND, initial, first)["changed"])
        self.assertEqual(initial["editions"], [])

        unchanged = observe(LAND, self.existing, today=DAY_2, fetch=fetch)
        self.assertIsNone(unchanged)
        self.assertFalse(plan_for(LAND, self.existing, unchanged)["changed"])

    def test_shinshiro_confirms_the_csv_even_when_prices_match_history(self):
        listing = b"synthetic city confirmation page"
        documents = {shinshiro.URL: csv_body(LOT_A, LOT_B), shinshiro.CONFIRM_URL: listing}
        fetch = Mock(side_effect=lambda url, limit: documents[url])
        self.assertIsNone(observe(LAND, self.existing, today=DAY_2, fetch=fetch))
        self.confirm.assert_called_once_with(listing, [LOT_A, LOT_B])
        self.assertEqual([args[0] for args, _ in fetch.call_args_list], [shinshiro.URL, shinshiro.CONFIRM_URL])

        self.confirm.side_effect = ValueError("synthetic disagreement between the city list and CSV")
        with self.assertRaises(ManualReview):
            observe(LAND, self.existing, today=DAY_2, fetch=fetch)

    def test_prepare_rechecks_then_writes_both_outputs(self):
        repriced = {**LOT_A, "priceYen": 475_000}
        fetch = Mock(return_value=csv_body(repriced, LOT_B))
        candidate = observe(LAND, self.existing, today=DAY_2, fetch=fetch)
        plan = plan_for(LAND, self.existing, candidate)
        self.assertTrue(plan["changed"])
        with TemporaryDirectory() as directory:
            repo, stage = Path(directory) / "repo", Path(directory) / "stage"
            paths = write_files(repo, LAND, self.existing)
            other_price = {**repriced, "priceYen": 450_000}
            with self.assertRaises(RetrySource):
                prepare(repo, stage, plan, source=LAND, today=DAY_2,
                        fetch=Mock(return_value=csv_body(other_price, LOT_B)))
            self.assertFalse(stage.exists())

            self.assertEqual(prepare(repo, stage, plan, source=LAND, today=DAY_2, fetch=fetch), paths)
            saved = json.loads((stage / paths[0]).read_bytes())
            public = json.loads((stage / paths[1]).read_bytes())
            self.assertEqual(saved["editions"], [*self.existing["editions"], candidate])
            self.assertEqual(json.loads((repo / paths[0]).read_bytes()), self.existing)
            self.assertEqual(public, release(LAND, saved))
            self.assertEqual(public["observations"][-1]["rows"][0], {
                **repriced, "previousPriceYen": 500_000, "changeYen": -25_000,
            })

    def test_bookkeeping_and_transport_failures_do_not_publish(self):
        change = Mock(return_value=csv_body({**LOT_A, "priceYen": 490_000}, LOT_B))
        initial_history = deepcopy(self.existing)
        with self.assertRaises(ManualReview):
            observe(LAND, self.existing, today=DAY_1, fetch=change)

        for error in (
            TimeoutError("synthetic timeout"), HTTPError(shinshiro.URL, 503, "synthetic error", {}, None),
        ):
            with self.subTest(error=error), self.assertRaises(RetrySource):
                observe(LAND, self.existing, today=DAY_2, fetch=Mock(side_effect=error))

        for body in (csv_body(LOT_A, {**LOT_B, "priceYen": ""}), csv_body(LOT_A, LOT_A)):
            with self.subTest(body=body), self.assertRaises(ManualReview):
                observe(LAND, self.existing, today=DAY_2, fetch=Mock(return_value=body))
        self.assertEqual(self.existing, initial_history)

    def test_expired_condo_offer_skips_fetch_and_does_not_infer_sales(self):
        fetch = Mock(return_value=b"synthetic Osaka listing on its last application day")
        existing = manifest(CONDO)
        with patch.object(osaka, "parse", return_value=CONDO_ROWS):
            last = observe(CONDO, existing, today=osaka.END, fetch=fetch)
        self.assertEqual(last["observedOn"], osaka.END)
        self.assertEqual(fetch.call_count, 1)

        expired = "2026-12-29"
        fetch.reset_mock()
        with self.assertRaises(ManualReview):
            observe(CONDO, existing, today=expired, fetch=fetch)
        existing["editions"].append(last)
        self.assertIsNone(observe(CONDO, existing, today=expired, fetch=fetch))
        fetch.assert_not_called()
        self.assertEqual(len(existing["editions"]), 1)
        self.assertEqual([row["status"] for row in release(CONDO, existing)["observations"][0]["rows"]],
                         ["open", "open", "open"])
        last["rowsSha256"] = "0" * 64
        with self.assertRaises(ValueError):
            observe(CONDO, existing, today=expired, fetch=fetch)
        fetch.assert_not_called()

    def test_expired_manual_check_retains_the_original_pending_proposal(self):
        existing = manifest(CONDO, edition(DAY_1, *CONDO_ROWS))
        cheaper = {**CONDO_ROWS[0], "priceYen": 650_000}
        pending = edition(osaka.END, cheaper, *CONDO_ROWS[1:])
        proposed = manifest(CONDO, *existing["editions"], pending)
        fetch = Mock()
        day = "2026-12-29"

        for prior, unsubmitted in ((None, False), (proposed, False), (proposed, True)):
            with self.subTest(unsubmitted=unsubmitted, pending=prior is not None):
                plan = check(CONDO, existing, prior, unsubmitted=unsubmitted, today=day, fetch=fetch)
                self.assertEqual(plan["applicationEndedOn"], osaka.END)
                self.assertEqual(plan["changed"], unsubmitted)
        self.assertEqual(plan["restore"], pending)
        self.assertEqual(plan["revision"], plan_for(CONDO, existing, pending)["revision"])

        with TemporaryDirectory() as directory:
            repo, stage = Path(directory) / "repo", Path(directory) / "stage"
            manifest_path, _ = write_files(repo, CONDO, existing)
            with redirect_stdout(StringIO()) as status:
                self.assertEqual(prepare(repo, stage, plan_for(CONDO, existing, pending),
                                         source=CONDO, today=day, fetch=fetch), [])
            self.assertEqual(json.loads(status.getvalue()), {"applicationEndedOn": osaka.END})
            self.assertFalse(stage.exists())
            with redirect_stdout(StringIO()) as status:
                old_plan = {key: value for key, value in plan.items() if key != "applicationEndedOn"}
                prepare(repo, stage, old_plan, source=CONDO, today=day, fetch=fetch)
            self.assertEqual(json.loads(status.getvalue()), {"applicationEndedOn": osaka.END})
            self.assertEqual(json.loads((stage / manifest_path).read_bytes()), proposed)
            self.assertEqual(json.loads((repo / manifest_path).read_bytes()), existing)
        fetch.assert_not_called()

    def test_corrupt_older_edition_stops_prepare_before_fetch(self):
        later = {**LOT_A, "priceYen": 480_000}
        existing = manifest(LAND, edition(DAY_1, LOT_A), edition(DAY_2, later))
        plan = plan_for(LAND, existing, edition(DAY_3, {**later, "priceYen": 460_000}))
        with TemporaryDirectory() as directory:
            repo, stage = Path(directory) / "repo", Path(directory) / "stage"
            path = write_files(repo, LAND, existing)[0]
            existing["editions"][0]["rows"][0] = {**LOT_A, "priceYen": 1}
            (repo / path).write_text(json.dumps(existing), encoding="utf-8")
            fetch = Mock(return_value=csv_body(later))
            with self.assertRaises(ValueError):
                prepare(repo, stage, plan, source=LAND, today=DAY_3, fetch=fetch)
            fetch.assert_not_called()
            self.assertFalse(stage.exists())


class SaleOfferPublicationTest(unittest.TestCase):
    def test_disappearance_and_reappearance_have_no_price_delta(self):
        cheaper = {**LOT_A, "priceYen": 420_000}
        more_expensive = {**LOT_B, "priceYen": 630_000}
        observations = release(LAND, manifest(
            LAND, edition(DAY_1, LOT_A, LOT_B), edition(DAY_2, LOT_B), edition(DAY_3, cheaper, more_expensive),
        ))["observations"]
        self.assertEqual(observations[1]["absentSincePrevious"], ["12"])
        self.assertEqual([row["id"] for row in observations[1]["rows"]], ["15"])
        self.assertEqual(observations[2]["absentSincePrevious"], [])
        self.assertEqual(observations[2]["rows"], [
            {**cheaper, "previousPriceYen": None, "changeYen": None},
            {**more_expensive, "previousPriceYen": 600_000, "changeYen": 30_000},
        ])

    def test_closing_and_reopening_are_not_price_comparisons(self):
        closed = {**CONDO_ROWS[0], "priceYen": 650_000, "status": "closed"}
        reopened = {**closed, "priceYen": 600_000, "status": "open"}
        observations = release(CONDO, manifest(
            CONDO, edition(DAY_1, *CONDO_ROWS), edition(DAY_2, closed, *CONDO_ROWS[1:]),
            edition(DAY_3, reopened, *CONDO_ROWS[1:]),
        ))["observations"]
        for observation, row in zip(observations[1:], (closed, reopened), strict=True):
            self.assertEqual(observation["rows"][0], {**row, "previousPriceYen": None, "changeYen": None})

    def test_rejects_duplicates_bad_dates_and_inconsistent_retained_fields(self):
        first = edition(DAY_1, LOT_A, LOT_B)
        repriced = {**LOT_A, "priceYen": 475_000}
        for candidate in (
            edition(DAY_2, LOT_A, LOT_A), edition(DAY_2, LOT_B, LOT_A),
            edition(DAY_1, repriced, LOT_B), edition("2026-11-31", repriced, LOT_B),
            edition(DAY_2, {**LOT_A, "areaSqm": "260.00"}, LOT_B),
            edition(DAY_2, {**LOT_A, "priceYen": ""}, LOT_B),
            edition(DAY_2, {**LOT_A, "unused": "synthetic private field"}, LOT_B),
            {**edition(DAY_2, repriced, LOT_B), "sourceSha256": "invalid"},
        ):
            with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                release(LAND, manifest(LAND, first, candidate))
        with self.assertRaises(ValueError):
            release(CONDO, manifest(CONDO, edition("2026-12-29", *CONDO_ROWS)))


if __name__ == "__main__":
    unittest.main()
