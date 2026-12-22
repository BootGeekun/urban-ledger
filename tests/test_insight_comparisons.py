"""Public data and private Responses API contracts for cross-source readings."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import datetime, timezone
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import draft_regional_insight as draft
from insight_comparisons import childcare, market
from insight_comparisons.release import ChangedInputs, Comparisons
from insight_comparisons.sources import DATASET, FAMILY, KINKI, MONTHLY, PRICE, VOLUME
from insights import budget
from insights.inputs import digest
from publish_insight_comparisons import apply_notes, build, main as publish, verify_retained
from publish_land_prices import package_area_release
from publish_retail_rent import json_bytes, write_flat
from select_regional_insights import comparison_plan


NOW = datetime(2026, 12, 19, tzinfo=timezone.utc)
CITY, TOWN = "13121", "01345"
MONTHS = ("2025-08", "2026-08")
YEARS = (2025, 2026)
CHILD_IDS = ["child_population", "childcare_totals", "childcare_age_1", "childcare_plan"]
READING = {
    "title": "年齢と通える園の範囲を確認",
    "body": "通える園が限られる家庭では、年齢別の募集枠が入居時期を決める手掛かりです。",
    "next": "転居前に通勤経路を変えられるなら、候補の園を広げる余地があります。",
    "evidence": CHILD_IDS,
}


def observation(year, n):
    by_age = {k: {"applicants": 10, "waiting": 0} for k in childcare.BANDS}
    by_age["1"] = {"applicants": 10 + n, "waiting": n}
    return {
        "year": year, "asOf": f"{year}-04-01", "sourceId": f"childcare-{year}",
        "applicants": 40 + n, "waiting": n, "byAge": by_age,
    }


def make_population(root):
    catalog = [
        dict(areaCode=CITY, areaName="足立区", prefectureName="東京都", geographyType="special_ward", lastYear=2026),
        dict(areaCode=TOWN, areaName="茅部郡森町", prefectureName="北海道", geographyType="municipality", lastYear=2026),
    ]
    family, registry, ages = {}, {}, {}
    for city in catalog:
        code = city["areaCode"]
        annual = [
            dict(city, year=y, referenceDate=f"{y}-01-01", authorityCode=code + "1", population=1000)
            for y in YEARS
        ]
        registry[code] = {"areaCode": code, "annual": [dict(r, sourceKind="official") for r in annual]}
        ages[code] = {"areaCode": code, "annual": [
            dict(r, missingAgeBandCount=0, unallocatedPopulation=0, age0To14=200 - i, age0To4=50 - i,
                 age5To9=50, age10To14=100, age15To64=600 + i, age65Plus=200)
            for i, r in enumerate(annual)
        ]}
        family[code] = {
            **city, "schemaVersion": 1, "childcare": {
                "annual": [observation(y, i) for i, y in enumerate(YEARS)],
                "plans": [
                    dict(edition=y, sourceId=f"childcare-plan-{y}", year=2029, applicants=50 + i,
                         capacity=70, reasons=[], byAge={
                             "0": dict(applicants=10, capacity=20), "1-2": dict(applicants=20, capacity=20),
                             "3+": dict(applicants=20 + i, capacity=30),
                         }) for i, y in enumerate(YEARS)
                ],
                "revision": dict(year=2029, fromEdition=2025, toEdition=2026, applicantsChange=1,
                                 capacityChange=0, reasons=[]),
            },
        }
    for name, docs in (("resident-registry", registry), ("resident-ages", ages)):
        meta = {
            "dataset": name, "years": list(YEARS), "credit": "総務省", "terms": "利用条件", "license": "CC BY",
            "yearlyVerification": [
                dict(year=y, referenceDate=f"{y}-01-01", source=f"https://www.e-stat.go.jp/{y}") for y in YEARS
            ],
            "catalog": dict(path="catalog.json", sha256=digest({"areas": catalog})),
        }
        write_flat(root / name, *package_area_release(meta, docs), catalog=json_bytes({"areas": catalog}))
    sources = []
    for year in YEARS:
        for plan in (True, False):
            path = "shin-plan-jisshikeikaku/teikyo-taisei-r" if plan else "torimatome/r"
            sources.append(dict(
                id=f"childcare-plan-{year}" if plan else f"childcare-{year}", publisher="こども家庭庁",
                period=f"{year}年度版" if plan else f"{year}年4月1日",
                pageUrl=f"https://www.cfa.go.jp/policies/hoiku/{path}{year - 2018}",
                terms="https://www.cfa.go.jp/copyright-policy", license="公共データ利用規約",
            ))
    write_flat(root / FAMILY, *package_area_release({"dataset": FAMILY, "sources": sources}, family))


def store_header(root, header):
    path = root / header["dataset"] / "current.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {k: v for k, v in header.items() if k != "version"}
    path.write_bytes(json_bytes({**data, "version": digest(data)}))


def make_markets(root):
    for dataset in (PRICE, VOLUME):
        price = dataset == PRICE
        rows = []
        for i, month in enumerate(MONTHS):
            if price:
                rows.append(dict(index=(214.36, 235.90)[i], month=month, sampleCount=300))
            else:
                condo = dict(seasonallyAdjustedIndex=(163.2873237733219, 156.8762704684178)[i], sampleCount=200)
                rows.append(dict(month=month, values={"condo": condo}))
        store_header(root, {
            "dataset": dataset, "through": MONTHS[-1], "baseYear": 2010, "baseIndex": 100, "frequency": "monthly",
            "seasonalAdjustment": "original" if price else "seasonally-adjusted", "credit": "国交省",
            "terms": "利用条件", "license": "公共データ利用規約", "source": f"https://www.mlit.go.jp/{dataset}",
            "series": [
                dict(code="4-3", name="大阪府", prefectureCodes=["27"], rows=rows),
                dict(code="4-1", name="東京都", prefectureCodes=["13"], rows=rows),
            ],
        })
    for name in (MONTHLY, KINKI):
        meta = {"dataset": name, "through": "2026-11"}
        if name == KINKI:
            meta.update(frequency="month", columns=["station", "propertyType", "stage", "period", "count"],
                        credit="近畿レインズ", sourceUrl="https://www.kinkireins.or.jp/monthlyreport/", editing="加工")
            code = "27"
            doc = dict(meta, name="大阪府", code=code, rows=[
                ["", "condo", "contract", m, (796, 753)[i]] for i, m in enumerate(MONTHS)
            ])
            ref = dict(name=doc["name"], through=meta["through"])
        else:
            code = "13"
            meta.update(methodology={}, terms="利用条件", sourceAttribution="レインズ", processedBy="街模様")
            doc = dict(meta, areaCode=code, areaName="東京都", rows=[
                dict(month=m, existing_condominium={"contract_count": n}) for m, n in zip(MONTHS, (1916, 1558))
            ])
            meta["reportsByMonth"] = {m: m for m in MONTHS}
            meta["reports"] = {m: dict(month=m, url=f"https://www.retpc.jp/{m}.pdf") for m in MONTHS}
            ref = dict(areaName=doc["areaName"])
        ref.update(path=f"areas/{code}.json", sha256=digest(doc))
        store_header(root, dict(meta, areas={code: ref}))
        (root / name / "areas").mkdir()
        (root / name / ref["path"]).write_bytes(json_bytes(doc))


def response(reading):
    return {
        "model": draft.MODEL, "service_tier": "default", "status": "completed",
        "usage": {"input_tokens": 1050, "output_tokens": 150, "total_tokens": 1200},
        "output": [{
            "type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": json.dumps(reading)}],
        }],
    }


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.published = self.root / "data/published"
        self.out = self.published / DATASET
        self.state = self.root / "private/drafts.sqlite3"
        self.withdrawals = self.root / "data/reference/regional-insights/withdrawals.json"
        self.withdrawals.parent.mkdir(parents=True)
        self.withdrawals.write_bytes(json_bytes(dict(schemaVersion=1, withdrawn=[])))
        self.note = self.root / f"data/reference/{DATASET}/areas/{CITY}.json"
        self.note.parent.mkdir(parents=True)
        self.prefecture_withdrawals = self.note.parent.parent / "withdrawals.json"
        self.prefecture_withdrawals.write_bytes(json_bytes(dict(schemaVersion=1, withdrawn=[])))
        make_population(self.published)
        make_markets(self.published)
        build(self.root, update=True)
        self.ledger = Comparisons(self.published)

    def annotation(self):
        reading = self.ledger.template(CITY)["readings"]["move"]
        return {
            "schemaVersion": 1, "areaCode": CITY,
            "readings": {"move": {**READING, "method": "ai-assisted", "inputDigest": reading["inputDigest"]}},
        }

    def test_compares_single_geographies_and_periods_only(self):
        self.assertEqual(4, build(self.root, verify=True)["areas"])
        page = self.ledger.template(CITY)
        ages, totals, infants, plan = page["evidence"]
        self.assertEqual("2025-01-01/2026-01-01", ages["period"])
        self.assertEqual("2025-04-01/2026-04-01", totals["period"])
        self.assertEqual(0, infants["values"]["waitingBefore"])
        self.assertEqual(1, infants["values"]["waitingAfter"])
        self.assertEqual("plan", plan["kind"])
        self.assertEqual("2029-04-01", plan["period"])
        self.assertEqual(0, plan["values"]["capacityChange"])
        self.assertIn("増減なし", plan["text"])
        self.assertIn("1歳と2歳", plan["text"])
        self.assertEqual(2, len(page["signals"]))
        self.assertEqual(page, childcare.replay(page))
        self.assertIsNone(self.ledger.template("27144"))
        self.assertIsNone(self.ledger.template("25000"))
        self.assertEqual("茅部郡森町", self.ledger.template(TOWN)["areaName"])
        with self.assertRaisesRegex(draft.NoSelection, "template-only"):
            draft.selection(self.published, TOWN, "move", comparison=True)

    def test_missing_mixed_or_unreconciled_values_do_not_become_zero(self):
        raw = self.ledger.area(FAMILY, CITY)
        for edit in [
            lambda rows: rows[1].update(waiting=None),
            lambda rows: rows[1].update(asOf="2026-05-01"),
            lambda rows: rows[1]["byAge"]["1"].update(waiting=0),
            lambda rows: rows[1]["byAge"]["1"].update(applicants=False),
            lambda rows: rows[1]["byAge"].pop("1"),
        ]:
            record = deepcopy(raw)
            edit(record["childcare"]["annual"])
            with patch.object(self.ledger, "area", return_value=record):
                self.assertIsNone(self.ledger.template(CITY))
        for changes in ({"geographyType": "designated_city_ward"}, {"prefectureName": "大阪府"}):
            with patch.object(self.ledger, "area", return_value={**raw, **changes}):
                with self.assertRaises(ValueError):
                    self.ledger.template(CITY)
        source = self.ledger.manifest(FAMILY)["sources"][1]
        source.update(pageUrl="https://www.cfa.go.jp/medical/")
        with self.assertRaisesRegex(ValueError, "citation"):
            self.ledger.template(CITY)

    def test_plan_edition_mismatch_omits_plan_preserving_observations(self):
        original = self.ledger.area
        for changes in (dict(year=2028), dict(fromEdition=2026), dict(capacityChange=1),
                        dict(reasons=["不一致"]), dict(applicantsChange=None)):
            item = original(FAMILY, CITY)
            item["childcare"]["revision"].update(changes)
            with patch.object(self.ledger, "area", side_effect=lambda k, c: item if k == FAMILY else original(k, c)):
                page = self.ledger.template(CITY)
            self.assertEqual(CHILD_IDS[:-1], page["readings"]["move"]["evidence"])
            self.assertIn("保留", page["readings"]["move"]["caution"])

    def care_with_outcome(self):
        care = self.ledger.area(FAMILY, CITY)["childcare"]
        before, after = care["annual"]
        # The count of one-year-olds went up but their share dropped.
        before.update(waiting=5)
        before["byAge"]["1"]["waiting"] = 5
        after.update(waiting=8, capacity=45, capacityByAge={"0": 10, "1-2": 20, "3+": 15})
        after["byAge"]["1"]["waiting"] = 6
        after["byAge"]["2"]["waiting"] = 2
        # The earlier forecast for April 2026 and the revision for April 2029
        # must use different rows, even though both reference the 2025 plan.
        forecast = deepcopy(care["plans"][0])
        forecast.update(year=2026, applicants=49, capacity=69)
        forecast["byAge"]["1-2"].update(applicants=19, capacity=19)
        care["plans"].insert(0, forecast)
        new = care["plans"][-1]["byAge"]
        new["1-2"].update(applicants=23, capacity=18)
        new["3+"].update(applicants=18, capacity=32)
        return care

    def care_page(self, care):
        original = self.ledger.area
        item = {**original(FAMILY, CITY), "childcare": care}
        with patch.object(self.ledger, "area", side_effect=lambda k, c: item if k == FAMILY else original(k, c)):
            return self.ledger.template(CITY)

    def test_prior_observation_forecast_actual_and_future_revision_are_distinct(self):
        page = self.care_page(self.care_with_outcome())
        _, totals, one, revision, outcome = page["evidence"]
        self.assertEqual(outcome["id"], "childcare_plan_check")
        self.assertEqual(outcome["period"], "2026-04-01")
        self.assertEqual(outcome["sources"], [totals["sources"][0], revision["sources"][0], totals["sources"][1]])
        self.assertEqual(outcome["values"], dict(
            edition=2025, priorApplicants=20, applicantsBefore=19, applicantsAfter=21, applicantsChange=2,
            capacityBefore=19, capacityAfter=20, capacityChange=1, allApplicants=41, allCapacity=45, waitingOne=6))
        self.assertEqual(one["values"]["applicantsAfter"], 11)
        self.assertEqual(revision["values"]["bandApplicantsChange"], 3)
        self.assertEqual(revision["values"]["bandCapacityChange"], -2)
        reading = page["readings"]["move"]
        self.assertIn("100.0％から75.0％", reading["body"])
        self.assertIn("20人から19人に減る", reading["body"])
        self.assertIn("21人に増え", reading["body"])
        self.assertIn("見込み比+2人", reading["body"])
        for detail in ("定員が申込者を4人", "申込者が定員を1人", "2029年", "申込見込みは3人増", "定員計画は2人減"):
            self.assertIn(detail, reading["next"])
        self.assertEqual(page, childcare.replay(page))

    def test_no_age_one_lead_when_only_other_ages_are_waiting(self):
        care = self.care_with_outcome()
        for row in care["annual"]:
            row["byAge"]["1"]["waiting"] = 0
            row["byAge"]["2"]["waiting"] = row["waiting"]
        page = self.care_page(care)
        reading = page["readings"]["move"]
        self.assertIn("保育の待機は5人から8人", reading["title"])
        self.assertTrue(reading["body"].startswith("2026年4月の1・2歳の申込者は"))
        self.assertNotIn("両年とも0人", reading["body"])
        self.assertEqual(page["evidence"][2]["values"]["waitingAfter"], 0)
        self.assertEqual(page, childcare.replay(page))

    def test_unusable_forecast_and_unusable_revision_are_independently_omitted(self):
        for edit in (lambda p, a: p.update(edition=2024), lambda p, a: p.update(year=2027),
                     lambda p, a: p.update(reasons=["実績不一致"]), lambda p, a: p.update(capacity=70),
                     lambda p, a: p["byAge"].pop("1-2"), lambda p, a: a.update(capacity=44),
                     lambda p, a: a["capacityByAge"].update({"1-2": None})):
            care = self.care_with_outcome()
            edit(care["plans"][0], care["annual"][-1])
            page = self.care_page(care)
            self.assertEqual(page["readings"]["move"]["evidence"], CHILD_IDS)
            self.assertNotIn("見込み比", page["readings"]["move"]["body"])
            self.assertEqual(page, childcare.replay(page))
        care = self.care_with_outcome()
        care["revision"]["year"] = 2029.0
        page = self.care_page(care)
        self.assertEqual(page["readings"]["move"]["evidence"], [*CHILD_IDS[:-1], "childcare_plan_check"])
        self.assertEqual(page, childcare.replay(page))

    def test_replay_rejects_contradictory_age_counts_and_plan_dates(self):
        base = self.care_page(self.care_with_outcome())
        for key, value in (("edition", 2026), ("allApplicants", 42), ("allCapacity", 19),
                           ("waitingOne", 5), ("priorApplicants", 9), ("priorApplicants", 41),
                           ("priorApplicants", True), ("applicantsChange", -2)):
            page = deepcopy(base)
            page["evidence"][-1]["values"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                childcare.replay(page)
        page = deepcopy(base)
        page["evidence"][-1]["sources"].reverse()
        with self.assertRaises(ValueError):
            childcare.replay(page)
        page = deepcopy(base)
        plan = page["evidence"][-2]
        plan["values"].update(target=2029.0)
        with self.assertRaises(ValueError):
            childcare.replay(page)
        plan["values"].update(target=2029, fromEdition=2024, toEdition=2025)
        plan["sources"] = [url[:-1] + str(y) for url, y in zip(plan["sources"], (6, 7))]
        with self.assertRaises(ValueError):
            childcare.replay(page)
        # Two other children waiting, but zero applicants outside age one.
        page = deepcopy(base)
        page["evidence"][2]["values"].update(applicantsAfter=41, applicantsChange=31)
        with self.assertRaisesRegex(ValueError, "age subtotal"):
            childcare.replay(page)

    def test_extra_survey_year_does_not_create_a_pre_plan_comparison(self):
        care = self.care_with_outcome()
        care["annual"] = [observation(2024, 0), observation(2025, 1)]
        city = self.ledger.cities[CITY]
        for key in ("resident-ages", "resident-registry"):
            self.ledger.manifest(key)["years"] = [2024, 2025]
        item = {**self.ledger.area(FAMILY, CITY), "childcare": care}
        with (patch.object(self.ledger, "area", return_value=item),
              patch.object(childcare, "age_pair", side_effect=AssertionError("unsupported plan cycle"))):
            self.assertIsNone(childcare.comparison(self.ledger, city))

    def test_provisional_status_follows_the_survey_across_reporting_years(self):
        header = self.ledger.manifest(FAMILY)
        refs = [{"year": year, "sourceId": f"childcare-{year}", "provisional": year == 2026}
                for year in (2025, 2026, 2027)]
        header["childcareBenchmarks"] = {"national": refs}
        care = self.care_with_outcome()
        page = self.care_page(care)
        self.assertIn("2026年4月1日（暫定）", page["readings"]["move"]["summary"])
        self.assertNotIn("previousProvisional", page["evidence"][1]["values"])
        self.assertEqual(page, childcare.replay(page))
        header["sources"].append(dict(header["sources"][-1], id="childcare-2027", period="2027年4月1日",
                                      pageUrl="https://www.cfa.go.jp/policies/hoiku/torimatome/r9"))
        for key in ("resident-ages", "resident-registry"):
            self.ledger.manifest(key)["years"].append(2027)
        care["annual"].append(observation(2027, 9))
        ages = [dict(age0To4=10, age5To9=20, age10To14=v, age0To14=v + 30) for v in (30, 29)]
        with patch.object(childcare, "age_pair", return_value=(*ages, [
                "https://www.e-stat.go.jp/2026", "https://www.e-stat.go.jp/2027"])):
            page = self.care_page(care)
        self.assertIn("前年同日（暫定）", page["readings"]["move"]["summary"])
        totals = page["evidence"][1]["values"]
        self.assertNotIn("provisional", totals)
        self.assertEqual(totals["previousProvisional"], 1)
        self.assertEqual(page, childcare.replay(page))
        totals["previousProvisional"] = True
        with self.assertRaisesRegex(ValueError, "revision flag"):
            childcare.replay(page)

    def test_population_decline_is_held_if_either_year_has_unassigned_ages(self):
        original = self.ledger.area
        for i in (0, 1):
            ages = original("resident-ages", CITY)
            row = ages["annual"][i]
            row["age65Plus"] -= 2
            row["unallocatedPopulation"] = 2
            with self.subTest(index=i), patch.object(self.ledger, "area",
                    side_effect=lambda k, c: ages if k == "resident-ages" else original(k, c)):
                self.assertIsNone(self.ledger.template(CITY))

    def test_age_band_and_annual_boundaries_are_not_interchangeable(self):
        original = self.ledger.area
        item = original(FAMILY, CITY)
        bands = item["childcare"]["plans"][1]["byAge"]
        bands["1"] = bands.pop("1-2")
        with patch.object(self.ledger, "area", side_effect=lambda k, c: item if k == FAMILY else original(k, c)):
            self.assertEqual(CHILD_IDS[:-1], self.ledger.template(CITY)["readings"]["move"]["evidence"])
        ages = original("resident-ages", CITY)
        ages["annual"][1]["age0To4"] = None
        for missing in (None, ages):
            with patch.object(self.ledger, "area",
                              side_effect=lambda k, c: missing if k == "resident-ages" else original(k, c)):
                self.assertIsNone(self.ledger.template(CITY))

    def test_market_uses_matched_month_and_correct_reins_series(self):
        self.assertEqual("27000", draft.selection(self.published, "27", "buy", comparison=True)["areaCode"])
        page = self.ledger.template("27000")
        self.assertEqual(["price_volume_opposite"], page["signals"])
        self.assertEqual({"2025-08/2026-08"}, {f["period"] for f in page["evidence"]})
        price, volume, reports = page["evidence"]
        self.assertAlmostEqual(10.048517, price["values"]["changePercent"])
        self.assertAlmostEqual(-3.926241, volume["values"]["changePercent"])
        self.assertIn("季節調整済み", volume["text"])
        self.assertEqual({"before": 796, "after": 753, "delta": -43}, reports["values"])
        self.assertEqual(KINKI, reports["dataset"])
        self.assertEqual(MONTHLY, self.ledger.template("13000")["evidence"][-1]["dataset"])
        self.assertEqual(page, market.replay(page))

    def test_small_reference_only_missing_series_or_regime_break_are_held(self):
        for change in ({"referenceOnly": True}, {"sampleCount": 9}, {"index": None}):
            ledger = Comparisons(self.published)
            ledger.manifest(PRICE)["series"][0]["rows"][0].update(change)
            self.assertIsNone(ledger.template("27000"))
        ledger = Comparisons(self.published)
        ledger.manifest(PRICE)["through"] = "2025-12"
        self.assertIsNone(ledger.template("27000"))
        self.ledger.manifest(VOLUME)["series"][0]["prefectureCodes"].append("26")
        with self.assertRaisesRegex(ValueError, "geography"):
            self.ledger.template("27000")

    def test_note_requires_valid_digest_and_exact_citations(self):
        data = self.annotation()
        item = data["readings"]["move"]
        self.note.write_bytes(json_bytes(data))
        report = build(self.root, update=True)
        self.assertEqual(1, report["methods"]["ai-assisted"])
        self.assertEqual(1, report["changed"])
        self.assertEqual(0, build(self.root, verify=True)["changed"])
        original = self.ledger.template(CITY)["readings"]["move"]
        actual = json.loads((self.out / f"areas/{CITY}.json").read_bytes())["readings"]["move"]
        self.assertEqual(original["summary"], actual["summary"])
        self.assertEqual(original["caution"], actual["caution"])
        self.assertEqual(item["body"], actual["perspective"]["body"])
        for key in ("title", "body", "next"):
            self.assertEqual(original[key], actual[key])
        for changes in (
            {"inputDigest": "0" * 64}, {"evidence": CHILD_IDS[:-1]}, {"evidence": [*CHILD_IDS, "other"]},
            {"body": "保育の見込みは実績と異なる向きです。"},
            {"body": "保育の定員では判断できません。"},
            {"body": "保育の枠は分かりません。"}, {"next": "園の枠を確認してください。"},
            {"summary": "差し替え"}, {"body": "保育の待機は助成の結果です。"},
            {"body": "保育の待機児童数は減りました。"}, {"title": "保育の需要は二十件"},
            {"next": "足立区の募集状況を確認してください。"}, {"body": "保育の募集枠は不足しています。"},
        ):
            record = deepcopy(data)
            record["readings"]["move"].update(changes)
            self.note.write_bytes(json_bytes(record))
            page = self.ledger.template(CITY)
            self.assertTrue(apply_notes(page, self.note, {"足立区"}), changes)
            self.assertEqual(original, page["readings"]["move"])

    def test_supplement_cannot_override_facts_or_bypass_editorial_gate_on_replay(self):
        self.note.write_bytes(json_bytes(self.annotation()))
        build(self.root, update=True)
        ledger = Comparisons(self.published)
        ledger.checked_page(CITY)
        manifest = ledger.release
        header = {k: v for k, v in manifest.items() if k not in {"version", "areas", "sha256"}}
        pages = {c: json.loads((self.out / f"areas/{c}.json").read_bytes()) for c in manifest["areas"]}
        original = pages[CITY]["readings"]["move"]
        for patch_data in ({"perspective": None}, {"extra": "余分な説明"},
                           {"title": "別の見出し"}, {"method": "template"},
                           {"perspective": {**original["perspective"], "body": "保育の枠は分かりません。"}}):
            pages[CITY]["readings"]["move"] = {**original, **patch_data}
            write_flat(self.out, *package_area_release(header, pages))
            with self.assertRaises(ChangedInputs):
                Comparisons(self.published).checked_page(CITY)

    def test_explicit_full_withdrawal_empties_the_release_and_can_be_reversed(self):
        codes = sorted(self.ledger.release["areas"])
        for path, prefectures in ((self.withdrawals, False), (self.prefecture_withdrawals, True)):
            path.write_bytes(json_bytes(dict(schemaVersion=1,
                withdrawn=[code for code in codes if code.endswith("000") == prefectures])))
        self.assertEqual(len(codes), build(self.root, update=True)["removed"])
        self.assertEqual({}, Comparisons(self.published).release["areas"])
        self.assertEqual([], list((self.out / "areas").glob("*.json")))
        (self.out / "areas").rmdir()  # An empty directory is not tracked by Git.
        self.assertEqual(0, verify_retained(self.root)["areas"])
        self.assertEqual(0, build(self.root, update=True)["changed"])
        self.withdrawals.write_bytes(json_bytes(dict(schemaVersion=1, withdrawn=[])))
        build(self.root, update=True)
        self.assertEqual({CITY, TOWN}, set(Comparisons(self.published).release["areas"]))

    def test_unexpected_empty_release_is_rejected_even_with_a_partial_withdrawal(self):
        self.withdrawals.write_bytes(json_bytes(dict(schemaVersion=1, withdrawn=[CITY])))
        before = (self.out / "current.json").read_bytes()
        with patch.object(Comparisons, "templates", return_value=()):
            with self.assertRaisesRegex(ValueError, "empty comparison"):
                build(self.root, update=True)
        self.assertEqual(before, (self.out / "current.json").read_bytes())

    def test_withdrawal_removes_public_area_and_blocks_private_request(self):
        self.withdrawals.write_bytes(json_bytes(dict(schemaVersion=1, withdrawn=[CITY])))
        with self.assertRaises(draft.NoSelection):
            draft.selection(self.published, CITY, "move", comparison=True)
        with self.assertRaises(ValueError):
            verify_retained(self.root)
        self.assertEqual(1, build(self.root, update=True)["removed"])
        self.assertFalse((self.out / f"areas/{CITY}.json").exists())

    def test_prefecture_withdrawal_hides_both_purposes_and_blocks_previews_and_drafts(self):
        code = "27000"
        buy = self.ledger.template(code)["readings"]["buy"]
        note = {
            "title": "似た条件の成約を比べる",
            "body": "期限に余裕があれば、似た住戸の成約が出るまで候補を並べて予算の上限を決める方法があります。",
            "next": "駅近の成約だけが続くなら、徒歩圏を広げた候補は分けて考えます。",
            "method": "ai-assisted", "evidence": buy["evidence"], "inputDigest": buy["inputDigest"],
        }
        path = self.note.with_name(code + ".json")
        path.write_bytes(json_bytes(dict(schemaVersion=1, areaCode=code, readings={"buy": note})))
        self.assertEqual(1, build(self.root, update=True)["methods"]["ai-assisted"])
        previous = Comparisons(self.published).release
        self.prefecture_withdrawals.write_bytes(json_bytes(dict(schemaVersion=1, withdrawn=[code])))
        self.assertIsNone(Comparisons(self.published).template(code))
        # The public files still contain the previous edition at this point.
        for alias, purpose in (("27", "buy"), (code, "sell")):
            with self.subTest(area=alias), self.assertRaisesRegex(draft.NoSelection, "withdrawn"):
                draft.selection(self.published, alias, purpose, comparison=True)
            with (patch("publish_insight_comparisons.ROOT", self.root), redirect_stdout(StringIO()) as stdout,
                  redirect_stderr(StringIO()) as stderr):
                self.assertEqual(1, publish(["--area", alias]))
                self.assertEqual("", stdout.getvalue())
                self.assertIn("withdrawn", stderr.getvalue())
        with (patch.object(draft, "ROOT", self.root), patch.object(draft, "state_path") as state,
              patch.object(draft, "request_once") as send):
            for mode in ([], ["--show"], ["--execute"]):
                with (self.subTest(mode=mode), redirect_stdout(StringIO()) as stdout,
                      redirect_stderr(StringIO()) as stderr):
                    self.assertEqual(1, draft.main(["--comparison", "--area", "27", "--purpose", "sell", *mode]))
                    self.assertEqual("", stdout.getvalue())
                    self.assertIn("withdrawn", stderr.getvalue())
            send.assert_not_called()
            state.assert_not_called()
        queue = comparison_plan(self.published, self.state, NOW)
        self.assertNotIn(code, [item["areaCode"] for item in queue["items"]])
        self.assertEqual([], queue["changedInputs"])
        self.assertEqual([code], queue["withdrawn"])
        with self.assertRaises(ValueError):
            verify_retained(self.root)
        result = build(self.root, update=True)
        self.assertEqual(1, result["removed"])
        self.assertEqual([], result["fallbacks"])
        self.assertEqual([code], result["withdrawn"])
        self.assertFalse((self.out / "areas" / path.name).exists())
        released = Comparisons(self.published).release
        self.assertEqual([code], released["withdrawn"])
        self.assertNotIn(code, released["areas"])
        self.assertEqual({k: v for k, v in previous["sha256"].items() if k != code}, released["sha256"])
        verify_retained(self.root)
        self.prefecture_withdrawals.write_bytes(json_bytes(dict(schemaVersion=1, withdrawn=[])))
        self.assertEqual(previous["version"], build(self.root, update=True)["version"])

    def test_joint_withdrawals_are_checked_even_when_the_source_version_has_advanced(self):
        header = self.ledger.manifest(VOLUME)
        header["series"][0]["rows"][1]["values"]["condo"]["seasonallyAdjustedIndex"] = 164.1
        store_header(self.published, header)
        self.withdrawals.write_bytes(json_bytes(dict(schemaVersion=1, withdrawn=[CITY])))
        self.prefecture_withdrawals.write_bytes(json_bytes(dict(schemaVersion=1, withdrawn=["13000"])))
        with self.assertRaisesRegex(ValueError, "retained comparison manifest"):
            verify_retained(self.root)
        self.assertEqual(2, build(self.root, update=True)["removed"])
        self.assertEqual(["13000", CITY], Comparisons(self.published).release["withdrawn"])
        self.assertEqual(2, verify_retained(self.root)["areas"])

    def test_prefecture_withdrawal_register_requires_sorted_unique_five_digit_codes(self):
        path = self.prefecture_withdrawals
        for codes in (["27"], [CITY], ["00000"], ["48000"], [27000], ["27000", "27000"],
                      ["27000", "13000"], "27000", None):
            path.write_bytes(json_bytes(dict(schemaVersion=1, withdrawn=codes)))
            with self.subTest(codes=codes), self.assertRaises(ValueError):
                Comparisons(self.published).template("27000")
        for malformed in (b'{"schemaVersion":true,"withdrawn":[]}', b'{"schemaVersion":1,"withdrawn":[],"x":0}',
                          b'{"schemaVersion":1,"withdrawn":["27000"],"withdrawn":[]}'):
            path.write_bytes(malformed)
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                Comparisons(self.published).template("27000")
        path.unlink()
        with self.assertRaises((OSError, ValueError)):
            build(self.root)
        path.symlink_to(self.withdrawals)
        with self.assertRaises(ValueError):
            Comparisons(self.published).template("27000")

    def test_retained_replays_historical_values_and_strict_build_requires_current_inputs(self):
        header = self.ledger.manifest(VOLUME)
        header["series"][0]["rows"][1]["values"]["condo"]["seasonallyAdjustedIndex"] = 164.1
        store_header(self.published, header)
        self.assertEqual([VOLUME], verify_retained(self.root)["updatedSources"])
        with patch("publish_insight_comparisons.edition_changed", return_value=True):
            with self.assertRaises(ValueError):
                verify_retained(self.root, base="a" * 40)
        with self.assertRaises(draft.NoSelection):
            draft.selection(self.published, "27", "buy", comparison=True)
        plan = comparison_plan(self.published, self.state, NOW)
        self.assertEqual(["27000"], plan["changedInputs"])
        # Even a recomputed outer checksum cannot authorize invented historical prose.
        manifest = self.ledger.release
        pages = {c: json.loads((self.out / f"areas/{c}.json").read_bytes()) for c in manifest["areas"]}
        pages["27000"]["readings"]["buy"]["summary"] = "改ざん"
        header = {k: v for k, v in manifest.items() if k not in {"version", "areas", "sha256"}}
        write_flat(self.out, *package_area_release(header, pages))
        with self.assertRaisesRegex(ValueError, "evidence or editorial"):
            verify_retained(self.root)

    def test_plan_source_swap_and_tampered_hash_fail_closed(self):
        document = self.ledger.template(CITY)
        document["evidence"][-1]["sources"].reverse()
        with self.assertRaises(ValueError):
            childcare.replay(document)
        path = self.published / f"{FAMILY}/areas/{CITY}.json"
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "Checksum"):
            draft.selection(self.published, CITY, "move", comparison=True)

    def test_responses_api_contract_and_private_reuse_without_new_charge(self):
        with (patch.object(draft, "request_once", return_value=response(READING)) as send,
              patch.object(draft, "ROOT", self.root), patch.object(draft, "state_path", return_value=self.state)):
            args = ["--comparison", "--area", CITY, "--purpose", "move"]
            with redirect_stdout(StringIO()):
                self.assertEqual(0, draft.main(args))
            self.assertFalse(self.state.exists())
            send.assert_not_called()
            with patch.dict(draft.os.environ, {"OPENAI_API_KEY": "mock-key"}), redirect_stdout(StringIO()):
                self.assertEqual(0, draft.main([*args, "--execute"]))
            api = send.call_args.args[0]
            envelope = json.loads(api["input"])
            self.assertEqual([], api["tools"])
            self.assertFalse(api["store"])
            self.assertEqual("plan", envelope["evidence"][-1]["kind"])
            self.assertNotIn("資料を併せても何が分からないか", api["instructions"])
            self.assertIn("具体的な含意", api["instructions"])
            self.assertEqual(CHILD_IDS, [f["id"] for f in envelope["evidence"]])
            self.assertNotIn("足立区", api["input"])
            self.assertNotIn("https:", api["input"])
            self.assertNotIn("body", api["input"])
            with patch.dict(draft.os.environ, {}, clear=True), redirect_stdout(StringIO()) as output:
                self.assertEqual(0, draft.main([*args, "--execute"]))
            self.assertTrue(json.loads(output.getvalue())["reused"])
            with redirect_stdout(StringIO()) as saved:
                self.assertEqual(0, draft.main([*args, "--show"]))
            report = json.loads(saved.getvalue())
            self.assertEqual("private-review-required", report["status"])
            self.assertEqual("template", report["template"]["method"])
            self.assertEqual(READING, report["reading"])
            send.assert_called_once()
        self.assertFalse(self.note.exists())
        self.assertEqual(0, build(self.root, verify=True)["changed"])
        plan = comparison_plan(self.published, self.state, NOW)
        self.assertEqual(1, plan["actions"]["reuse"])

    def test_rejects_partial_citation_claims_and_unfounded_figures(self):
        for edit in [
            dict(evidence=CHILD_IDS[:-1]), dict(evidence=CHILD_IDS + [CHILD_IDS[0]]),
            dict(title="一歳児の受入枠"), dict(body="給付で保育の需要が増えた可能性があります。"),
            dict(body="戸建ての需要が高いかもしれません。"), dict(next="来年の保育料を2件確認してください。"),
        ]:
            with self.assertRaises(draft.DraftError, msg=edit):
                draft.parse_draft(response({**READING, **edit}), set(CHILD_IDS), comparison="municipality")
        sale = dict(READING, body="価格が上がり続ける可能性があります。", evidence=["price", "reports"])
        with self.assertRaises(draft.DraftError):
            draft.parse_draft(response(sale), set(sale["evidence"]), comparison="prefecture")

    def test_market_draft_reuses_only_the_matching_input_across_editions(self):
        def prepare():
            selected = draft.selection(self.published, "27", "buy", comparison=True)
            payload = draft.payload_for(selected)
            return selected, payload, draft.estimate(payload, selected)

        selected, request, estimate = prepare()
        result = {
            "title": "似た条件の成約を比べる",
            "body": "期限に余裕があれば、似た住戸の成約が出るまで候補を並べて予算の上限を決める方法があります。",
            "next": "駅近の成約だけが続くなら、徒歩圏を広げた候補は分けて考えます。",
            "evidence": [f["id"] for f in selected["evidence"]],
        }
        self.assertNotIn("大阪府", request["input"])
        self.assertEqual({"actual"}, {e["kind"] for e in json.loads(request["input"])["evidence"]})
        path = self.root / f"data/reference/{DATASET}/areas/27000.json"
        with (patch.object(draft, "request_once", return_value=response(result)) as send,
              budget.connect(self.state, create=True) as db):
            draft.execute(db, selected, request, estimate, "mock-key", NOW)
            # A new unrelated series changes the source version, without changing this area's facts.
            header = self.ledger.manifest(PRICE)
            header["series"][1]["rows"][1]["index"] = 290
            store_header(self.published, header)
            build(self.root, update=True)
            current = prepare()
            self.assertNotEqual(current[0]["releaseVersion"], selected["releaseVersion"])
            self.assertTrue(draft.execute(db, *current, "mock-key", NOW)["reused"])
            send.assert_called_once()
        path.write_bytes(json_bytes({
            "schemaVersion": 1, "areaCode": "27000",
            "readings": {"buy": {**result, "inputDigest": selected["inputDigest"], "method": "ai-assisted"}},
        }))
        self.assertEqual(1, build(self.root, update=True)["methods"]["ai-assisted"])
        header["series"][0]["rows"][1]["index"] = 226
        store_header(self.published, header)
        updated = build(self.root, update=True)
        self.assertEqual(["27000/buy stale"], updated["fallbacks"])
        self.assertEqual(0, updated["methods"]["ai-assisted"])
        self.assertNotEqual(estimate["fingerprint"], prepare()[2]["fingerprint"])

    def test_existing_selected_note_needs_no_key_or_local_ledger(self):
        self.note.write_bytes(json_bytes(self.annotation()))
        build(self.root, update=True)
        with (patch.object(draft, "ROOT", self.root), patch.object(draft, "state_path", return_value=self.state),
              patch.object(draft, "request_once") as send, patch.dict(draft.os.environ, {}, clear=True),
              redirect_stdout(StringIO()) as result):
            self.assertEqual(0, draft.main(["--area", CITY, "--purpose", "move", "--comparison", "--execute"]))
        self.assertEqual("ai-assisted", json.loads(result.getvalue())["status"])
        self.assertFalse(self.state.exists())
        send.assert_not_called()

    def test_simulation_counts_published_and_over_budget_without_writes_or_transport(self):
        self.note.write_bytes(json_bytes(self.annotation()))
        build(self.root, update=True)
        with patch.object(draft, "request_once") as send:
            fresh = comparison_plan(self.published, self.state, NOW)
            self.assertFalse(self.state.exists())
            self.assertEqual({"candidate": 4, "published": 1, "template-only": 1}, fresh["actions"])
            with budget.connect(self.state, create=True) as db:
                budget.reserve(db, fingerprint="x" * 64, now=NOW, model=draft.MODEL, area_code=CITY,
                               purpose="common", input_estimate=1_000_000, output_limit=0)
            before = self.state.read_bytes()
            used = comparison_plan(self.published, self.state, NOW, limit=2)
            self.assertEqual(before, self.state.read_bytes())
            self.assertEqual(2, len(used["items"]))
            self.assertEqual("0.000000000", used["plannedReservationUsd"])
            self.assertEqual(4, used["actions"]["template"])
            self.assertEqual(1, used["actions"]["published"])
            send.assert_not_called()
