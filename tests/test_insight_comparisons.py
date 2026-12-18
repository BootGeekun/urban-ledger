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
from insight_comparisons.release import Comparisons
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
    "body": "地域全体の定員計画では、希望園の年齢別の募集状況が見えにくい可能性があります。",
    "next": "希望する入園月の募集枠を園ごとに確認してください。",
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
        item["body"] = "希望する園の年齢別の募集枠は、地域全体の定員計画だけでは分かりません。"
        self.note.write_bytes(json_bytes(data))
        report = build(self.root, update=True)
        self.assertEqual(1, report["methods"]["ai-assisted"])
        self.assertEqual(1, report["changed"])
        self.assertEqual(0, build(self.root, verify=True)["changed"])
        original = self.ledger.template(CITY)["readings"]["move"]
        actual = json.loads((self.out / f"areas/{CITY}.json").read_bytes())["readings"]["move"]
        self.assertEqual(original["summary"], actual["summary"])
        self.assertEqual(original["caution"], actual["caution"])
        self.assertEqual(item["body"], actual["body"])
        for changes in (
            {"inputDigest": "0" * 64}, {"evidence": CHILD_IDS[:-1]}, {"evidence": [*CHILD_IDS, "other"]},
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
            "body": "販売量と価格指数では、対象となる住戸に違いがあるかもしれません。",
            "next": "候補駅と専有面積をそろえて中古マンションの成約単価を比較してください。",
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
            "body": "販売量と価格指数では、対象となる住戸に違いがあるかもしれません。",
            "next": "候補駅と専有面積をそろえて中古マンションの成約単価を比較してください。",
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
