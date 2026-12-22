"""A later publication can change one citation without changing the whole source."""
import json
from copy import deepcopy
from unittest.mock import patch

from test_project_link_state import SyntheticHistory, FIRST, TOKYO, TITLE, PDF, observation
from project_links import history, records, tracking
from project_links.report import build_report, evidence
from project_links.provider import Voter
from insights import budget


class EditionFixture(SyntheticHistory):
    def article(self, *, also=False):
        data = records.inventory(self.root)
        source = data["sources"][TOKYO]
        cite = evidence(data["records"][TOKYO + ":1"], source)
        proofs = {"anchor": cite}
        if also:
            proofs["second"] = {**cite, "expect": {"/location": "江東区"}, "locator": "別の注記"}
        self.spec = {"schemaVersion": 1, "projects": [{"id": "story", "evidence": proofs}]}
        self.trace = {"story": {"evidence": {k: v["sha256"] for k, v in proofs.items()}, "statistics": {}}}
        self.edition = {"schemaVersion": 1, "visibility": "private_review", "asOf": source["observedAt"],
                        "projects": [{"id": "story", "areaCode": "13108", "identity": {
                            "anchor": "anchor", "collector": TOKYO, "record": "1", "name": TITLE,
                            "issuer": source["publisher"]},
                            "sources": {k: {f: v[f] for f in ("url", "locator")} for k, v in proofs.items()}}]}

    def track(self, *, baseline=None, provider=None):
        data = records.inventory(self.root)
        refs = tracking.References(self.root, data, json.dumps(self.edition).encode(), self.spec, self.trace)
        report = build_report(data, provider or Voter(None))
        result, baseline = tracking.project(refs, report, FIRST, mode="trial", matched_by="rules", baselines=baseline)
        self.assertNotIn("votes", json.dumps(result))
        self.assertNotIn("requestId", json.dumps(result))
        return result["projects"][0], baseline


