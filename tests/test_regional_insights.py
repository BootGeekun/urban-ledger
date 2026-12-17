from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import publish_regional_insights as publication
import verify_public_data
from insights import readings, context
from insights.inputs import DATASETS, Ledger, check_manifest
from insights.model import Analysis, check_fact, valid_period
from insights.retained import RetainedInputs
from publish_retail_rent import json_bytes


CITY = {"areaCode": "27127", "areaName": "大阪市北区", "parent": "27100", "prefectureName": "大阪府"}


class ReadingTests(unittest.TestCase):
    def setUp(self):
        self.a = Analysis(CITY, None)

    def add(self, key, values, period="2025-01-01/2026-01-01", **scope):
        self.a.add(key, "retail-rent" if key.startswith("rent_") else "resident-registry",
                   period, "大阪市の調査地区" if scope else "区の根拠", values, "人",
                   sources=["https://example.org/source"], **scope)

    def test_unavailable_is_not_zero_or_a_guess(self):
        page = readings.render(self.a)
        publication.check_area(page, "27127", CITY)
        self.assertTrue(all(value is None for value in page["readings"].values()))
        self.add("condo_starts", {"before": 0, "after": 0, "delta": 0}, "2024/2025")
        self.assertIn("0戸", readings.render(self.a)["readings"]["buy"]["title"])

    def test_local_home_and_ancestor_trend_are_distinct(self):
        self.add("housing_rent", {"value": 75000}, "2023-10-01")
        self.add("rent_change", {"after": 6375, "percent": 2.18, "delta": 136}, "2025-10/2026-10",
                 area_code="27100", area_name="大阪市")
        page = readings.render(self.a)
        move = page["readings"]["move"]
        self.assertEqual(move["evidence"], ["housing_rent", "rent_change"])
        self.assertIn("75,000円", move["title"])
        self.assertIn("大阪市の調査地区", move["body"])
        self.assertIn("大阪市北区単独", move["caution"])
        self.assertIn("3.3㎡", move["body"])
        self.a.mark("housing_rent_small_base")
        self.a.facts["housing_rent"]["text"] = "支払家賃75,000円"
        move = readings.render(self.a)["readings"]["move"]
        self.assertNotIn("75,000", str(move))
        self.assertIn("100戸以下", move["body"])
        self.assertEqual(["housing_rent"], move["evidence"])

    def test_weak_rental_supply_change_does_not_become_a_headline(self):
        self.add("population", {"delta": -12, "after": 100})
        self.add("households", {"delta": 3, "after": 51})
        self.add("household_size", {"before": 2.2, "after": 1.96, "delta": -0.24})
        self.add("rental_starts", {"before": 1, "after": 2, "delta": 1}, "2024/2025")
        page = readings.render(self.a)
        self.assertIn("1.96人", page["readings"]["common"]["body"])
        self.assertNotIn("rental_starts_up_population_down", page["signals"])
        self.a.facts["rental_starts"]["values"] = dict(before=200, after=210, delta=10)
        self.assertIn("rental_starts_up_population_down", readings.render(self.a)["signals"])
        self.a.signals.clear()
        self.a.facts["rental_starts"]["period"] = "2023/2024"
        self.assertIsNone(readings.render(self.a)["readings"]["land"])

    def test_two_month_claim_includes_its_comparators_without_claiming_the_whole_streak(self):
        self.a.ledger = type("Citations", (), {"sources": lambda *_: ["https://example.org/"]})()
        def series(month, count, price, unit):
            return ["", "condo", "contract", month, count, price, unit, None, None]
        rows = [series(f"2025-{month:02}", 20, 3000, 30) for month in range(9, 12)]
        rows += [series(f"2026-{month:02}", 15, 2400, 38) for month in range(9, 12)]
        context._series(self.a, "reins-kinki", {r[3]: r for r in rows}, "condo", "contract", "2026-11")
        page = readings.render(self.a)
        self.assertEqual(page["evidence"][0]["values"]["previousMonthAfterCount"], 15)
        sell, buy = (page["readings"][purpose] for purpose in ("sell", "buy"))
        self.assertIn("当月と前月", sell["body"])
        self.assertNotIn("2か月連続", sell["body"])
        self.assertIn("平均総額は低下", buy["title"])
        self.assertIn("2,400万円", buy["body"])

    def test_unknown_fields_bad_units_periods_unbound_claims_and_other_areas_are_rejected(self):
        for malformed in ("2025-02-29", "2027/2026", "2025-01/2025", "2026-13", "2026\n", "令和7年"):
            self.assertFalse(valid_period(malformed))
        self.assertTrue(valid_period("2024-02-29"))
        self.add("population", {"after": 100})
        fact = self.a.facts["population"]
        for violation in (dict(areaCode="27100"), dict(unit=" "), dict(values={"constructor": 1}),
                          dict(values={"after": True}), dict(sources=["https://user:pass@example.org"]),
                          dict(areaName="無関係"), dict(sources=["javascript:alert(1)"])):
            with self.assertRaises(ValueError):
                check_fact({**fact, **violation}, CITY)
        page = readings.render(self.a)
        for violation in (dict(method="ai"), dict(privateDraft="private"), dict(evidence=[fact, fact])):
            with self.assertRaises(ValueError):
                publication.check_area({**page, **violation}, "27127", CITY)
        page["readings"]["common"] = dict(evidence=["unpublished"], title="仮", body="文", next="次", caution="")
        with self.assertRaises(ValueError):
            publication.check_area(page, "27127", CITY)

    def test_invalid_list_and_malformed_inventory_fail_before_writes(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.json"
            for items in (["27000"], ["27127", "27127"], ["27127", "01100"], ["../"], [12345]):
                path.write_bytes(json_bytes({"schemaVersion": 1, "withdrawn": items}))
                with self.assertRaises(ValueError):
                    publication.withdrawals(path)
            with self.assertRaises(ValueError):
                publication.inventory(path.parent)
            with self.assertRaises(ValueError):
                check_manifest("regional-insights", {"dataset": "regional-insights", "version": "invalid"})

    def test_corrected_input_guard_is_included_only_for_relevant_work(self):
        for name in (*DATASETS, "land-prices", "land-station"):
            self.assertIn(publication.DATASET, verify_public_data.include_reading_guard((name,)))
        self.assertEqual(verify_public_data.include_reading_guard(("project-history",)), ("project-history",))
        self.assertEqual(verify_public_data.include_reading_guard(verify_public_data.CHECKS), verify_public_data.CHECKS)


class EditionTests(unittest.TestCase):
    """Exercise the real reader on a small slice, without writing to the repository."""
    def setUp(self):
        self.dir = Path(self.enterContext(TemporaryDirectory())) / "publication"
        self.ledger = Ledger(publication.ROOT)
        cities = publication.regions(self.ledger)
        self.focus = {code: cities[code] for code in ("27127", "27128", "01227")}
        self.enterContext(patch.object(publication, "regions", return_value=self.focus))
        self.built = publication.build(self.ledger, [], self.dir, update=True)

    def test_rebuild_writes_only_changes_withdrawals_can_outlive_their_geography(self):
        path = self.dir / "areas/27127.json"
        other = self.dir / "areas/01227.json"
        old = other.stat().st_mtime_ns
        self.assertEqual(self.built["changed"], 3)
        self.assertEqual(self.built["citationCoverage"]["status"], "initial")
        again = publication.build(self.ledger, [], self.dir, update=True)
        self.assertEqual(again["changed"], 0)
        self.assertFalse(again["catalogChanged"])
        self.assertEqual(self.built["version"], again["version"])
        self.assertEqual(again["citationCoverage"]["rows"]["people"], {"current": 3, "previous": 3, "lost": []})
        removed = publication.build(self.ledger, ["22131", "27127"], self.dir, update=True)
        self.assertEqual((removed["removed"], removed["withdrawn"], removed["retiredWithdrawals"]), (1, 1, 1))
        self.assertEqual(removed["citationCoverage"]["rows"]["people"], {"current": 2, "previous": 3, "lost": []})
        self.assertFalse(path.exists())
        self.assertEqual(other.stat().st_mtime_ns, old)
        self.assertNotEqual(again["version"], removed["version"])
        with self.assertRaises(ValueError):
            publication.verify_retained(self.ledger, [], self.dir)
        self.assertEqual(publication.build(self.ledger, [], self.dir, update=True)["changed"], 1)
        self.assertEqual(self.built["version"], publication.verify_retained(self.ledger, [], self.dir)["version"])

    def test_checksum_failure_and_input_removal_cannot_be_treated_as_unchanged(self):
        (self.dir / "areas/27127.json").write_bytes(b"{}\n")
        with self.assertRaises(ValueError):
            publication.verify_retained(self.ledger, [], self.dir)
        source = self.ledger.manifest("resident-registry")
        source["sha256"]["27127"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "Checksum"):
            publication.build(self.ledger, [], self.dir)

    def test_append_passes_but_a_correction_in_the_same_update_rejects_stale_text(self):
        # Mock the already authenticated reader's next delivery, never edit the checked-in source.
        read = self.ledger.area
        before = self.ledger.manifest("retail-rent")
        next_month = context._month(before["through"], 1)
        before.update(version="8" * 64, through=next_month)
        correction = False

        def advanced(dataset, code):
            doc = deepcopy(read(dataset, code))
            if dataset == "retail-rent" and code == "27100" and doc:
                if correction:
                    doc["values"][-1] += 100
                doc["months"].append(next_month)
                doc["values"].append(6000)
            return doc

        with patch.object(self.ledger, "area", side_effect=advanced):
            result = publication.verify_retained(self.ledger, [], self.dir)
            self.assertEqual(result["updatedSources"], ["retail-rent"])
            correction = True
            with self.assertRaisesRegex(ValueError, "27127"):
                publication.verify_retained(self.ledger, [], self.dir)
            corrected = publication.build(self.ledger, [], self.dir, update=True)
            self.assertEqual(corrected["changed"], 2)
            self.assertFalse(publication.verify_retained(self.ledger, [], self.dir)["catalogChanged"])

    def test_new_market_area_and_new_series_do_not_change_the_previous_edition(self):
        market = "reins-east"
        read = self.ledger.area
        header = self.ledger.manifest(market)
        next_month = context._month(header["through"], 1)
        header.update(version="7" * 64, through=next_month)

        def added(dataset, code):
            if dataset == market and code == "01227":
                return {"name": self.focus[code]["areaName"], "columns": context.COLUMNS,
                        "frequency": "month", "through": next_month,
                        "rows": [["", "condo", "contract", next_month, 15, 1200, 24, 19, 50]]}
            return read(dataset, code)

        with patch.object(self.ledger, "area", side_effect=added):
            result = publication.verify_retained(self.ledger, [], self.dir)
            self.assertEqual(result["updatedSources"], [market])
            self.assertEqual(publication.build(self.ledger, [], self.dir)["changed"], 1)

    def test_source_credit_and_terms_need_recognition_even_if_numbers_are_unchanged(self):
        header = self.ledger.manifest("resident-registry")
        original = header.copy()
        for field in ("terms", "credit"):
            with self.subTest(field=field):
                header.update(original)
                header.update(version="7" * 64)
                header[field] += "-revised"
                with self.assertRaisesRegex(ValueError, "resident-registry"):
                    publication.verify_retained(self.ledger, [], self.dir)

    def test_cutoffs_never_create_an_imaginary_old_edition(self):
        periods = publication.metadata(self.ledger, [])["sourcePeriods"]
        with self.assertRaises(ValueError):
            RetainedInputs(self.ledger, {**periods, "urban-redevelopment": "1980-01-01"})
        with self.assertRaises(ValueError):
            RetainedInputs(self.ledger, {**periods, "retail-rent": "9999-12"})
