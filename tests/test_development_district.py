"""District interpretation must not make the operator's ledger a second publisher."""
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "scripts"), str(Path(__file__).parent)]

from development_drafts import console, costs, district, journal, monthly, outlook, provider, report
from test_development_drafts import NOW, STATEMENT, Stub, answer, fixture

ARTICLE = {
    "verdict": "candidate", "headline": "駅前の公園、改札の先にも休める場が増えるか",
    "plan": "駅前の市役所側に事務所を建て、そのあと公園へ抜ける道を整える計画です。",
    "demand": "新しい職場が使われ始めれば、働く人が昼休みに外へ出て過ごす場所が必要になります。",
    "outlook": "世帯が増え、昼間人口が常住人口を上回る区です。公園が既存の職場の休憩先にもなりそうです。",
    "check": "駅前だけでなく公園を含めた全体の滞在も伸びるかで、休む場所が移っただけかを見分けます。",
    "citations": {"headline": ["scope"], "plan": ["scope", "schedule", "floor_uses"],
                  "demand": ["use", "route"], "outlook": ["registry", "daytime"], "check": ["route"]},
}


def example(n=1):
    case = fixture(n)
    case.update(edition=outlook.EDITION, reviewBy="2030-02-24", areaCode="11111",
                signalIdentity={"kind": "station_passengers", "station": "中央"}, signalKind="station_passengers",
                facts={"scope": "【国土交通省 p.1】駅前", "schedule": "【国土交通省 p.2】順次",
                       "floor_uses": "【市 p.5】事務所", "route": "道", "daytime": "昼間人口の数値",
                       "use": "休憩", "registry": "区の人口", "activity": "駅の乗降"},
                lines={"registry": "区の人口", "activity": "駅の乗降", "daytime": "昼間人口の数値"})
    return case


def response(line, content):
    row = answer(provider.parse_json(line))
    row["response"]["body"]["output"][0]["content"][0]["text"] = provider.packed(content)
    return provider.packed(row).encode()


