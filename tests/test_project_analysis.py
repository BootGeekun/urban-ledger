from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from insights.project_analysis import compose, prepare, save_edition, signatures, verify_district
from insights.project_context import daytime_context, paid_rent_context, population_context
from insights.project_geography import verify_location
from insights.project_prose import render
from insights.project_release import authorized_areas, stage_release, verify_release
from insights.project_sales import district_tables, summarize_sales, validate_summaries
from insights.project_tables import _districts, check_table, selected_tables
from insights.projects import instant
import verify_public_data


CODE = "12345"
NAME = "試験市"
ALL = ("sell", "buy", "move", "land")
NOW = instant("2026-12-18T07:00:00+09:00")
KEY = "yokohama-planning-inspections"
STAMP = "2026-12-01T00:00:00Z"
DEADLINE = "2026-12-28T17:15:00+09:00"


def table():
    return {
        "id": "test", "periodKind": "year", "periods": ["2024", "2025"],
        "title": "架空の対象", "dataset": "housing-starts", "unit": "戸",
        "sources": ["https://example.org/stat"], "credit": "試験機関", "summary": "集計値。",
        "method": "同一年の着工を比較。", "caution": "入居時期は不明。",
        "series": [{"label": "こちら", "values": [80, 100], "counts": [2, 3]},
                   {"label": "比較先", "values": [None, 85]}],
    }


class Ledger:
    def __init__(self, root=None):
        self.root, self.used = root, {}
        self.cities = {CODE: {"areaName": NAME, "prefectureName": "試験県", "geographyType": "municipality"}}
        self.meta = {"years": [2024, 2025]}
        self.data = {"annual": []}

    def begin(self, code):
        return self.cities[code]

    def area(self, name, code):
        return self.data

    def manifest(self, name):
        return self.meta

    def sources(self, dataset, *years):
        return ["https://example.org/stat"]


