from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from insights.inputs import digest
from project_links.geography import Geography


def write(path, value):
    raw = json.dumps(value, ensure_ascii=False).encode()
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


def release(folder, **manifest):
    version = digest(manifest)
    write(folder / "current.json", dict(manifest, version=version, areas={
        code: f"versions/{version}/{code}.json" for code in manifest["sha256"]
    }))


class ProjectLinkGeographyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        registry = self.root / "data/published/resident-registry"
        registry.mkdir(parents=True)
        self.catalog = registry / "catalog.json"
        names = [
            ("13103", "東京都", "港区", "special_ward"),
            ("13108", "東京都", "江東区", "special_ward"),
            ("23100", "愛知県", "名古屋市", "designated_city"),
            ("23111", "愛知県", "名古屋市港区", "designated_city_ward"),
            ("27100", "大阪府", "大阪市", "designated_city"),
            ("27119", "大阪府", "大阪市阿倍野区", "designated_city_ward"),
            ("27127", "大阪府", "大阪市北区", "designated_city_ward"),
            ("27227", "大阪府", "東大阪市", "municipality"),
        ]
        catalog = write(self.catalog, {"areas": [
            {"areaCode": code, "prefectureName": pref, "areaName": name, "geographyType": kind, "lastYear": 2026}
            for code, pref, name, kind in names
        ]})
        release(registry, dataset="resident-registry", years=[2026],
                catalog={"path": "catalog.json", "sha256": catalog}, sha256={x[0]: "a" * 64 for x in names})
        census = self.root / "data/published/census-small-areas"
        self.shard = census / "areas/13108.json"
        self.shard.parent.mkdir(parents=True)
        towns = [
            ("-", 1, "-", "-"), ("0210", 3, "豊洲", "-"),
            ("021001", 4, "豊洲", "一丁目"), ("021002", 4, "豊洲", "二丁目"), ("021003", 4, "豊洲", "三丁目"),
            ("0330", 3, "住吉", "-"), ("033002", 4, "住吉", "二丁目"),
            ("0400", 2, "同名町", "-"), ("0500", 2, "同名町", "-"),
            ("0600", 3, "二重町", "-"), ("060001", 4, "二重町", "一丁目"),
            ("0700", 3, "二重町", "-"), ("070001", 4, "二重町", "１丁目"), ("070002", 4, "二重町", "二丁目"),
            ("0800", 2, "", "-"), ("0900", 3, "町丁字コード0900の計", "-"),
            ("090001", 4, "試験町", "一丁目"), ("090004", 4, "豊洲", "四丁目"),
            ("1000", 3, "西町", "-"), ("100001", 4, "東町", "一丁目"), ("1100", 3, "東町", "-"),
            ("1200", 2, "単独町", "-"), ("120001", 4, "単独町", "三丁目"),
            ("1300", 3, "北町", "-"), ("130001", 4, "北町", "字上"),
        ]
        checksum = write(self.shard, {"areaCode": "13108", "areaName": "江東区", "asOf": "2025-10-01", "rows": [
            {"townCode": code, "level": level, "townName": name, "azaName": aza} for code, level, name, aza in towns
        ]})
        release(census, dataset="census-small-areas", schemaVersion=1, asOf="2025-10-01",
                year=2025, tableNumber="1-2", sha256={"13108": checksum})
        self.geo = Geography(self.root)

    def tokyo(self, location):
        return self.geo.resolve("tokyo-eia", ["13000"], {"location": location})

    def test_certificate_zone_and_issuer_do_not_locate_wards(self):
        source = "mlit-urban-certifications"
        row = {"region": "大阪府大阪市 （北区駅前地区）"}
        self.assertEqual(self.geo.resolve(source, ["27000"], row), [
            {"areaCode": "27100", "relation": "municipality", "field": "region", "quote": "大阪府大阪市"}])
        self.assertEqual(self.geo.resolve(source, ["13000"], row), [])
        self.assertEqual(self.geo.resolve(source, ["27000"], {"region": "大阪府（大阪市北区）"}), [])
        self.assertEqual(self.geo.resolve("tokyo-eia", ["13000"], {"title": "江東区豊洲三丁目"}), [])
        self.assertEqual(self.geo.resolve("tokyo-yurakucho", ["13108"], {}), [])

    def test_retail_location_beats_store_name_and_requires_agreement(self):
        row = {"storeName": "万代天王寺店", "wardName": "阿倍野区", "wardCode": "27119"}
        source = "osaka-city-retail-inspections"
        self.assertEqual(self.geo.resolve(source, ["27100"], row), [
            {"areaCode": "27119", "relation": "municipality", "field": "wardName", "quote": "阿倍野区"}])
        self.assertEqual(self.geo.resolve(source, ["27100"], dict(row, wardCode="27127")), [])
        self.assertEqual(self.geo.resolve(source, ["27000"], row), [])
        shops = self.geo.resolve("osaka-retail-new-fy2026", ["27000"], {"municipality": "東大阪市"})
        self.assertEqual([x["areaCode"] for x in shops], ["27227"])

    def test_explicit_endpoints_are_not_an_interpolated_route(self):
        raw = "江東区豊洲３丁目～江東区住吉二丁目"
        result = self.tokyo(raw)
        self.assertEqual([x["townId"] for x in result], ["town-2025-13108-021003", "town-2025-13108-033002"])
        self.assertEqual([x["parentTownId"] for x in result], ["town-2025-13108-0210", "town-2025-13108-0330"])
        self.assertTrue(all(x["relation"] == "endpoint" and x["quote"] in raw for x in result))
        self.assertEqual(self.tokyo("江東区豊洲三丁目５～１２番")[0]["relation"], "town")
        labeled = self.tokyo("起点：江東区豊洲三丁目 経由地：港区 終点：江東区住吉二丁目")
        self.assertEqual([x["townId"] for x in labeled], [x["townId"] for x in result])
        facts = {"location": "起点：東京都港区 終点：愛知県名古屋市 主な経過地：名古屋市港区"}
        self.assertEqual(self.geo.resolve("nagoya-eia", ["23100"], {"detail": {"facts": facts}}), [
            {"areaCode": "23100", "relation": "endpoint", "field": "detail.facts.location", "quote": "終点：愛知県名古屋市"}])

    def test_listed_chome_share_the_verbatim_field_but_do_not_fill_gaps(self):
        for raw, listed in (
            ("江東区豊洲一丁目・二丁目内", ("01", "02")),
            ("東京都江東区豊洲１丁目及び３丁目内", ("01", "03")),
            ("江東区豊洲3丁目、2丁目、1丁目", ("03", "02", "01")),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(self.tokyo(raw), [
                    {"areaCode": "13108", "relation": "town", "field": "location", "quote": raw,
                     "townId": "town-2025-13108-0210" + number, "parentTownId": "town-2025-13108-0210"}
                    for number in listed])

    def test_ambiguous_lists_preserve_only_independently_identified_chome(self):
        first = "江東区豊洲一丁目"
        for suffix in (
            "、住吉一丁目・二丁目", "・二丁目～三丁目", "・二丁目（予定）", "・二丁目の一部",
            "、二丁目、九丁目", "、二丁目、四丁目",  # Missing or without a verified parent.
            "・二丁目・１丁目", "、二、三丁目",
        ):
            with self.subTest(suffix=suffix):
                self.assertEqual(self.tokyo(first + suffix), self.tokyo(first))
        self.assertEqual(self.tokyo(first + "・二丁目を除く"), [])

    def test_negative_or_qualified_phrase_can_apply_to_the_whole_list(self):
        for location in (
            "江東区以外", "江東区豊洲三丁目（除く）", "江東区・港区の一部を除外",
            "江東区豊洲三丁目、港区 （一部 除 外）", "江東区豊洲三丁目を含まない",
            "江東区豊洲三丁目、港区のいずれか", "江東区豊洲三丁目（位置未定）",
            "起点：江東区豊洲三丁目 経由：港区 終点：江東区住吉二丁目 （除く）",
        ):
            with self.subTest(location=location):
                self.assertEqual(self.tokyo(location), [])
        self.assertEqual(self.geo.resolve("mlit-urban-certifications", ["13000"], {"region": "東京都港区（除く）"}), [])

    def test_parenthetical_mentions_are_not_sites_or_endpoints(self):
        location = "江東区豊洲三丁目（参考：住吉、港区）"
        self.assertEqual(self.tokyo(location), [
            {"areaCode": "13108", "field": "location", "quote": location,
             "relation": "town", "townId": "town-2025-13108-021003", "parentTownId": "town-2025-13108-0210"}])
        self.assertEqual(self.tokyo("江東区（豊洲～住吉間）")[0]["relation"], "municipality")
        route = "江東区豊洲３丁目（豊洲駅） ～ 江東区住吉二丁目（住吉駅）"
        self.assertEqual([x["relation"] for x in self.tokyo(route)], ["endpoint", "endpoint"])
        self.assertEqual(self.tokyo("江東区豊洲三丁目～港区～江東区住吉二丁目"), [])
        self.assertEqual(self.tokyo("通過地：江東区豊洲三丁目、港区"), [])

    def test_historical_or_boundary_names_and_duplicate_chome(self):
        for location in ("旧江東区", "江東区（旧深川区）", "秋川市（あきる野）市淵上字真土",
                         "保谷市東伏見６丁目～北町３丁目", "江東区・港区境", "江東区豊洲三丁目（市境付近）"):
            with self.subTest(location=location):
                self.assertEqual(self.tokyo(location), [])
        for location in ("江東区二重町", "江東区二重町1丁目", "江東区二重町一丁目１番"):
            self.assertEqual(self.tokyo(location), [
                {"areaCode": "13108", "field": "location", "quote": location, "relation": "municipality"}])

    def test_qualified_wards_survive_spaces_and_do_not_cross_cities(self):
        for location in ("東京都 港区芝五丁目", "東京都　港区"):
            facts = {"location": location}
            self.assertEqual(self.geo.resolve("nagoya-eia", ["23100"], {"detail": {"facts": facts}}), [])
            self.assertEqual([x["areaCode"] for x in self.tokyo(location)], ["13103"])
        self.assertEqual(self.tokyo("愛知県名古屋市 港区"), [])

    def test_lists_at_either_end_of_a_route_are_not_independent_sites(self):
        raw = "江東区豊洲三丁目及び住吉二丁目～港区北青山一丁目及び二丁目"
        self.assertEqual([(x["areaCode"], x["relation"]) for x in self.tokyo(raw)],
                         [("13108", "endpoint"), ("13103", "endpoint")])
        # A parcel number and an address abbreviated with hyphens never supply a chome.
        for suffix in ("３番の一部", "３－１２－１"):
            self.assertEqual(self.tokyo("江東区豊洲" + suffix)[0]["townId"], "town-2025-13108-0210")

    def test_ambiguous_and_missing_town_do_not_expand_coverage(self):
        for location in ("江東区同名町", "江東区豊洲九丁目", "江東区豊洲東", "港区北青山一丁目",
                         "江東区３番", "江東区町丁字コード0900の計"):
            self.assertEqual(self.tokyo(location)[0]["relation"], "municipality")
        self.assertEqual(self.tokyo("江東区試験町一丁目")[0]["townId"], "town-2025-13108-090001")
        for location in ("江東区豊洲５、６丁目地先", "江東区豊洲または港区", "江東区豊洲三丁目周辺", "名古屋市港区"):
            self.assertEqual(self.tokyo(location), [])
        area = self.geo.resolve("osaka-city-eia", ["27100"], {"location": "北区・阿倍野区・北区・他市"})
        self.assertEqual([x["areaCode"] for x in area], ["27127", "27119"])
        both = self.tokyo("東京都江東区豊洲三丁目の一部及び港区北青山一丁目の一部")
        self.assertEqual([x["areaCode"] for x in both], ["13108", "13103"])
        self.assertEqual(self.tokyo("東京都江東区豊洲三丁目の一部、港区")[0]["quote"], "東京都江東区豊洲三丁目の一部")

    def test_parent_needs_a_unique_level_three_name_and_the_same_code_prefix(self):
        self.assertEqual(self.tokyo("江東区北町字上")[0]["parentTownId"], "town-2025-13108-1300")
        for address, code in (("豊洲", "0210"), ("二重町二丁目", "070002"), ("試験町一丁目", "090001"),
                              ("東町一丁目", "100001"), ("単独町三丁目", "120001")):
            with self.subTest(address=address):
                [item] = self.tokyo("江東区" + address)
                self.assertEqual(item["townId"], "town-2025-13108-" + code)
                self.assertNotIn("parentTownId", item)

    def test_catalog_and_loaded_town_checksums(self):
        self.shard.write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "Checksum"):
            self.tokyo("江東区豊洲三丁目")
        self.catalog.write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "Checksum"):
            Geography(self.root)