class TrackingTests(EditionFixture):
    def test_same_article_cites_a_row_twice_and_another_row_moves(self):
        self.append(TOKYO, observation(), observation(id="2", title="別の計画"))
        self.article(also=True)
        self.append(TOKYO, observation(id="2", title="別の計画を改称"), observation())
        item, old = self.track()
        self.assertEqual((item["status"], len(item["records"])), ("steady", 1))
        row, = item["records"]
        self.assertEqual((row["state"], row["alsoCited"]), ("refreshed", ["second"]))
        self.append(TOKYO, observation(status="準備書"))
        updated, _ = self.track(baseline=old)
        self.assertEqual(updated["reasons"], ["progress"])
        self.assertEqual(updated["records"][0]["changes"][0]["after"], "準備書")

    def test_ended_relisted_and_intermediate_changes_are_not_new_baselines(self):
        self.append(TOKYO, observation(status="調査中"))
        self.article()
        self.append(TOKYO, observation(status="縦覧中"))
        self.append(TOKYO, observation(status="調査中"))
        item, prior = self.track()
        self.assertEqual(item["reasons"], ["progress"])
        change, = item["records"][0]["changes"]
        self.assertEqual((change["before"], change["after"]), ("縦覧中", "調査中"))
        self.assertFalse(prior)
        self.append(TOKYO, observation(listed=False))
        item, _ = self.track()
        self.assertIn("removed", item["reasons"])
        self.append(TOKYO, observation(status="調査中"))
        item, _ = self.track()
        self.assertTrue({"restored", "identity"}.issubset(item["reasons"]))

    def test_cited_fact_returns_to_the_original_wording_but_still_needs_a_review(self):
        self.append(TOKYO, observation(status="調査中"))
        self.article()
        self.spec["projects"][0]["evidence"]["anchor"]["expect"]["/status"] = "調査中"
        self.append(TOKYO, observation(status="縦覧中"))
        changed, _ = self.track()
        self.assertIn("evidence", changed["reasons"])
        self.append(TOKYO, observation(status="調査中"))
        restored, _ = self.track()
        self.assertEqual(restored["reasons"], ["progress", "reverted"])
        self.assertEqual(restored["status"], "recheck")
        self.assertIn("途中の版", restored["records"][0]["changes"][0]["label"])

    def test_first_pdf_does_not_expire_the_text_but_same_url_replacement_does(self):
        row = observation(documents=[{"url": PDF}])
        self.append(TOKYO, row)
        self.article()
        self.append(TOKYO, row, pdfFingerprints={PDF: {"sha256": "b" * 64}})
        old_item, prior = self.track()
        self.assertEqual(old_item["status"], "steady")
        self.append(TOKYO, row, pdfFingerprints={PDF: {"sha256": "c" * 64}})
        item, _ = self.track(baseline=prior)
        self.assertIn("document", item["reasons"])
        self.assertIn("identity", item["reasons"])

    def test_unconfirmed_route_and_graph_conflict_do_not_get_a_steady_baseline(self):
        self.pair()
        self.article()
        pending, baseline = self.track()
        self.assertEqual((pending["reasons"], baseline), (["pending"], {}))
        with budget.connect(self.db_path, create=True) as db:
            voter = Voter(db, key="mock", limit=9)
            item, baseline = self.track(provider=voter)
            self.assertEqual((item["status"], voter.sent), ("steady", 2))
            self.assertEqual(item["records"][1]["role"], "same")
            report = build_report(records.inventory(self.root), voter)
            with patch("project_links.tracking._family", return_value={TOKYO + ":1": "anchor"}):
                lost, _ = self.track(baseline=baseline, provider=voter)
            self.assertIn("link", lost["reasons"])
            self.assertEqual(lost["records"][1]["state"], "detached")
            self.assertIn("同じ事業", lost["records"][1]["changes"][0]["before"])
            edge = report["decisions"][0]
            edge.update(reason="detail_conflict", relation="hold")
            self.assertEqual(tracking._risks(report, {TOKYO + ":1"}), {"conflict"})
            self.assertFalse(tracking._risks(report, {"another:5"}))

    def test_uncited_matched_row_can_change_and_return_between_checks(self):
        self.pair()
        self.article()
        with budget.connect(self.db_path, create=True) as db:
            voter = Voter(db, key="mock", limit=8)
            _, baseline = self.track(provider=voter)
            source = "mlit-urban-certifications"
            ref = records.inventory(self.root)["sources"][source]
            listing = history.frames(self.root, source, ref)[-1].rows[source + ":11"]
            self.append(source, {**listing.raw, "changedOn": ["2026-01-01"]})
            self.append(source, listing.raw)
            changed, _ = self.track(provider=voter, baseline=baseline)
            self.assertIn("progress", changed["reasons"])
            self.assertEqual(changed["records"][1]["changes"][0]["before"], "2026-01-01")
            self.assertEqual(voter.sent, 2)

    def test_secondary_store_keys_and_endpoints_are_scoped_to_their_rows(self):
        base = {"noticeId": "a", "storeName": "店舗", "lawArticle": "5条", "filedOn": "2026-01-11"}
        source = "osaka-city-retail-inspections"
        def store(row):
            data = {"facts": {"notices": [row]}}
            local, _, _, title, row = next(records._rows(source, data))
            return history._listing(source, data, local, title, row)
        a, b = store(base), store({**base, "lawArticle": "6条"})
        self.assertNotEqual(a.key, b.key)
        frame = history.Frame("t", "sha", {a.key: a, b.key: b})
        self.assertEqual(len(history.select(frame, source, {"at": "/facts/notices", "key": "noticeId", "value": "a"})), 2)
        link = {"areaCode": "13108", "relation": "endpoint", "quote": "起点"}
        report = {"records": {"row": {"locations": [], "kind": "assessment"}},
                  "locationDecisions": [{"relation": "confirmed", "record": "row", "links": [link]}]}
        self.assertEqual(tracking._location(report, "row", "13108")[:2], ("endpoint", "起点"))
        self.assertEqual(tracking._location(report, "row", "13101")[:2], ("other", None))

    def test_page_update_only_does_not_change_opening_target_and_progress_months_are_visible(self):
        source = "tokyo-yurakucho-progress"
        def row(date, months):
            raw = {"sourceUpdatedOn": date, "project": TITLE,
                   "facts": {"listedReports": [{"asOfMonth": month, "url": PDF} for month in months]}}
            return history._listing(source, raw, "project", TITLE, {})
        a = row("2026-01-12", ["2025-12"])
        b = row("2026-02-02", ["2025-12"])
        c = row("2026-02-02", ["2025-12", "2026-01"])
        self.assertFalse(history.difference(a, b))
        self.assertFalse(tracking._detail(a, b))
        self.assertEqual(tracking._detail(a, b, True)[0]["after"], "2026-02-02")
        self.assertEqual(tracking._detail(b, c)[0]["after"], "2025-12、2026-01")
        self.assertNotIn(PDF, str(tracking._detail(b, c)))

    def test_opening_target_reversal_survives_an_unrelated_date_change(self):
        source = "tokyo-yurakucho-progress"
        key = source + ":project"
        frames = []
        for day, target in enumerate(["春", "夏", "春", "春"], 1):
            date = f"2026-01-0{day}"
            raw = {"sourceUpdatedOn": date, "project": TITLE, "facts": {"openingTarget": target}}
            row = history._listing(source, raw, "project", TITLE, {})
            frames.append(history.Frame(date, "test", {key: row}))
        observed = {"collector": source, "expect": {"/sourceUpdatedOn": "2026-01-01", "/facts/openingTarget": "春"}}
        state, _, edits, reasons = tracking._compare(frames, key, {"ward": (0, observed)},
                                                       {"validSince": "2026-01-01"}, None)
        self.assertEqual((state, reasons), ("updated", {"progress", "evidence"}))
        self.assertEqual([(d["label"], d["before"], d["after"]) for d in edits],
                         [("資料の更新日", "2026-01-01", "2026-01-04"), ("開業目標（途中の版から元の記載へ）", "夏", "春")])

    def test_untrusted_detail_redirect_cannot_supply_an_address(self):
        row = observation(url=PDF, detail={"url": PDF + "x", "facts": {"location": "別の町"}})
        listing = history._listing(TOKYO, {}, "1", TITLE, row)
        self.assertNotIn("detail", listing.raw)
        self.assertNotIn("別の町", str(listing.facts))

    def test_source_rows_are_checked_before_resolving(self):
        self.append(TOKYO, observation())
        self.article()
        original = deepcopy(self.spec)
        for change in ({"expect": {"/title": "別の案件"}}, {"collector": "not-a-source"}, {"sha256": "b" * 64},
                       {"observedAt": "2009-12-31T00:00:00Z"}, {"locator": "different"}):
            with self.subTest(change=change), self.assertRaises((ValueError, KeyError)):
                self.spec = deepcopy(original)
                self.spec["projects"][0]["evidence"]["anchor"].update(change)
                self.track()
