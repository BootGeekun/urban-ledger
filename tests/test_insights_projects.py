from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from insights.projects import assemble, instant, markdown, private_location, under, write_private


class PrivateProjectReviewTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.collector = "yokohama-planning-inspections"
        self.stamp = "2026-01-01T00:00:00Z"
        self.index = self.root / "data/published/project-history-index" / self.collector / "current.json"
        self.snapshot = (self.root / "data/published/project-history" / self.collector
                         / (self.stamp.replace(":", "-") + ".json"))
        for file in (self.index, self.snapshot):
            file.parent.mkdir(parents=True)
        self.snapshot.write_bytes(json.dumps({"source": self.collector, "observedAt": self.stamp,
                                              "projects": [{"id": "fictional-case", "status": "proposal"}]}).encode())
        self.entry = {"observedAt": self.stamp, "sha256": sha256(self.snapshot.read_bytes()).hexdigest()}
        self.write_index([self.entry])
        self.spec = {"schemaVersion": 1, "projects": [{
            "id": "fictional-case", "title": "試験地区の架空道路",
            "regions": [{"code": "99999", "name": "試験市", "relation": "案の対象"}],
            "evidence": {"notice": {"kind": "observation", "url": "https://example.com/notice", "locator": "架空の告知",
                                    "collector": self.collector, **self.entry,
                                    "record": {"at": "/projects", "key": "id", "value": "fictional-case"},
                                    "expect": {"/status": "proposal"}}},
            "claims": [
                {"kind": "procedure", "role": "current", "asOf": "2026-01-01", "text": "架空の提出案内。",
                 "expiresAt": "2026-01-10T17:15:00+09:00", "evidence": ["notice"]},
                {"kind": "procedure", "role": "history", "asOf": "2026-01-01", "text": "架空の告知が出た。",
                 "evidence": ["notice"]},
            ],
            "readings": {"land": {"text": "決定図書を確認する。", "evidence": ["notice"]}},
            "unknown": ["決定は未確認。"], "watch": ["告知の変更。"],
        }]}

    def write_index(self, entries):
        self.index.write_text(json.dumps({"schemaVersion": 1, "source": self.collector, "observations": entries}))

    def build(self, now="2026-01-10T17:14:59+09:00"):
        return assemble(self.spec, self.root, self.root, instant(now))

    def test_time_boundary_expires_only_the_time_limited_claim(self):
        before = self.build()
        at_end = self.build("2026-01-10T17:15:00+09:00")
        self.assertEqual(before["visibility"], "private_review")
        self.assertEqual([c["state"] for c in before["projects"][0]["claims"]], ["review_only", "review_only"])
        self.assertEqual([c["state"] for c in at_end["projects"][0]["claims"]], ["expired", "review_only"])
        self.assertEqual(at_end["projects"][0]["state"], "needs_recheck")
        self.assertEqual(at_end["projects"][0]["readings"]["land"]["state"], "needs_recheck")
        self.assertEqual(before["projects"][0]["readings"]["land"]["state"], "review_only")
        self.assertIn("期限終了・履歴扱い", markdown(at_end))

    def test_already_historical_deadline_does_not_expire_current_material(self):
        self.spec["projects"][0]["claims"][0]["role"] = "history"
        report = self.build("2026-01-10T17:15:00+09:00")
        self.assertEqual(report["projects"][0]["state"], "review_only")
        self.assertEqual(report["projects"][0]["claims"][0]["state"], "expired")

    def test_failed_verification_never_renders_an_untrusted_link(self):
        self.spec["projects"][0]["evidence"]["notice"]["url"] = "javascript:print(1)"
        report = self.build()
        self.assertNotIn("javascript:", markdown(report))
        self.assertEqual(report["projects"][0]["readings"]["land"]["state"], "needs_recheck")

    def test_new_adopted_snapshot_requires_review_of_the_pinned_record(self):
        self.write_index([self.entry, {"observedAt": "2026-01-03T00:00:00Z", "sha256": "e" * 64}])
        project = self.build()["projects"][0]
        self.assertEqual(project["state"], "needs_recheck")
        self.assertEqual(project["evidenceChecks"]["notice"]["reason"], "Adopted observation changed")

    def test_hash_and_selected_row_are_both_checked(self):
        self.snapshot.write_bytes(self.snapshot.read_bytes() + b" ")
        result = self.build()["projects"][0]["evidenceChecks"]["notice"]
        self.assertEqual(result["reason"], "Pinned bytes changed")
        self.spec["projects"][0]["evidence"]["notice"]["expect"]["/status"] = "approved"
        self.snapshot.write_bytes(self.snapshot.read_bytes()[:-1])
        result = self.build()["projects"][0]["evidenceChecks"]["notice"]
        self.assertEqual(result["reason"], "Selected evidence value changed")

    def test_observation_cannot_establish_facts_before_its_date(self):
        project = self.build("2025-12-31T23:59:59Z")["projects"][0]
        self.assertEqual(project["state"], "needs_recheck")
        self.assertIn("later than the review time", project["evidenceChecks"]["notice"]["reason"])

    def test_outlook_names_the_publisher_and_renders_separately_from_facts(self):
        plan = {"kind": "plan", "role": "current", "asOf": "2026-01-01",
                "text": "将来の開業を計画。", "evidence": ["notice"]}
        self.spec["projects"][0]["claims"].append(plan)
        with self.assertRaisesRegex(ValueError, "attributed publisher"):
            self.build()
        plan["publisher"] = "架空交通事業者"
        draft = markdown(self.build())
        facts, outlook = draft.split("### 事業者・行政が示す目標・予定・試算")
        self.assertIn("架空の告知が出た。", facts)
        self.assertNotIn(plan["text"], facts)
        self.assertIn(f"（架空交通事業者、2026-01-01） {plan['text']}", outlook)
        self.assertIn("### 街模様の読み解きと次に確認すること", outlook)

    def test_private_path_and_permissions(self):
        with self.assertRaises(ValueError):
            under(self.root, "../outside")
        output = self.root / "review.json"
        write_private(output, "private")
        self.assertEqual(output.stat().st_mode & 0o077, 0)
        self.assertEqual(output.read_text(), "private")

    def test_drafts_may_not_be_written_into_a_site_or_another_git_checkout(self):
        site = self.root / "web"
        ledger = self.root / "ledger"
        site.mkdir()
        private_location(self.root / "private", ledger)
        for marker in (".git", "wrangler.jsonc", "vite.config.ts"):
            with self.subTest(marker=marker):
                (site / marker).touch()
                with self.assertRaisesRegex(ValueError, "private review"):
                    private_location(site / "public" / "review", ledger)
                (site / marker).unlink()
        with self.assertRaisesRegex(ValueError, "private review"):
            private_location(ledger / "data", ledger)


if __name__ == "__main__":
    unittest.main()
