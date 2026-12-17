from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from insights import basis
from publish_land_prices import package_area_release
from publish_retail_rent import write_flat


META = {"schemaVersion": 1, "dataset": "regional-insights", "method": "template"}


def page(code, **citations):
    ids = {name for keys in citations.values() for name in keys}
    readings = dict.fromkeys(("common", "sell", "buy", "move", "land"))
    readings.update({k: {"evidence": v} for k, v in citations.items()})
    return {**META, "areaCode": code, "signals": [], "readings": readings,
            "evidence": [{"areaCode": code, "id": key, "values": {"value": 50000}} for key in sorted(ids)]}


class CitationTests(unittest.TestCase):
    def setUp(self):
        self.target = Path(self.enterContext(TemporaryDirectory()))
        self.current = self.target / "current.json"

    def install(self, **pages):
        manifest, files = package_area_release(META, pages)
        write_flat(self.target, manifest, files)
        self.paths = {code: self.target / "areas" / f"{code}.json" for code in files}

    def report(self, **pages):
        _, files = package_area_release(META, pages)
        return basis.summarize(files, self.current, self.paths)

    def test_equal_totals_can_hide_a_local_fallback(self):
        self.install(**{"27127": page("27127", sell=["condo_contract"]), "13121": page("13121")})
        result = self.report(**{"27127": page("27127", sell=["land_level"]),
                                "13121": page("13121", sell=["condo_contract"])})
        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["rows"]["condo"], {"previous": 1, "current": 1, "lost": ["27127"]})
        self.assertEqual(result["rows"]["level"], {"previous": 0, "current": 1, "lost": []})
        self.assertIn("成約単価 | 1 | 1 | 1（27127）", basis.markdown(result))

    def test_count_only_cited_local_evidence_for_the_correct_purpose(self):
        city = page("27127", sell=["condo_contract"], buy=["condo_starts"],
                    move=["rent_change", "housing_rent_50_69"])
        city["evidence"].append({"areaCode": "27127", "id": "vacancy"})
        for row in city["evidence"]:
            if row["id"] == "rent_change":
                row["areaCode"] = "27100"
        self.assertEqual(basis.cited(city), {"condo", "starts", "rent50"})
        city["signals"].append("housing_rent_small_base")
        self.assertEqual(basis.cited(city), {"condo", "starts"})
        city = page("27127", common=["population"], sell=["land_price"], move=["housing_rent"])
        self.assertEqual(basis.cited(city), {"rent"})

    def test_a_different_floor_area_is_not_a_continuation_of_the_prior_rent(self):
        self.install(**{"27127": page("27127", move=["housing_rent"])})
        city = page("27127", move=["housing_rent_50_69"])
        rows = self.report(**{"27127": city})["rows"]
        self.assertEqual(rows["rent"], {"previous": 1, "current": 0, "lost": ["27127"]})
        self.assertEqual(rows["rent50"], {"previous": 0, "current": 1, "lost": []})
        city["evidence"][0]["values"]["value"] = 0
        self.assertEqual(basis.cited(city), set())

    def test_broken_prior_edition_never_implies_zero_previous_coverage(self):
        city = page("27127", sell=["condo_contract"])
        for failure in ("checksum", "identity", "missing_catalog", "inventory"):
            with self.subTest(failure=failure):
                self.install(**{"27127": page("13121") if failure == "identity" else city})
                if failure == "checksum":
                    self.paths["27127"].write_bytes(b"{}")
                if failure == "missing_catalog":
                    self.current.unlink()
                if failure == "inventory":
                    self.paths.clear()
                result = self.report(**{"27127": city})
                self.assertEqual(result["status"], "unavailable")
                self.assertEqual(result["rows"]["condo"], {"current": 1})
                self.assertIn("増減は未確認", basis.markdown(result))
                self.assertIn("成約単価 | — | 1 | —", basis.markdown(result))

    def test_limit_only_the_displayed_sample_and_track_whole_area_removals_separately(self):
        codes = [f"131{i:02d}" for i in range(1, 8)]
        self.install(**{code: page(code, buy=["condo_contract"]) for code in reversed(codes)})
        result = self.report(**{code: page(code) for code in codes[:-1]})
        self.assertEqual(result["rows"]["buyCondo"], {"previous": 7, "current": 0, "lost": codes[:-1]})
        text = basis.markdown(result)
        self.assertIn("6（13101、13102、13103、13104、13105 ほか）", text)
        self.assertNotIn("13106", text)
