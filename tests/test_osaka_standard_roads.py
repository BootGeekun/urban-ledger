import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from fetch_osaka_standard_roads import read_listing
import publish_osaka_standard_roads as roads
from publish_retail_rent import verify_flat


class OsakaStandardRoadsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.release, cls.payloads = roads.build_release(roads.RAW)
        cls.areas = {code: json.loads(payload) for code, payload in cls.payloads.items()}

    def test_published_coverage_and_hashes(self):
        verify_flat(roads.PUBLISHED, self.release, self.payloads)
        self.assertEqual(self.release["baseFiscalYear"], 2024)
        self.assertEqual(self.release["years"], [2024, 2025, 2026])
        self.assertEqual(self.release["unit"], "円/㎡")
        self.assertEqual(self.release["license"], roads.LICENSE)
        self.assertEqual(len(self.areas), 24)
        self.assertEqual(self.release["verification"]["siteCount"], 3092)
        self.assertLess(max(map(len, self.payloads.values())), 512 * 1024)

    def test_kita_commercial_site_uses_thousand_yen_source(self):
        ward = self.areas["27127"]
        self.assertEqual(ward["areaName"], "北区")
        self.assertTrue(ward["source"].endswith("/51.pdf"))
        self.assertEqual(len(ward["sites"]), 189)
        self.assertEqual(ward["sites"][0], {
            "siteNumber": 1,
            "useDistrict": "高商Ⅰ",
            "address": "角田町21番外",
            "baseRoadValue": 18_830_000,
            "annual": [
                {"year": year, "adjustmentRate": 100.0, "roadValue": 18_830_000}
                for year in (2024, 2025, 2026)
            ],
        })

    def test_higashisumiyoshi_adjustment_applies_directly_to_original_base(self):
        ward = self.areas["27121"]
        site = ward["sites"][40]
        self.assertEqual((site["siteNumber"], site["address"], site["useDistrict"]), (41, "住道矢田8丁目43番3", "普住"))
        self.assertEqual(site["baseRoadValue"], 76_000)
        self.assertEqual(site["annual"], [
            {"year": 2024, "adjustmentRate": 99.1, "roadValue": 75_316},
            {"year": 2025, "adjustmentRate": 98.2, "roadValue": 74_632},
            {"year": 2026, "adjustmentRate": 98.2, "roadValue": 74_632},
        ])
        ward_checks = self.release["verification"]["wards"]
        self.assertEqual({ward["source"] for ward in ward_checks.values()},
                         {area["source"] for area in self.areas.values()})
        for code, ward in ward_checks.items():
            self.assertEqual(ward["source"], self.areas[code]["source"])
        self.assertEqual(sum(ward["adjustedSiteCount"] for ward in ward_checks.values()), 16)
        self.assertEqual(sum(ward["varyingSiteCount"] for ward in ward_checks.values()), 11)

    def test_detects_wrong_ward_or_unexpected_source_columns(self):
        text = roads.pdf_text((roads.RAW / "51.pdf").read_bytes())
        with self.assertRaisesRegex(ValueError, "unexpected title, columns, units"):
            roads.read_sites(text, "中央区", 2024, [2024, 2025, 2026])
        with self.assertRaisesRegex(ValueError, "unexpected title, columns, units"):
            roads.read_sites(text, "北区", 2024, [2024, 2025])
        broken = text.replace("18,830", "-", 1)
        with self.assertRaisesRegex(ValueError, "unexpected row"):
            roads.read_sites(broken, "北区", 2024, [2024, 2025, 2026])

    def test_detects_modified_retained_pdf(self):
        source = json.loads((roads.RAW / "manifest.json").read_bytes())
        entry = source["guide"]
        original = (roads.RAW / entry["file"]).read_bytes()
        with TemporaryDirectory() as temporary:
            raw_dir = Path(temporary)
            (raw_dir / entry["file"]).write_bytes(original[:-2] + b"!\n")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                roads.archive_file(raw_dir, entry, guide=True)

    def test_acquisition_checks_license_on_the_relevant_attachment_block(self):
        source = json.loads((roads.RAW / "manifest.json").read_bytes())
        links = '\n'.join(
            f'<a href="{entry["url"]}">{entry["areaName"]}(PDF形式)</a>' for entry in source["wards"]
        )
        page = f"""
            <meta property="og:title" content="固定資産税路線価及び標準宅地一覧表" />
            <div class="page_day01"><p>2026年4月1日</p></div>
            <h2>令和6基準年度分</h2>
            <div class="mol_attachfileblock">
                <strong>区別の標準宅地一覧</strong>
                <a href="{source["guide"]["url"]}">標準宅地一覧表のみかた(PDF形式)</a>
                {links}
                <ul class="mol_ccbytop"><li><a href="{roads.LICENSE}">CC</a></li></ul>
            </div>
        """
        updated_on, base_year, guide, wards = read_listing(page.encode())
        self.assertEqual((updated_on, base_year, guide), ("2026-04-01", 2024, source["guide"]["url"]))
        self.assertEqual(wards["北区"], roads.ATTACHMENTS + "51.pdf")
        misplaced = page.replace('class="mol_ccbytop"', 'class="other"')
        with self.assertRaisesRegex(ValueError, "Missing CC BY 4.0"):
            read_listing(misplaced.encode())


if __name__ == "__main__":
    unittest.main()
