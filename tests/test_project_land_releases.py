from decimal import Decimal
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from insights import project_land_releases as releases


CODE = "23100"
WARD = "23111"
NEIGHBOR = "23112"
OUTSIDE = "23201"
TARGET = "試験"
OTHER = "別駅"
CHECKSUM = "f" * 64
COORDINATES = (136.9, 35.1)


def entry(year):
    return {
        "year": year, "valuation_date": f"{year}-01-01", "sha256": CHECKSUM,
        "source_url": f"https://example.com/L01-{year}.zip", "product_specification_version": "4.0",
        "geojson_member": f"L01-{year}.geojson",
    }


def feature(number, predecessor, *, transport=TARGET, use="000", previous_use="000", price=1017, prior=1000):
    properties = {
        "L01_001": WARD, "L01_002": use, "L01_003": number,
        "L01_004": WARD if predecessor else "_", "L01_005": previous_use, "L01_006": predecessor or "_",
        "L01_007": 2026, "L01_008": price, "L01_009": Decimal("1.7") if predecessor else None,
        "L01_010": 2 if predecessor else 4, "L01_048": transport,
        "L01_061": "0" * 42 + ("11" if predecessor else "01"), "L01_104": prior if predecessor else 0,
        "L01_105": price,
    }
    return {"properties": properties, "geometry": {"type": "Point", "coordinates": COORDINATES}}


class Ledger:
    root = Path("example/published")
    land = {"through": "2026", "asOf": "2026-01-01", "version": "test", "archiveSha256": CHECKSUM,
            "archiveSource": entry(2026)["source_url"]}
    context = {"landAsOf": "2026-01-01", "landPointsVersion": "test", "landArchiveSha256": CHECKSUM,
               "archiveSha256": CHECKSUM, "source": "https://example.com/S12", "radiusM": 1000,
               "license": releases.LICENSE}

    def __init__(self):
        self.used = {}

    def manifest(self, dataset):
        self.used.setdefault(dataset, {"files": {}})
        return self.land if dataset == releases.LAND else self.context

    def catalog(self):
        return [{"areaCode": CODE, "areaName": "試験市"}, {"areaCode": WARD, "areaName": "試験市試験区"}]


