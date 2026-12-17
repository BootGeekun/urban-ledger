from datetime import date, datetime, timezone
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from insights import project_precedent as precedent
from insights.project_tables import check_table


OPENING = {"date": "2020-09-12", "operator": "架空鉄道", "line": "試験線", "stations": ["試験駅"]}
DUMMY_SOURCE = "https://example.test/source"
YEARS = range(2015, 2026)


def history(first, base, last, distance, station=0):
    prices = [first] * 5 + [base] * 5 + [last]
    return [(value, distance, (135.0, 35.0), station) for value in prices]


def profiles(code, group, *, name="試験駅", line="試験線", first_year=2020):
    fields = {
        "S12_001": name, "S12_001c": code, "S12_001g": group, "S12_002": "架空鉄道", "S12_003": line,
    }
    for year in range(2011, 2025):
        offset = 6 + (year - 2011) * 4
        values = (1, 1, None, 10000) if year >= first_year else (3, 4, None, None)
        fields.update({f"S12_{offset + i:03d}": value for i, value in enumerate(values)})
    return {"properties": fields, "geometry": {"coordinates": [[135.0, 35.0], [135.001, 35.001]]}}


class ProjectPrecedentTest(unittest.TestCase):
    def test_index_uses_anchor_year_and_closed_panel_but_change_is_calculated_at_each_site(self):
        near = [history(50, 100, 120, distance) for distance in (500, 600, 700)]
        near += [history(100, 100, 120, distance) for distance in (725, 750, 800)]
        ring = [history(200, 200, 220, 1300) for _ in range(5)]
        table = precedent._table(near + ring + [history(50, 100, 200, 950)], date(2020, 9, 12), YEARS,
                                  "試験線", ("試験駅",), [DUMMY_SOURCE])
        self.assertEqual(table["id"], "precedent_land")
        self.assertEqual(table["periods"], list(map(str, YEARS)))
        self.assertEqual(table["series"][0]["counts"], [6] * 11)
        self.assertEqual(table["series"][0]["values"][0], 75.0)
        self.assertEqual(table["series"][0]["values"][5], 100.0)
        self.assertIn("新駅近くで+50.00%", table["summary"])
        self.assertIn("それぞれ+20.00%、+10.00%", table["summary"])
        self.assertIn("600m以内は2地点で集計値なし", table["summary"])
        self.assertIn("1,000m以内は+20.00%（7地点）", table["summary"])
        self.assertIsNone(precedent._table(near[:4] + ring, date(2020, 9, 12), YEARS, "試験線", ("試験駅",), []))

    def test_requires_stable_distance_band_and_excludes_gap_in_the_buffer(self):
        near = [history(100, 110, 120, 800) for _ in range(5)]
        near[-1][2] = (100, 801, (135.0, 35.0), 0)
        ring = [history(100, 110, 120, 1300) for _ in range(5)]
        buffer = [history(100, 110, 120, 1050)]
        self.assertIsNone(precedent._table(near + ring + buffer, date(2020, 9, 12), YEARS,
                                          "試験線", ("試験駅",), []))

    def test_each_station_is_excluded_from_both_bands_only_above_minimum(self):
        near = [history(100, 100, 130, 700, 0) for _ in range(5)]
        near += [history(100, 100, 110, 700, 1) for _ in range(5)]
        ring = [history(100, 100, 115, 1300, 0) for _ in range(5)]
        ring += [history(100, 100, 120, 1300, 1) for _ in range(5)]
        self.assertCountEqual(precedent._station_sensitivity(near, ring, 5, 10), [-10, 15])
        self.assertEqual(precedent._station_sensitivity(near, ring[:-1], 5, 10), [15])
        table = precedent._table(near + ring, date(2020, 9, 12), YEARS, "試験線", ("試験駅", "試験第二駅"), [])
        self.assertIn("差が-10.00〜+15.00ポイントでした（2通り）", table["summary"])

    def test_site_renumbering_allowed_but_double_claimants_moves_and_use_changes_are_excluded(self):
        previous = ("11101", "000", "001")
        renumbered, other = ("11101", "000", "002"), ("11101", "000", "003")
        old_observation = (100, 400, (135.0, 35.0))
        new_observation = (200, 409, (135.0001, 35.0))
        panel = {previous: [old_observation]}
        self.assertEqual(precedent._advance(panel, {renumbered: new_observation}, {renumbered: (previous, 1000)}),
                         {renumbered: [old_observation, new_observation]})
        self.assertEqual(precedent._advance(panel, {renumbered: new_observation},
                                           {renumbered: (previous, 1000), other: (previous, 1000)}), {})
        far = (200, 430, (135.002, 35.0))
        self.assertEqual(precedent._advance(panel, {renumbered: far}, {renumbered: (previous, 1000)}), {})
        use_changed = ("11101", "005", "002")
        self.assertEqual(precedent._advance(panel, {use_changed: new_observation}, {use_changed: (previous, 1000)}), {})

    def test_station_identity_uses_operator_line_code_and_the_first_observation(self):
        raw = Path(self.enterContext(TemporaryDirectory()))
        meta = {"archive": "test.zip", "archiveSha256": "test-sha", "years": list(range(2011, 2025))}
        (raw / "manifest.json").write_text(json.dumps(meta))
        correct = profiles("000001", "000001")
        same_name_other_line = profiles("000002", "000002", line="他線", first_year=2011)
        existing_transfer = profiles("000002", "000001", line="他線", first_year=2011)
        same_identity = profiles("000003", "000003")
        before_opened = profiles("000001", "000001", first_year=2019)
        self.addCleanup(patch.stopall)
        read = patch.object(precedent, "read_station_features").start()
        checks = [
            ([correct, same_name_other_line], 1), ([correct, existing_transfer], 0),
            ([correct, same_identity], 0), ([before_opened], 0),
        ]
        for features, expected in checks:
            with self.subTest(features=len(features), expected=expected):
                read.return_value = features
                shapes = precedent._station_shapes(raw, meta, date(2020, 9, 12), "架空鉄道", "試験線", ("試験駅",))
                self.assertEqual(len(shapes), expected)

    def test_before_anchor_is_strictly_before_opening_and_uncovered_windows_skip_raw_access(self):
        ledger = SimpleNamespace(root=Path("data/published"), manifest=lambda dataset: {
            "from": "2007", "through": "2026", "source": DUMMY_SOURCE, "license": DUMMY_SOURCE, "licenses": [],
        })
        with patch.object(precedent, "_station_shapes", return_value=[[[135.0, 35.0], [135.001, 35.001]]]) as station:
            with patch.object(precedent, "_archives", return_value=[]) as archive:
                with patch.object(precedent, "_panel", return_value=[]):
                    self.assertEqual(precedent.precedent_comparisons(ledger, {**OPENING, "date": "2020-01-01"}), [])
                    self.assertEqual(list(archive.call_args.args[2]), list(range(2014, 2025)))
                    self.assertEqual(precedent.precedent_comparisons(ledger, {**OPENING, "date": "2018-09-01"}), [])
                    self.assertEqual(precedent.precedent_comparisons(ledger, {**OPENING, "date": "2022-09-01"}), [])
        self.assertEqual(station.call_count, 1)

    def test_public_comparison_passes_the_report_table_contract(self):
        ledger = SimpleNamespace(root=Path("data/published"), manifest=lambda dataset: {
            "from": "2007", "through": "2026", "source": DUMMY_SOURCE, "license": DUMMY_SOURCE,
            "licenses": [], "credit": "架空の出典表記",
        })
        panel = [history(100, 110, 120, 800) for _ in range(5)]
        panel += [history(100, 110, 120, 1300) for _ in range(5)]
        with patch.object(precedent, "_station_shapes", return_value=[[[135.0, 35.0], [135.001, 35.001]]]), \
                patch.object(precedent, "_archives", return_value=[]), \
                patch.object(precedent, "_panel", return_value=panel):
            table, = precedent.precedent_comparisons(ledger, OPENING)
        check_table(table, datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(table["unit"], "指数（2020年＝100）")

    def test_bad_opening_date_and_duplicate_names_are_rejected(self):
        for opening in ({**OPENING, "date": "20200912"}, {**OPENING, "date": "2020-02-31"},
                        {**OPENING, "stations": ["Ａ駅", "A駅"]}, {**OPENING, "stations": []}):
            with self.subTest(opening=opening), self.assertRaises(ValueError):
                precedent._opening(opening)

    def test_raw_edition_must_have_exactly_one_matching_published_hash(self):
        entries = [(Path("sample.zip"), {"year": 2020, "valuation_date": "2020-01-01", "sha256": "source-sha"})]
        matching = {"year": 2020, "archiveSha256": "source-sha"}
        with patch.object(precedent, "archived_sources", return_value=(entries, {}, {})):
            self.assertEqual(precedent._archives(Path("raw"), {"yearlyVerification": [matching]}, range(2020, 2021)), entries)
            for rows in ([], [matching, {**matching, "archiveSha256": "different-sha"}]):
                with self.subTest(rows=rows), self.assertRaisesRegex(ValueError, "adopted edition differ"):
                    precedent._archives(Path("raw"), {"yearlyVerification": rows}, range(2020, 2021))


if __name__ == "__main__":
    unittest.main()