class DistrictTests(unittest.TestCase):
    def setUp(self):
        self.state = journal.fresh()
        self.cases = {str(i): example(i) for i in (1, 2)}
        self.orders = [self.row(i)["order"] for i in (1, 2)]

    def row(self, i=1):
        return district.row(self.state, self.cases[str(i)])

    def prepare(self, **kwargs):
        return district.prepare(self.state, self.cases, STATEMENT, NOW, self.orders, **kwargs)

    def complete(self, article=ARTICLE):
        data, = self.prepare().values()
        out = b"\n".join(response(line, article) for line in reversed(data.splitlines()))
        console.collect(self.state, [], NOW, data, out)

    def test_read_only_until_booked_and_no_private_actions_in_request(self):
        cases = deepcopy(self.cases)
        self.assertEqual(district.queue(self.state, cases, NOW)["cases"][0], self.row())
        self.assertEqual(self.state, journal.fresh())
        data, = self.prepare().values()
        self.assertNotIn("商店が選ぶ場所".encode(), data)
        self.assertIn("区の人口".encode(), data)
        self.assertEqual(journal.held(self.state, NOW)[1], 2 * costs.reserve("district"))
        self.assertTrue(monthly.blocked(self.state))
        self.assertNotIn("order", self.row())

    def test_no_double_order_between_transports(self):
        self.orders = self.orders[:1]
        self.prepare(channel="8h")
        with self.assertRaises(costs.DraftError):
            self.prepare()
        self.assertTrue(monthly.blocked(self.state))

    def test_unconfirmed_or_invalid_keeps_ledger_coherent(self):
        with self.assertRaises(costs.DraftError):
            self.prepare(channel="8h")
        self.cases["2"]["name"] += "公園"
        with self.assertRaises(costs.DraftError):
            self.prepare()
        self.assertEqual(self.state, journal.fresh())
        for extra in ({"project_usd": "19.99"}, {"other_pending_usd": "1"}, {"project_usd": "50"}):
            with self.assertRaises(costs.DraftError):
                district.prepare(self.state, self.cases, STATEMENT | extra, NOW, self.orders)
            self.assertEqual(self.state, journal.fresh())
        then = journal.month_end(NOW) - timedelta(hours=27)
        with self.assertRaises(costs.DraftError):
            district.prepare(self.state, self.cases, STATEMENT | {"as_of": then.isoformat()}, then, self.orders)

    def test_metered_even_if_withdrawn_and_private_review_only(self):
        self.complete()
        self.assertGreater(journal.held(self.state, NOW)[0], 0)
        self.assertEqual(journal.held(self.state, NOW)[1], 0)
        self.assertEqual(self.row()["status"], "unchanged")
        self.assertEqual(len(district.review(self.state, self.cases)["drafts"]), 2)
        self.assertFalse(district.review(self.state, {})["drafts"])
        self.assertEqual(district.queue(self.state, {}, NOW)["unavailable"], ["1", "2"])
        self.assertNotIn(ARTICLE["headline"], provider.packed(report.summary(self.state, [], NOW, private=True)))
        self.assertEqual(monthly.overview(self.state, [], NOW)["priorEvidenceToCheck"], [])

    def test_rejects_headlines_as_analysis_and_invented_numbers(self):
        for content in ({"plan": "来年開業。"}, {"demand": "地価は必ず上がります。" + ARTICLE["demand"]},
                        {"outlook": "人口は１２，４１８人減。" + ARTICLE["outlook"]},
                        {"plan": "毎日九千人の勤務者が利用する地上四十階の事務所ビルが新たに完成します。"},
                        {"demand": "十店舗が新規出店し、毎日二千人以上が広場を利用すると見込まれます。"},
                        {"citations": ARTICLE["citations"] | {"demand": ["unknown"]}}):
            with self.assertRaises(costs.DraftError):
                outlook.validate(example(), ARTICLE | content)
        self.complete(ARTICLE | {"plan": "営業はいつからか。"})
        self.assertEqual(self.row()["record"], "validation")
        self.assertGreater(journal.held(self.state, NOW)[0], 0)
        self.assertNotIn("order", self.row())

    def test_no_charge_for_source_only_change_or_changed_station_identity(self):
        self.complete()
        self.cases["1"]["sources"]["new"] = {"year": 2025}
        self.assertEqual(self.row()["status"], "sources-only")
        self.assertNotIn("decisionOrder", self.row())
        self.assertEqual(len(district.review(self.state, self.cases)["drafts"]), 1)
        self.cases["1"].update(signalIdentity={"kind": "station_passengers", "station": "中央北"}, evidence_id="x" * 64)
        self.assertEqual(self.row()["status"], "mismatch")
        self.assertNotIn("order", self.row())

    def test_new_evidence_requires_approved_comparison_and_explicit_rewrite(self):
        self.complete()
        self.cases["1"]["facts"]["use"] = "住宅"
        self.cases["1"]["evidence_id"] = "a" * 64
        entry = self.row()
        self.assertEqual(entry["status"], "compare")
        self.assertEqual(entry["affectedFields"], ["demand"])
        self.orders = [entry["order"]]
        with self.assertRaises(costs.DraftError):
            self.prepare()
        client = Stub()
        checkpoints = []
        with patch.object(district.desk, "clock", return_value=NOW + timedelta(minutes=1)):
            label = district.local_compare(self.state, lambda: checkpoints.append(monthly.blocked(self.state)),
                                           self.cases, STATEMENT, entry["decisionOrder"], client)
            self.assertEqual(label, "review")
            self.assertEqual(checkpoints, [True, False])
            self.assertTrue(self.row()["factCheck"])
            self.assertEqual(self.row()["triage"], "review")
            self.assertNotIn("decisionOrder", self.row())
            with self.assertRaises(costs.DraftError):
                district.local_compare(self.state, lambda: None, self.cases, STATEMENT, entry["decisionOrder"], client)
            self.assertEqual(len(client.traces), 1)
        district.prepare(self.state, self.cases, STATEMENT, NOW + timedelta(minutes=2),
                         self.orders, allow_rewrite=True)
        self.assertTrue(monthly.blocked(self.state))


    def test_pinned_project_and_station_are_independent_of_unrelated_hashes(self):
        base = fixture(13) | {"area": "市", "sources": {
            "国土交通省": {"sha256": "a"}, "市": {"sha256": "b"}},
            "facts": {"schedule": "【国土交通省 p.1】予定", "scope": "駅", "use": "用途"}}
        ref = {"areaCode": "11111", "ministrySha256": "a", "grossFloorM2": "500.00",
               "floors": 2, "page": 1, "reviewBy": "2027-01-31",
               "indicator": {"kind": "station_passengers", "stationCode": "011111"},
               "supplement": {"office": "市", "sha256": "b", "facts": {"floor_uses": "【市 p.2】用途"}}}
        area = {"areaCode": "11111", "area": "市"}
        pop = area | {"text": "人口増", "sources": {}}
        station = area | {"change": True, "series": [{"label": "乗降", "values": [1, 2]}],
                          "periods": [2023, 2024], "kind": "station_passengers", "sourcePins": {}}

        def joined():
            with patch.object(outlook.context_lines, "format_lines", return_value={"registry": "", "activity": ""}):
                return outlook.snapshot(base, ref, pop, station, None)
        before = joined()
        self.assertNotIn("trendNotes", before)
        pop["sources"] = {"release": "national change"}
        self.assertEqual(before["evidence_id"], joined()["evidence_id"])
        # Immutable historical articles are copied into the ledger before subsequent calls.
        before = deepcopy(before)
        ref["indicator"]["stationCode"] = "022222"
        self.assertNotEqual(before["evidence_id"], joined()["evidence_id"])
        station["areaCode"] = "11112"
        with self.assertRaises(costs.DraftError):
            joined()
        station.update(area)
        ref["supplement"]["facts"] = {"tenant": "【市 p.4】店舗"}
        self.assertIsNone(joined())
        ref["supplement"]["facts"] = {"floor_uses": "【市 p.3】店舗"}
        base["sources"]["市"]["sha256"] = "c"
        self.assertIsNone(joined())

    def test_renewal_is_a_local_review_not_an_invisible_or_paid_rewrite(self):
        self.complete()
        paid = journal.held(self.state, NOW)
        self.cases["1"]["reviewBy"] = "2030-03-01"
        order = self.row()["checkSources"]
        self.assertTrue(self.row()["factCheck"])
        self.assertNotIn("order", self.row())
        self.assertEqual(len(district.review(self.state, self.cases)["drafts"]), 1)
        self.cases["1"]["lines"]["registry"] = "表記を変更"
        with self.assertRaises(costs.DraftError):
            district.check_sources(self.state, self.cases, order, NOW)
        district.check_sources(self.state, self.cases, self.row()["checkSources"], NOW)
        self.assertEqual(self.row()["status"], "sources-checked")
        self.assertEqual(len(district.review(self.state, self.cases)["drafts"]), 2)
        self.assertEqual(journal.held(self.state, NOW), paid)
        self.cases["1"]["facts"]["use"] = "住宅"
        self.cases["1"]["evidence_id"] = "f" * 64
        self.assertNotIn("checkSources", self.row())
        self.assertEqual(len(district.review(self.state, self.cases)["drafts"]), 1)

    def test_decision_is_bound_to_current_subject_and_expires_after_rewrite(self):
        self.complete()
        for cid, case in self.cases.items():
            case["facts"]["use"] = "住宅"
            case["evidence_id"] = provider.digest("new" + cid)
        earlier = self.row()["decisionOrder"]
        self.assertNotEqual(earlier, self.row(2)["decisionOrder"])
        self.orders = [self.row()["order"]]
        data, = self.prepare(allow_rewrite=True).values()
        console.collect(self.state, [], NOW, data, response(data, ARTICLE | {"demand": "不十分"}))
        self.assertNotIn("decisionOrder", self.row())
        with self.assertRaises(costs.DraftError):
            district.approve_comparison(self.state, self.cases, STATEMENT, NOW, earlier)

    def test_display_name_correction_remains_reviewable_across_claim_keys(self):
        self.complete()
        prior = deepcopy(self.cases["1"])
        cases = self.cases
        cases["1"].update(name="駅北口の広場", evidence_id=provider.digest("display-name-only"))
        order = self.row()["checkSources"]
        self.assertNotIn("order", self.row())
        self.assertEqual(len(district.review(self.state, cases)["drafts"]), 1)
        district.check_sources(self.state, cases, order, NOW)
        self.assertEqual(self.row()["status"], "sources-checked")
        self.assertEqual(len(district.review(self.state, cases)["drafts"]), 2)
        self.assertEqual(len(self.state["jobs"]), 2)
        self.assertEqual(self.state["jobs"][district.key(prior)]["snapshot"], prior)
        cases["1"].update(areaCode="22222")
        self.assertNotIn("checkSources", self.row())
        self.assertEqual(len(district.review(self.state, cases)["drafts"]), 1)

    def test_derived_comparisons_do_not_charge_again_or_expand_the_claims(self):
        self.complete()
        old = deepcopy(self.cases["1"])
        c = self.cases["1"]
        c["trendNotes"] = {"daytime": "複数年の昼間比較", "activity": "別の推移"}
        supplied = provider.parse_json(outlook.request(c)["body"]["input"])["facts"]
        self.assertIn(c["lines"]["daytime"], supplied["daytime"])
        self.assertIn(c["trendNotes"]["daytime"], supplied["daytime"])
        self.assertEqual(district.key(c), district.key(old))
        info = self.row()
        self.assertEqual(info["status"], "sources-only")
        self.assertFalse({"decisionOrder", "order"}.intersection(info))
        district.check_sources(self.state, self.cases, info["checkSources"], NOW)
        report = district.review(self.state, self.cases)["drafts"][0]
        self.assertEqual(report["reader"]["trendNotes"], {"daytime": "複数年の昼間比較"})
        self.assertEqual(self.row()["status"], "sources-checked")

    def test_comparing_prompt_editions_does_not_authorize_a_second_order(self):
        self.complete()
        with patch.object(outlook, "EDITION", "district-revised"):
            self.assertEqual(self.row()["status"], "prior-edition")
            with self.assertRaises(costs.DraftError):
                district.prepare(self.state, self.cases, STATEMENT, NOW, [self.row()["order"]])

    def test_residential_population_and_use_need_support_in_the_same_paragraph(self):
        for outlook_refs in (["daytime"], ["registry"]):
            with self.assertRaises(costs.DraftError):
                outlook.validate(example(), ARTICLE | {
                    "citations": ARTICLE["citations"] | {"outlook": outlook_refs}})

    def test_private_reader_copy_omits_editorial_notes_and_check_only_references(self):
        self.complete(ARTICLE | {"check": "近道になるかどうかの確認は、経路の長さと所要時間の調査を待ちます。",
                                 "citations": ARTICLE["citations"] | {"check": ["activity"]}})
        for row in district.review(self.state, self.cases)["drafts"]:
            self.assertEqual(row["status"], "private-for-review")
            self.assertFalse(row["findings"])
            reader = row["reader"]
            self.assertEqual(set(reader["copy"]), {"headline", "plan", "demand", "outlook"})
            self.assertEqual(set(reader["citations"]), set(reader["copy"]))
            self.assertNotIn("近道", provider.packed(reader))
            self.assertNotIn("activity", reader["areaNotes"])
            self.assertIn("schedule", reader["planNotes"])
            self.assertIn("registry", reader["areaNotes"])

    def test_unverified_shortcut_is_held_not_rewritten_or_discarded(self):
        self.complete(ARTICLE | {"headline": "職場から市役所へ、駅前の公園が近道に"})
        for row in district.review(self.state, self.cases)["drafts"]:
            self.assertEqual(row["status"], "editorial-hold")
            self.assertIn("近道", row["article"]["headline"])
            self.assertIsNone(row["reader"])
            self.assertEqual([(f["field"], f["kind"]) for f in row["findings"]], [("headline", "route")])
        self.assertEqual(self.row()["status"], "unchanged")
        self.assertEqual(journal.held(self.state, NOW)[1], 0)

    def test_generic_shop_and_uncited_source_cannot_support_a_specific_business(self):
        self.cases["1"]["facts"].update(use="店舗の計画。", scope="【国土交通省 p.1】駅前に日用品店")
        self.cases["2"]["facts"]["use"] = "日用品店・食料品店を置く。"
        self.orders = [self.row(i)["order"] for i in (1, 2)]
        self.complete(ARTICLE | {"demand": "広場に面して日用品店ができると、買い物をまとめて済ませられそうです。"})
        records = {v["case"]["id"]: v for v in district.review(self.state, self.cases)["drafts"]}
        self.assertEqual(records["1"]["findings"][0]["kind"], "retail")
        self.assertIsNone(records["1"]["reader"])
        self.assertFalse(records["2"]["findings"])
        self.assertTrue(records["2"]["reader"])

    def test_non_retail_names_and_vague_comparison_year(self):
        self.complete(ARTICLE | {"headline": "スーパーアリーナに近い公園の休憩場所",
                                 "outlook": "区の人口と世帯は増え、区全体の昼間人口は以前の水準を上回ります。"})
        for row in district.review(self.state, self.cases)["drafts"]:
            self.assertEqual([f["kind"] for f in row["findings"]], ["baseline"])

    def test_editor_choice_replaces_only_the_comparison_basis(self):
        self.complete()
        original_book = deepcopy(self.state["jobs"])
        proposal = district.review(self.state, self.cases)["drafts"][0]["basisTemplate"]
        proposal["article"]["headline"] = "公園で昼休みに過ごせる場所が増えるか"
        district.select_basis(self.state, self.cases, proposal, NOW)
        self.assertEqual(self.state["jobs"], original_book)
        self.assertEqual(self.row()["basis"], "selected")
        self.assertEqual(self.row(2)["basis"], "trial")
        self.assertNotIn("decisionOrder", self.row())
        with self.assertRaises(costs.DraftError):
            district.select_basis(self.state, self.cases, proposal, NOW)
        self.cases["1"]["facts"]["use"] = "雨天用の広場"
        self.cases["1"]["evidence_id"] = provider.digest("after")
        plan = district.compare(self.state, self.cases["1"])
        text = provider.packed(plan["payload"])
        self.assertIn(proposal["article"]["headline"], text)
        self.assertNotIn(ARTICLE["headline"], text)
        self.assertIn("decisionOrder", self.row())
        self.orders = [self.row()["order"]]
        data, = self.prepare(allow_rewrite=True).values()
        console.collect(self.state, [], NOW + timedelta(minutes=1), data, response(data, ARTICLE))
        self.assertEqual(self.row()["basis"], "selected")
        self.assertEqual(self.row()["record"], "complete")
        self.assertNotIn("decisionOrder", self.row())
        self.assertIn(proposal["article"]["headline"], provider.packed(
            district.compare(self.state, self.cases["1"])["payload"]))

    def test_checked_metadata_and_expiry_do_not_authorize_stale_selection(self):
        self.complete()
        proposal = district.review(self.state, self.cases)["drafts"][0]["basisTemplate"]
        for bad in (proposal | {"case": "2"}, proposal | {"version": "other"},
                    proposal | {"article": {**proposal["article"], "headline": "公園からの近道ができる"}},
                    proposal | {"note": "not sent"}):
            with self.assertRaises(costs.DraftError):
                district.select_basis(self.state, self.cases, bad, NOW)
        with self.assertRaises(costs.DraftError):
            district.select_basis(self.state, self.cases, proposal, NOW + timedelta(days=1800))
        self.cases["1"]["reviewBy"] = "2030-03-01"
        with self.assertRaises(costs.DraftError):
            district.select_basis(self.state, self.cases, proposal, NOW)
        self.assertNotIn("districtBasis", self.state)

    def test_held_draft_cannot_order_a_comparison_behind_the_editors_back(self):
        self.complete(ARTICLE | {"headline": "公園に近道ができるか"})
        self.cases["1"]["facts"]["use"] = "別施設"
        self.cases["1"]["evidence_id"] = provider.digest("after")
        self.assertEqual(self.row()["status"], "review-prior")
        self.assertNotIn("decisionOrder", self.row())
        self.assertIn("order", self.row())

    def test_new_name_based_on_a_selected_article_can_be_checked_locally(self):
        self.complete()
        city = self.cases["1"]
        raw = district.review(self.state, self.cases)["drafts"][0]["basisTemplate"]
        district.select_basis(self.state, self.cases, raw, NOW)
        for name in ("訂正先", "再訂正先"):
            city.update(name=name, evidence_id=provider.digest(name))
            self.assertNotIn("order", self.row())
            district.check_sources(self.state, self.cases, self.row()["checkSources"], NOW)
            self.assertEqual(self.row()["status"], "sources-checked")
            current = district.review(self.state, self.cases)["drafts"][0]["basisTemplate"]
            district.select_basis(self.state, self.cases, current, NOW)
            self.assertNotIn("order", self.row())

            self.assertEqual(self.row()["record"], "complete")
            self.assertEqual(len(district.review(self.state, {"1": city})["drafts"]), 1)

    def test_recheck_metadata_uses_paid_version_even_when_editor_keeps_earlier_basis(self):
        self.complete()
        city = self.cases["1"]
        chosen = district.review(self.state, self.cases)["drafts"][0]["basisTemplate"]
        chosen["article"]["headline"] = "今ある休憩場所を補う駅前広場"
        district.select_basis(self.state, self.cases, chosen, NOW)
        city.update(reviewBy="2030-03-01")
        district.check_sources(self.state, self.cases, self.row()["checkSources"], NOW)
        checked = district.review(self.state, self.cases)["drafts"][0]
        self.assertTrue(checked["basisIsSelected"])
        self.assertEqual(checked["basisTemplate"]["article"], chosen["article"])
        city["facts"]["use"] = "劇場"
        city["evidence_id"] = provider.digest("new")
        self.orders = [self.row()["order"]]
        data, = self.prepare(allow_rewrite=True).values()
        console.collect(self.state, [], NOW, data, response(data, ARTICLE))
        paid = journal.held(self.state, NOW)
        for metadata in ({"reviewBy": "2030-04-01"}, {"name": "新名称", "evidence_id": provider.digest("new-name")}):
            city.update(**metadata)
            row = self.row()
            self.assertEqual(row["recordReview"], "sources-only")
            self.assertEqual(row["status"], "compare")
            self.assertNotIn("order", row)
            self.assertNotIn("decisionOrder", row)
            district.check_sources(self.state, self.cases, row["checkSources"], NOW)
            record = district.review(self.state, self.cases)["drafts"][0]
            self.assertFalse(record["basisIsSelected"])
            self.assertEqual(record["basisTemplate"]["article"]["headline"], ARTICLE["headline"])
            self.assertEqual(self.row()["recordReview"], "sources-checked")
            self.assertEqual(self.row()["status"], "compare")
            self.assertTrue(self.row()["factCheck"])
            self.assertEqual(district.compare(self.state, city)["basis"], "selected")
            self.assertEqual(journal.held(self.state, NOW), paid)