class ContextTests(unittest.TestCase):
    def test_population_break_and_explicit_reference_dates(self):
        ledger = Ledger()
        ledger.meta["years"] = [2021, 2022, 2023, 2024, 2025]
        ledger.data["annual"] = [
            {"year": year, "population": population, "households": population // 2,
             "areaName": NAME if year != 2023 else "以前の名前", "authorityCode": "123456",
             "referenceDate": f"{year}-01-01", "sourceKind": "official"}
            for year, population in [(2021, 50), (2022, 55), (2023, 60), (2024, 80), (2025, 120)]
        ]
        row, = population_context(ledger, CODE, NAME)
        self.assertEqual(row["periods"], ["2024", "2025"])
        self.assertEqual(row["series"][1]["values"], [100.0, 150.0])
        ledger.data["annual"][-1]["referenceDate"] = "2025-04-01"
        with self.assertRaises(ValueError):
            population_context(ledger, CODE, NAME)
        ledger.data = None
        self.assertEqual(population_context(ledger, CODE, NAME), [])
        self.assertEqual(daytime_context(ledger, CODE, NAME), [])

    def test_summary_rounds_the_original_counts_once(self):
        ledger = Ledger()
        ledger.data["annual"] = [
            {"year": year, "population": population, "households": households, "areaName": NAME,
             "authorityCode": "123456", "referenceDate": f"{year}-01-01", "sourceKind": "official"}
            for year, population, households in [(2024, 100000, 20000), (2025, 112851, 17430)]
        ]
        row, = population_context(ledger, CODE, NAME)
        self.assertEqual(row["series"][0]["values"][-1], 112.85)
        self.assertIn("+12.9%", row["summary"])
        self.assertIn("-12.9%", row["summary"])

    def test_daytime_is_an_october_snapshot(self):
        ledger = Ledger()
        ledger.data["annual"] = [{"year": 2025, "referenceDate": "2025-10-01", "areaName": NAME,
                                  "nighttimePopulation": 100, "daytimePopulation": 145}]
        comp, = daytime_context(ledger, CODE, NAME)
        self.assertIn("145.0人", comp["summary"])
        self.assertIn("来店者数", comp["caution"])
        ledger.data["annual"][0]["referenceDate"] = "2025-11-01"
        self.assertEqual(daytime_context(ledger, CODE, NAME), [])

    def test_rent_excludes_small_or_suppressed_groups(self):
        ledger = Ledger()
        ledger.meta.update({"rentBandCountsUnit": "戸", "rentBands": [{"code": "00"}], "floorAreaBands": [
            {"code": "2", "label": "30～49㎡"}, {"code": "3", "label": "50～69㎡"}]})
        ledger.data["annual"] = [{"year": 2025, "areaName": NAME,
                                  "values": {"0": {"2": 62000, "3": 90000}},
                                  "rentBandCounts": {"0": {"2": [200], "3": [100]}}}]
        comp, = paid_rent_context(ledger, CODE, NAME)
        self.assertEqual(comp["series"], [{"label": "30〜49㎡", "values": [None, 62000]}])
        ledger.data["annual"][0]["values"]["0"]["2"] = "X"
        self.assertEqual(paid_rent_context(ledger, CODE, NAME), [])
        ledger.meta["floorAreaBands"][0]["label"] = "10㎡未満"
        with self.assertRaises(ValueError):
            paid_rent_context(ledger, CODE, NAME)

    def test_geographic_selector_is_bound_to_project_type(self):
        with self.assertRaises(ValueError):
            selected_tables(Ledger(), CODE, "road", {"saleStations": ["試験"]}, Path("."), NOW)
        with patch("insights.project_tables.release_land_comparisons", return_value=[]) as land:
            rows, missing = selected_tables(Ledger(), CODE, "road", {}, Path("."), NOW)
            self.assertEqual(rows, [])
            self.assertEqual(len(missing), 1)
            self.assertEqual(land.call_count, 1)
            selected_tables(Ledger(), CODE, "public", {}, Path("."), NOW)
            self.assertEqual(land.call_count, 1)

    def test_survey_dates_are_not_project_identifiers(self):
        ledger = Ledger()
        district = {"name": "架空駅北地区", "areaCodes": [CODE], "sourceCity": NAME,
                    "sourcePrefecture": "試験県", "type": "第1種", "initialDecision": "R4.6.17"}
        wrong = {**district, "name": "架空駅西地区", "remarks": "事業決定"}
        ledger.data = {"rows": [wrong, district]}
        source = {"kind": "area", "dataset": "urban-redevelopment", "area": CODE,
                  "record": {"at": "/rows", "key": "name", "value": district["name"]}}
        self.assertEqual(verify_district(ledger, CODE, source, district), district)
        source["record"]["value"] = wrong["name"]
        with self.assertRaises(ValueError):
            verify_district(ledger, CODE, source, district)
        source["record"]["value"] = district["name"]
        ledger.data["rows"].append(dict(district))
        with self.assertRaises(ValueError):
            verify_district(ledger, CODE, source, district)

    def test_no_arbitrary_figures_or_implicit_denominators(self):
        stats = {"test": table()}
        self.assertEqual(render("{{v:test:1:2025}}戸、{{n:test:0:2024}}件", {}, stats), "85戸、2件")
        self.assertEqual(render("{{pct:test:0:2024:2025}}%", {}, stats), "+25.0%")
        self.assertEqual(render("{{gap:test:0:1:2025}}戸", {}, stats), "+15.00戸")
        for text in ("１２３戸", "確実に上がる", "{{v:absent:0:2025}}", "{{n:test:1:2024}}", "2025万円",
                     "{{v:test:0:2025}}万円", "{{v:test:1:2025}}", "{{pct:test:0:2024:2025}}戸",
                     "{{v:test:1:2024}}", "{{pct:test:0:2025:2024}}", "{{gap:test:0:0:2024}}", "{{raw}}"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                render(text, {}, stats)
        for value in (0, None):
            stats["test"]["series"][0]["values"][0] = value
            with self.assertRaises(ValueError):
                render("{{pct:test:0:2024:2025}}", {}, stats)

    def test_place_name_and_value_are_a_single_reference(self):
        row = {**table(), "id": "town_renters", "unit": "%"}
        row["series"][0]["label"] = "架空町一丁目"
        row["series"][1]["label"] = "架空区全体"
        stats = {"town_renters": row}
        text = "{{named:town_renters:架空区全体:2025}}%"
        self.assertEqual(render(text, {}, stats), "架空区全体は85%")
        row["series"].reverse()
        self.assertEqual(render(text, {}, stats), "架空区全体は85%")
        for wrong in ("架空区全体は{{v:town_renters:1:2025}}%", "{{named:town_renters:架空区:2025}}%",
                      "{{named:town_renters:架空区全体:2024}}%", "{{named:town_renters:架空区全体:2025}}戸"):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                render(wrong, {}, stats)
        row["series"][1]["label"] = "架空区全体"
        with self.assertRaises(ValueError):
            render(text, {}, stats)

    def test_real_dates_and_completed_statistical_periods(self):
        for kind, period in (("date", "2026-02-30"), ("year", "2026"), ("month", "2026-12"),
                             ("fiscal_year", "2026"), ("year", "AAAA"), ("month", "2025-13")):
            with self.subTest(period=period), self.assertRaises(ValueError):
                check_table({**table(), "periodKind": kind, "periods": [period]}, NOW)
        check_table({**table(), "periods": ["2025", "2026"], "dataset": "land-points"}, NOW)
        for bad in ({"sources": ["https://a:b@example.org"]}, {"series": [{"label": "A", "values": [1]}]},
                    {"periods": ["2025", "2025"]}, {"series": [{"label": "A", "values": [1, float("nan")]}]}):
            with self.assertRaises(ValueError):
                check_table({**table(), **bad}, NOW)


class CompilationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        index = self.root / "data/published/project-history-index" / KEY / "current.json"
        self.file = self.root / "data/published/project-history" / KEY / (STAMP.replace(":", "-") + ".json")
        for path in (index, self.file):
            path.parent.mkdir(parents=True)
        self.file.write_text(json.dumps({"source": KEY, "observedAt": STAMP, "projects": [
            {"id": "fiction", "title": "仮想道路", "status": "proposal", "wardCode": CODE}]}))
        ref = {"observedAt": STAMP, "sha256": sha256(self.file.read_bytes()).hexdigest()}
        index.write_text(json.dumps({"schemaVersion": 1, "source": KEY, "observations": [ref]}))
        self.source = {"kind": "observation", "url": "https://example.org/a", "locator": "架空の案",
                       "collector": KEY, **ref, "record": {"at": "/projects", "key": "id", "value": "fiction"},
                       "expect": {"/status": "proposal"}}
        self.case = {"id": "fiction", "title": "仮想道路",
                     "regions": [{"code": CODE, "name": NAME, "relation": "関係市"}],
                     "evidence": {"notice": self.source},
                     "claims": [{"id": "past", "kind": "procedure", "role": "history", "asOf": "2026年",
                                 "text": "架空の案が出ました。", "evidence": ["notice"]},
                                {"id": "until", "kind": "procedure", "role": "current", "asOf": "2026年",
                                 "text": "意見受付。", "expiresAt": DEADLINE, "evidence": ["notice"]}],
                     "readings": {"sell": {"text": "古い未確認の文言。", "evidence": ["notice"]}},
                     "watch": ["変更。"], "unknown": ["未確認。"], "private": "/do-not-ship"}
        self.profile = {"category": "road", "areaCode": CODE, "places": {}, "scope": "市内",
                        "identity": {"anchor": "notice", "collector": KEY, "issuer": "試験市",
                                     "record": "fiction", "host": "example.org", "site": "試験地区", "name": "仮想道路"}}
        self.facts = self.prepare()
        lead = {"headline": "手続の状況", "reading": "架空の案です。", "claimIds": ["past"], "tableIds": []}
        self.story = {"basis": self.facts["projects"][0]["basis"], "lead": lead, "focus": "sell",
                      "reviewBy": "2027-01-01T00:00:00+09:00", "changes": [
                          {"before": "past", "after": "until", "note": "案内が出ました。"}],
                      "decisions": {g: {**lead, "reading": "目的 " + g, "changesIf": "変更時。"} for g in ALL}}
        self.review = compose(self.facts, {"fiction": self.story})
        self.ok = {"schemaVersion": 1, "asOf": self.review["asOf"], "approvedAt": NOW.isoformat(),
                   "distribution": "public", "reports": signatures(self.review),
                   "confirmed": ["sources", "scope", "interpretation", "redistribution"]}

    def prepare(self, **options):
        with patch("insights.project_analysis.ProjectLedger", Ledger), patch(
                "insights.project_analysis.selected_tables", return_value=([table()], [])):
            return prepare({"schemaVersion": 1, "projects": [self.case]}, {"fiction": self.profile},
                           self.root, self.root, options.get("as_of", NOW))[0]

    def test_current_and_history_differ_and_private_state_never_crosses(self):
        item = self.prepare(as_of=instant(DEADLINE))["projects"][0]
        self.assertEqual([c["state"] for c in item["timeline"]], ["current", "expired"])
        for private in ("/do-not-ship", "古い未確認の文言", "observedAt", "sha256"):
            self.assertNotIn(private, json.dumps(self.review, ensure_ascii=False))

    def test_claims_are_not_interchangeable_when_a_source_is_shared(self):
        with self.assertRaises(ValueError):
            compose(self.facts, {"fiction": {**self.story, "basis": "9" * 64}})
        for update in ({"claimIds": []}, {"claimIds": ["nonexistent"]}, {"tableIds": ["other"]},
                       {"reading": "売買額は1,050万円。"}):
            with self.assertRaises(ValueError):
                compose(self.facts, {"fiction": {**self.story, "lead": {**self.story["lead"], **update}}})
        self.story["changes"][0]["after"] = "past"
        with self.assertRaises(ValueError):
            compose(self.facts, {"fiction": self.story})

    def test_region_key_or_anchor_identity_changed(self):
        original = dict(self.profile["identity"])
        for identity in ({"record": "another"}, {"name": "同市の別事業"}, {"host": "other.example.org"}):
            with self.subTest(identity=identity), self.assertRaises(ValueError):
                self.profile["identity"] = {**original, **identity}
                self.prepare()
        self.profile["identity"] = original
        self.case["regions"][0]["code"] = "99999"
        with self.assertRaises(ValueError):
            self.prepare()

    def test_edited_observation_blocks_story(self):
        self.file.write_text("{}")
        with self.assertRaisesRegex(ValueError, "Changed evidence"):
            self.prepare()

    def test_procedures_and_changes_have_a_time_direction(self):
        self.case["claims"][0]["eventDate"] = "2027-02-01"
        with self.assertRaisesRegex(ValueError, "future event"):
            self.prepare()
        self.case["claims"][0]["eventDate"] = "2026-12-14"
        self.case["claims"][1]["eventDate"] = "2026-10-10"
        facts = self.prepare()
        self.story["basis"] = facts["projects"][0]["basis"]
        with self.assertRaisesRegex(ValueError, "inverted"):
            compose(facts, {"fiction": self.story})

    def test_review_and_facts_are_staged_as_one_new_private_edition(self):
        directory = self.root / "output"
        with self.assertRaises(ValueError):
            save_edition(directory, self.facts, {}, {"fiction": {**self.story, "basis": "changed"}})
        self.assertFalse(directory.exists())
        with patch("insights.project_analysis.save", side_effect=[None, OSError()]), self.assertRaises(OSError):
            save_edition(directory, self.facts, {}, {"fiction": self.story})
        self.assertFalse(directory.exists())
        save_edition(directory, self.facts, {}, {"fiction": self.story})
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(json.loads((directory / "review.json").read_bytes()), self.review)
        with self.assertRaises(ValueError):
            save_edition(directory, self.facts, {})

    def test_approval_is_bound_to_content_time_and_distribution(self):
        for change in ({"confirmed": []}, {"approvedAt": "2026-12-17T00:00:00Z"}, {"reports": {}},
                       {"distribution": "staging"}, {"reports": {"fiction": "9" * 64}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                authorized_areas(self.review, {**self.ok, **change}, NOW)
        with self.assertRaises(ValueError):
            authorized_areas(self.review, self.ok, instant(DEADLINE))
        self.review["projects"][0]["lead"]["reading"] = "校正後の変更。"
        with self.assertRaises(ValueError):
            authorized_areas(self.review, self.ok, NOW)

    def test_linked_cases_must_be_reviewed_together(self):
        facts = deepcopy(self.facts)
        facts["projects"].append({**facts["projects"][0], "id": "other", "title": "別事業"})
        link = {"id": "other", "basis": self.story["basis"], "here": "past", "there": "until", "note": "関連。"}
        stories = {"fiction": {**self.story, "related": [link]}, "other": self.story}
        review = compose(facts, stories)
        digests = signatures(review)
        with self.assertRaises(ValueError):
            authorized_areas(review, {**self.ok, "reports": {"fiction": digests["fiction"]}}, NOW)
        approved = authorized_areas(review, {**self.ok, "reports": digests}, NOW)
        self.assertEqual(len(approved[CODE]["projects"]), 2)
        link["there"] = "missing"
        with self.assertRaises(ValueError):
            compose(facts, stories)

    def test_release_manifest_contains_only_the_approved_area(self):
        folder = self.root / "hand-off"
        stage_release(authorized_areas(self.review, self.ok, NOW), folder)
        verify_release(folder)
        self.assertEqual(verify_public_data.select_checks(["data/published/project-reports/current.json"])[0],
                         ("project-reports",))
        body = folder / f"areas/{CODE}.json"
        self.assertNotIn("private_review", body.read_text())
        with self.assertRaises(ValueError):
            stage_release({}, folder)
        (folder / "editor.json").write_text("{}")
        with self.assertRaises(ValueError):
            verify_release(folder)
        (folder / "editor.json").unlink()
        body.write_text("{}")
        with self.assertRaises(ValueError):
            verify_release(folder)


class AreaBindingTests(unittest.TestCase):
    def verify(self, row, coverage, proof=None):
        profile = {"areaCode": "12301", "identity": {"name": "仮称いろは駅前地区", "locationEvidence": proof}}
        area = {"areaName": "試験市中区", "prefectureName": "試験県",
                "geographyType": "designated_city_ward", "parent": "12300"}
        verify_location({}, profile, area, {"areaCodes": coverage}, row, None, None, NOW)

    def test_municipal_coverage_alone_is_not_a_ward(self):
        self.verify({"location": "東区・中区"}, ["12300"])
        for row, codes in (({"location": "中区"}, ["12400"]), ({"location": "中区"}, ["12000"]),
                           ({"location": "中央区"}, ["12300"]), ({"wardCode": "12302"}, ["12300"]),
                           ({"region": "試験県試験市（旧工場地区）", "areaCodes": ["12000"]}, []),
                           ({"region": "別県別市", "areaCodes": ["13000"]}, []), ({}, ["12300"])):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.verify(row, codes)

    def test_city_certificate_requires_same_project_and_ward_in_the_primary_document(self):
        record = {"region": "試験県試験市（旧工場地区）", "areaCodes": ["12000"]}
        evidence = {"source": "plan", "address": "試験市中区甲", "project": "いろは駅前地区"}
        with patch("insights.project_geography._document", return_value="いろは駅前地区、試験市中区甲"):
            self.verify(record, [], evidence)
            for change in ({"region": "試験県別市"}, {"areaCodes": ["13000"]}):
                with self.assertRaises(ValueError):
                    self.verify({**record, **change}, [], evidence)
        for text in ("ほかの駅前地区、試験市中区甲", "いろは駅前地区、試験市東区乙"):
            with patch("insights.project_geography._document", return_value=text), self.assertRaises(ValueError):
                self.verify(record, [], evidence)


class DistrictTests(unittest.TestCase):
    def rows(self, district, value):
        return [{"MunicipalityCode": CODE, "Type": "中古マンション等", "DistrictName": district,
                 "PriceCategory": "成約価格情報", "Period": f"2025年第{q}四半期",
                 "Area": "40", "TradePrice": str(value)} for q in range(1, 5) for _ in range(3)]

    def test_single_and_multiple_districts_use_different_comparators(self):
        data = self.rows("甲", 16000000) + self.rows("乙", 24000000)
        samples = {name: validate_summaries([summarize_sales(data, CODE, 2025, name)], CODE, name)
                   for name in ("甲", "乙", "丙")}
        full, = district_tables(samples, NAME, 2026)
        self.assertEqual([s["label"] for s in full["series"]], ["甲", "乙"])
        self.assertIn("丙", full["summary"])
        self.assertNotIn("その他", full["summary"])

    def test_scope_and_timestamp_must_match_receipt(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        path = directory / "year.json"
        data = self.rows("甲", 16000000) + self.rows("乙", 24000000)
        body = {"series": [summarize_sales(data, CODE, 2025, "甲")],
                "receipts": [{"hash": "2" * 64, "at": NOW.isoformat(),
                              "request": f"https://www.reinfolib.mlit.go.jp/ex-api/external/XIT001?year=2025&city={CODE}&priceClassification=02"}]}
        for stamp, accepted in ((NOW.isoformat(), True), ("2027-01-02T00:00:00Z", False)):
            body["receipts"][0]["at"] = stamp
            path.write_text(json.dumps(body))
            spec = {"district": "甲", "sha256": sha256(path.read_bytes()).hexdigest(), "path": path.name}
            if accepted:
                result = _districts([spec], directory, CODE, NAME, NOW, {})
                self.assertEqual(result[0]["series"][0]["values"][-1], 40)
            else:
                with self.assertRaises(ValueError):
                    _districts([spec], directory, CODE, NAME, NOW, {})
