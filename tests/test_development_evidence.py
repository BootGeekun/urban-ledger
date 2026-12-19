from copy import deepcopy
from datetime import date
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from development_drafts.evidence import MINISTRY, REFERENCE, _digest, load_cases
from insights.project_candidates import INDEX_URL, SOURCE
from project_history_index import PUBLISHED, index_bytes, index_path


TODAY = date(2026, 12, 30)
FIRST = "2026-12-01T00:00:00Z"
PRESS = "https://www.mlit.go.jp/report/press/toshi05_hh_000001.html"
PDF = "https://www.mlit.go.jp/report/press/content/000001.pdf"


def listing(number, **extra):
    return {
        "id": str(number), "title": "架空の駅前計画", "region": "福岡県福岡市 （試験区域）",
        "certifiedOn": "2026-10-01", "changedOn": [], "areaCodes": ["40000"],
        "listed": True, "firstObservedAt": FIRST, "url": INDEX_URL, "sourceLinks": [PRESS], **extra,
    }


class DevelopmentEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        registry = Path("data/published/resident-registry")
        (self.root / registry).mkdir(parents=True)
        for name in ("current.json", "catalog.json"):
            shutil.copyfile(ROOT / registry / name, self.root / registry / name)
        self.index = self.root / index_path(SOURCE)
        self.index.parent.mkdir(parents=True)
        self.history = self.root / PUBLISHED / SOURCE
        self.history.mkdir(parents=True)
        self.data = self.root / REFERENCE
        self.data.mkdir(parents=True)
        self.rows = [listing(1), listing(2, title="以前の計画", sourceLinks=[PDF])]
        self.day = 1
        baseline = self.adopt()
        self.card = {
            "anchor": baseline, "name": self.rows[0]["title"], "areaCode": "40133", "area": "福岡県福岡市中央区",
            "announcement": PRESS, "reviewBy": "2027-01-31", "question": "いつ通れるか。",
            "sources": {
                MINISTRY: {"url": PDF, "sha256": "1" * 64},
                "市資料": {"url": "https://www.city.fukuoka.lg.jp/plan.pdf", "sha256": "2" * 64},
            },
            "facts": {"route": "【国土交通省 p.1】駅前の通路の計画。", "use": "【市資料 p.2】店舗の計画。"},
        }
        self.records = {"1": self.card}
        self.policy = {"schemaVersion": 1, "source": SOURCE, "baseline": baseline,
                       "reviews": {"1": _digest(["1", self.card])}, "withdrawn": []}
        self.write_reference()

    def write_reference(self):
        for name, data in (("approved", self.policy), ("reviewed", self.records)):
            (self.data / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")

    @property
    def stamp(self):
        return f"2026-12-{self.day:02d}T00:00:00Z"

    def adopt(self, proofs=None):
        stamp = self.stamp
        self.day += 1
        body = json.dumps({
            "schemaVersion": 1, "source": SOURCE, "url": INDEX_URL, "publisher": MINISTRY,
            "project": "認定民間都市再生事業計画一覧", "areaCodes": [], "projects": self.rows,
            "observedAt": stamp, "baselineObservedAt": FIRST, "pdfFingerprints": proofs or {}, "originals": [],
        }).encode()
        path = self.history / (stamp.replace(":", "-") + ".json")
        path.write_bytes(body)
        previous = self.index.read_bytes() if self.index.exists() else None
        self.index.write_bytes(index_bytes(SOURCE, [(path.name, body)], previous))
        return json.loads(self.index.read_bytes())["observations"][-1]["sha256"]

    def cases(self, as_of=TODAY):
        return {row["id"]: row for row in load_cases(self.root, as_of=as_of)}

    def test_reviewed_ward_only_and_irrelevant_editions(self):
        cases = self.cases()
        self.assertEqual(set(cases), {"1"})
        self.assertEqual(cases["1"]["area"], "福岡県福岡市中央区")
        self.assertEqual(cases["1"]["sources"]["市資料"]["sha256"], "2" * 64)
        self.assertRegex(cases["1"]["evidence_id"], "^[0-9a-f]{64}$")
        (self.history / "2099-01-01T00-00-00Z.json").write_text("private")
        self.adopt({PDF: {"sha256": "1" * 64}})
        self.assertEqual(cases, self.cases())
        self.adopt({PDF: {"sha256": "1" * 64, "etag": "changed"}})
        self.assertEqual(cases, self.cases())

    def test_changing_or_removing_a_reviewed_row_requires_fresh_review_even_after_reversion(self):
        self.rows[0]["changedOn"] = ["2026-12-01"]
        self.adopt()
        self.assertNotIn("1", self.cases())
        self.rows[0]["changedOn"] = []
        self.card["anchor"] = self.adopt()
        self.assertNotIn("1", self.cases())
        self.policy["reviews"]["1"] = _digest(["1", self.card])
        self.write_reference()
        self.assertIn("1", self.cases())
        self.rows.pop(0)
        self.adopt()
        self.assertNotIn("1", self.cases())

    def test_withdrawal_and_relisting_do_not_revive_claims(self):
        self.rows[0]["listed"] = False
        self.adopt()
        self.assertNotIn("1", self.cases())
        self.rows[0]["listed"] = True
        self.adopt()
        self.assertNotIn("1", self.cases())

    def test_expiry_and_explicit_revocation(self):
        self.assertIn("1", self.cases(date(2027, 1, 30)))
        self.assertFalse(self.cases(date(2027, 1, 31)))
        self.policy["withdrawn"] = ["1", "2"]
        self.write_reference()
        self.rows[1]["title"] = "建替"
        self.adopt()
        self.assertFalse(self.cases())

    def test_ward_outside_adopted_city_and_changed_announcement_are_held(self):
        original = deepcopy(self.card)
        self.card.update(area="東京都中央区", areaCode="13102")
        self.policy["reviews"]["1"] = _digest(["1", self.card])
        self.write_reference()
        self.assertFalse(self.cases())
        self.records["1"] = original
        self.policy["reviews"]["1"] = _digest(["1", original])
        self.write_reference()
        self.rows[0]["sourceLinks"] = [PRESS.replace("000001", "000002")]
        self.adopt()
        self.assertFalse(self.cases())

    def test_unadopted_baseline_and_future_editions_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "Invalid date"):
            self.cases(date(2026, 11, 30))
        self.policy["baseline"] = "c" * 64
        self.write_reference()
        with self.assertRaisesRegex(ValueError, "baseline"):
            self.cases()

    def test_new_lead_exposes_only_number_area_dates_and_allowlisted_terms(self):
        self.rows.extend([
            listing(3, title="非公開の連絡先 駅前広場 https://example.org", firstObservedAt=self.stamp),
            listing(4, firstObservedAt=self.stamp, region="福岡県 （福岡市中央区）"),
            listing(5, firstObservedAt=self.stamp, listed=False),
            listing(6, firstObservedAt=self.stamp, private=True),
            listing(7, firstObservedAt=self.stamp, certifiedOn="2027-01-01"),
        ])
        changed = self.adopt()
        cases = self.cases()
        self.assertEqual(set(cases), {"1", "3"})
        lead = cases["3"]
        self.assertEqual((lead["question"], lead["area"], lead["source_digest"]), ("", "福岡県福岡市", changed))
        self.assertIn("広場", lead["facts"]["terms"])
        self.assertNotRegex(json.dumps(lead, ensure_ascii=False), "非公開|example|連絡先|試験区域")
        self.adopt()
        self.assertEqual(self.cases(), cases)

    def test_document_revisions_bind_discovery_and_invalidate_old_sources(self):
        self.adopt({PDF: {"sha256": "1" * 64}})
        self.assertNotIn("2", self.cases())
        self.adopt({PDF: {"sha256": "3" * 64}})
        cases = self.cases()
        self.assertEqual(set(cases), {"2"})
        self.adopt({PDF: {"sha256": "4" * 64}})
        self.assertNotEqual(cases["2"]["evidence_id"], self.cases()["2"]["evidence_id"])

    def test_later_approved_review_is_adopted_without_replaying_any_raw_text(self):
        self.rows.append(listing(3, firstObservedAt=self.stamp, title="架空の公園"))
        new = deepcopy(self.card)
        new.update(anchor=self.adopt(), name="架空の公園", reviewBy=None)
        self.records["3"] = new
        self.write_reference()
        before = self.cases()["3"]
        self.assertFalse(before["question"])
        self.policy["reviews"]["3"] = _digest(["3", new])
        self.write_reference()
        after = self.cases(date(2027, 2, 1))["3"]
        self.assertNotEqual(before["evidence_id"], after["evidence_id"])
        self.assertEqual(after["question"], new["question"])
        new["sources"]["市資料"]["sha256"] = "b" * 64
        self.write_reference()
        with self.assertRaisesRegex(ValueError, "changed MLIT review"):
            self.cases()
        self.policy["reviews"]["3"] = _digest(["3", new])
        self.write_reference()
        self.assertNotEqual(after["evidence_id"], self.cases()["3"]["evidence_id"])

    def test_malformed_or_untrusted_citations_never_reach_drafting(self):
        for bad in ({"announcement": "https://www.mlit.go.jp.invalid/test.html"},
                    {"facts": {"route": "出典なし", "use": "【別資料 p.2】店舗"}},
                    {"anchor": "f" * 64}, {"question": "https://example.org"}):
            with self.subTest(bad=bad):
                row = {**self.card, **bad}
                self.records["1"] = row
                self.policy["reviews"]["1"] = _digest(["1", row])
                self.write_reference()
                with self.assertRaises(ValueError):
                    self.cases()

    def test_duplicate_ids_links_and_checksum_mismatches_fail_closed(self):
        self.rows.append(listing(1))
        self.adopt()
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.cases()
        latest = sorted(self.history.iterdir())[-1]
        latest.write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            self.cases()
        path = self.data / "reviewed.json"
        path.write_text('{"1": {}, "1": {}}')
        with self.assertRaisesRegex(ValueError, "Duplicate field"):
            self.cases()
        path.unlink()
        path.symlink_to(latest)
        with self.assertRaisesRegex(ValueError, "Invalid adopted"):
            self.cases()


if __name__ == "__main__":
    unittest.main()
