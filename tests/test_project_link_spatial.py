"""Compound locations must preserve the granularity and role of each address."""
import json
import unittest

from project_link_fixture import ROOT, frozen_inventory
from project_links.geography import Geography
from project_links.provider import request_id
from project_links.report import build_report
from project_links.spatial import check_sections, sections


class Votes:
    def __init__(self, *readings, edit=None):
        self.readings = iter(readings)
        self.edit = edit or {}
        self.orders = []

    def vote(self, case_id, role, payload):
        candidates = json.loads(payload["input"])["candidates"]
        self.orders.append((role, list(candidates)))
        answer = {key + "Quote": value["quote"] for key, value in candidates.items()}
        answer.update(zip(sorted(candidates), next(self.readings), strict=True))
        return {"status": "saved", "answer": {**answer, **self.edit},
                "requestId": request_id(case_id, role, payload)}


class SpatialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = frozen_inventory()
        cls.geo = Geography(ROOT)

    def report(self, key, votes):
        row = self.data["records"][key]
        report = build_report({**self.data, "records": {key: row}}, votes)
        [decision] = report["locationDecisions"]
        for link in decision.get("links", []):
            self.assertIn(link["quote"], row["fields"][link["field"]])
        return report

    def test_tamagawa_site_and_road_share_only_one_chome(self):
        key = "tokyo-eia:178"
        reading = ("site", "endpoints")
        votes = Votes(reading, reading)
        report = self.report(key, votes)
        self.assertEqual(votes.orders, [("analyst", ["s0", "s1"]), ("skeptic", ["s1", "s0"])])
        site, road = report["records"][key]["sections"]
        self.assertEqual(site["addresses"], ["世田谷区玉川一丁目", "世田谷区玉川二丁目", "世田谷区玉川三丁目"])
        self.assertEqual(road["addresses"], ["世田谷区上野毛二丁目", "世田谷区玉川一丁目"])
        areas = report["areas"]
        self.assertEqual(areas["town-2025-13112-037001"], {"siteRecords": [key], "locatedRoots": [], "locationRecords": [key], "endpointRecords": [key]})
        self.assertEqual(areas["town-2025-13112-037002"], {"siteRecords": [key], "locatedRoots": [], "locationRecords": [key]})
        self.assertEqual(areas["town-2025-13112-0370"], {"siteRecords": [key], "locatedRoots": [], "childLocationRecords": [key], "childEndpointRecords": [key]})
        self.assertEqual(areas["town-2025-13112-0320"], {"childEndpointRecords": [key]})
        self.assertFalse(report["linkedRoots"])

    def test_revision_link_cannot_promote_minamisenju_chome_to_the_whole_town(self):
        rows = {key: self.data["records"][key] for key in ("tokyo-eia:1", "tokyo-eia:20")}
        report = build_report({**self.data, "records": rows}, Votes())
        [root] = report["linkedRoots"]
        self.assertEqual(report["areas"]["town-2025-13118-001003"]["rootsWithDirectLocation"], [root])
        self.assertEqual(report["areas"]["town-2025-13118-0010"],
                         {"siteRecords": ["tokyo-eia:1"], "locatedRoots": [root],
                          "childLocationRecords": ["tokyo-eia:1"], "rootsWithChildLocation": [root]})

    def test_partial_sites_require_the_entire_reading(self):
        key = "nagoya-eia:59"
        complete = ("site", "site", "site")
        areas = self.report(key, Votes(complete, complete))["areas"]
        for code in ("055092", "122091", "0360", "0380"):
            self.assertEqual(areas["town-2025-23111-" + code], {"siteRecords": [key], "locatedRoots": [], "locationRecords": [key]})
        self.assertEqual(areas["town-2025-23111-0550"], {"siteRecords": [key], "locatedRoots": [], "childLocationRecords": [key]})
        partial = ("site", "hold", "site")
        held = self.report(key, Votes(partial, partial))
        self.assertNotIn("links", held["locationDecisions"][0])
        # The independently explicit 津金一丁目 survives a deferred compound reading.
        self.assertEqual(held["areas"]["town-2025-23111-122091"], {"siteRecords": [key], "locatedRoots": [], "locationRecords": [key]})
        self.assertNotIn("town-2025-23111-055092", held["areas"])

    def test_two_rail_lines_keep_the_shared_terminus_at_ward_level(self):
        key = "nagoya-eia:15"
        reading = ("endpoints", "endpoints")
        report = self.report(key, Votes(reading, reading))
        areas = report["areas"]
        self.assertEqual(areas["town-2025-23105-0150"], {"childEndpointRecords": [key]})
        for code in ("town-2025-23105-015007", "town-2025-23105-015008", "23105", "23110"):
            self.assertEqual(areas[code], {"endpointRecords": [key]})
        self.assertFalse(any(code.startswith("town-2025-23110-") for code in areas))
        row = report["records"][key]
        field = "detail.facts.location"
        via = row["fields"][field].replace("新田前まで", "新田前経過後名古屋市港区金川町まで", 1)
        self.assertEqual(sections(self.geo, {**row, "fields": {field: via}}), [])

    def test_no_fabricated_addresses_or_promoted_endpoints(self):
        row = self.data["records"]["tokyo-eia:178"]
        correct, wrong, held = ("site", "endpoints"), ("site", "site"), ("site", "hold")
        for voter, reason in (
            (Votes(correct, edit={"s0Quote": "再開発：世田谷区玉川四丁目"}), "invalid_vote"),
            (Votes(correct, edit={"s0Quote": row["sections"][1]["quote"]}), "invalid_vote"),
            (Votes(correct, edit={"townId": "town-2025-13112-037004"}), "invalid_vote"),
            (Votes(wrong, wrong), "unsupported_location"),
            (Votes(correct, wrong, held), "unresolved_disagreement"),
        ):
            result = check_sections(row, voter)
            self.assertEqual((result["relation"], result["reason"]), ("hold", reason))
            self.assertNotIn("links", result)
        self.assertEqual(check_sections(row, Votes(correct, held, correct))["relation"], "confirmed")

    def test_unsafe_abbreviations_and_qualifiers_block_the_reading(self):
        row = self.data["records"]["tokyo-eia:178"]
        for raw in (
            "再開発：世田谷区玉川一丁目 道路：世田谷区上野毛二丁目～川一丁目",
            "再開発：文京区千石一丁目 道路：江東区豊洲一丁目～千石一丁目",
            "再開発：文京区千石一丁目、江東区千石一丁目 道路：江東区豊洲一丁目～千石一丁目",
            "再開発：世田谷区玉川一丁目、二丁目 道路：世田谷区上野毛二丁目～玉川二丁目",
            "再開発：世田谷区玉川一丁目 道路：世田谷区玉川１丁目～玉川一丁目",
            "再開発：江戸川区小松川三丁目 道路：江東区豊洲一丁目～江東区住吉二丁目",
            "再開発：世田谷区玉川、二丁目 の一部 道路：世田谷区上野毛二丁目～世田谷区玉川一丁目",
            "再開発：世田谷区玉川１番計画中止 道路：世田谷区上野毛二丁目～世田谷区玉川一丁目",
            "再開発：世田谷区玉川一丁目 B区域：二丁目",
            "再開発：世田谷区玉川一丁目 B区域：世田谷区玉川二丁目（計画中止の場合）",
            "再開発：世田谷区玉川一丁目 B区域：世田谷区玉川二丁目の一部を除く",
            "再開発：世田谷区玉川一丁目 道路：世田谷区上野毛二丁目～世田谷区玉川一丁目まで延伸しない",
            "再開発：世田谷区玉川一丁目 道路：世田谷区上野毛二丁目～世田谷区玉川一丁目地内を含めない",
            "再開発：世田谷区玉川一丁目 道路：世田谷区上野毛二丁目～世田谷区を経て港区芝一丁目",
            "再開発：世田谷区玉川一丁目 道路：世田谷区上野毛二丁目～玉川一丁目～港区芝一丁目",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(sections(self.geo, {**row, "fields": {"location": raw}}), [])