class ProjectLandReleasesTest(unittest.TestCase):
    def test_validates_continuity_and_uses_current_use_and_transport(self):
        current = {(WARD, "005", "002"): 1017, (WARD, "000", "005"): 1017}
        previous = {(WARD, "000", "001"): 1000}
        rows = [feature("002", "001", use="005", transport=" 試験駅 "), feature("005", None)]
        with patch.object(releases, "point_features", return_value=rows):
            result = releases._release_points(Path("test"), entry(2026), current, previous)
        self.assertEqual(result[WARD], [("005", TARGET, COORDINATES, Decimal("1.7"))])

    def test_2021_uses_its_own_transport_column_and_exact_predecessor_price(self):
        site, earlier = (WARD, "000", "003"), (WARD, "000", "002")
        fields = {"L01_021": WARD, "L01_001": "000", "L01_002": "003", "L01_005": "2021",
                  "L01_006": "100123", "L01_045": TARGET, "L01_048": OTHER}
        rows = [{"properties": fields, "geometry": {"type": "Point", "coordinates": COORDINATES}}]
        with patch.object(releases, "point_features", return_value=rows) as read:
            result = releases._release_points(Path("test"), entry(2021), {site: 100123}, {earlier: 100000},
                                             {site: (earlier, 1)})
        self.assertEqual(result[WARD], [("000", TARGET, COORDINATES, Decimal("0.123"))])
        self.assertEqual(read.call_args.args[1], "L01-21.geojson")

    def test_rejects_unknown_or_duplicate_predecessor_and_dbf_price_mismatch(self):
        current = {(WARD, "000", "001"): 1017, (WARD, "000", "002"): 1017}
        previous = {(WARD, "000", "005"): 1000}
        for rows, prices, prior, error in (
            ([feature("001", "005"), feature("002", "005")], current, previous, "same predecessor"),
            ([feature("001", "005")], current, {(WARD, "000", "005"): 990}, "previous ZIP price"),
            ([feature("001", "005")], {**current, (WARD, "000", "001"): 1100}, previous, "DBF/GeoJSON"),
            ([feature("001", "005")], current, previous, "point coverage"),
        ):
            with self.subTest(error=error), patch.object(releases, "point_features", return_value=rows):
                with self.assertRaisesRegex(ValueError, error):
                    releases._release_points(Path("test"), entry(2026), prices, prior)

    def test_uses_yearly_composition_and_keeps_missing_years_blank(self):
        ledger = Ledger()
        target_2026 = ("000", TARGET, COORDINATES, Decimal("10.00"))
        peer_2026 = ("000", OTHER, COORDINATES, Decimal("2.00"))
        target_2024 = ("000", TARGET, COORDINATES, Decimal("3.21"))
        peer_2024 = ("000", OTHER, COORDINATES, Decimal("1.00"))
        rows = {
            2026: {WARD: [target_2026] * 3 + [peer_2026] * 3},
            2024: {WARD: [target_2024] * 2 + [peer_2024] * 3,
                   NEIGHBOR: [target_2024], OUTSIDE: [target_2026] * 10},
        }
        cache = SimpleNamespace(entries={year: (Path("test"), entry(year)) for year in (2023, 2024, 2025, 2026)},
                                rows_for=rows.get, stations_for=Mock())
        with patch.dict(releases._CACHE, {ledger: cache}), patch.object(releases, "_station_groups", return_value={"1"}):
            table, = releases.release_land_comparisons(ledger, CODE, f"{TARGET}駅", years=3)
            ward, = releases.release_land_comparisons(ledger, WARD, TARGET, years=3)
        self.assertEqual(table["periods"], ["2024", "2025", "2026"])
        self.assertEqual(table["series"], [
            {"label": f"{TARGET}駅が最寄り", "values": [3.21, None, 10.0], "counts": [3, None, 3]},
            {"label": "試験市内のその他", "values": [1.0, None, 2.0], "counts": [3, None, 3]},
        ])
        self.assertIsNone(ward["series"][0]["values"][0])
        self.assertEqual(ward["series"][0]["counts"][0], 2)
        self.assertIn("https://example.com/L01-2023.zip", table["sources"])
        self.assertEqual(ledger.used[releases.LAND]["files"]["L01-2023"], CHECKSUM)

    def test_annual_station_presence_cannot_link_two_distinct_same_named_groups(self):
        ledger = Ledger()
        p1, p2 = (136.9, 35.1), (136.1, 35.1)
        sample = lambda pos: [("000", TARGET, pos, Decimal(2)), ("000", OTHER, pos, Decimal(1))] * 3
        rows = {2025: {WARD: sample(p1)}, 2026: {WARD: sample(p2)}}
        cache = SimpleNamespace(entries={year: (Path("test"), entry(year)) for year in (2024, 2025, 2026)},
                                rows_for=rows.get, stations_for=Mock())
        with patch.dict(releases._CACHE, {ledger: cache}), patch.object(
            releases, "_station_groups", side_effect=lambda pos, *_: {"1" if pos == p1 else "2"},
        ):
            self.assertEqual(releases.release_land_comparisons(ledger, WARD, TARGET, years=2), [])

    def test_reuses_the_verified_zip_and_rows_across_queries(self):
        entries = {year: (Path("test"), entry(year)) for year in (2024, 2025, 2026)}
        with patch.object(releases, "_archive_inventory", return_value=entries), patch.object(
            releases, "dbf_prices", return_value={},
        ) as verify, patch.object(releases, "_release_points", return_value={}) as read:
            cache = releases._ArchiveCache(Path("raw"))
            cache.rows_for(2026)
            cache.rows_for(2025)
            cache.rows_for(2026)
        self.assertEqual([call.args[1]["year"] for call in verify.call_args_list], [2026, 2025, 2024])
        self.assertEqual([call.args[1]["year"] for call in read.call_args_list], [2026, 2025])


if __name__ == "__main__":
    unittest.main()
