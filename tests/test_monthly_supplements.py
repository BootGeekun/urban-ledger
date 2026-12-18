from contextlib import chdir
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import insights_pr as pr
from insights.inputs import digest
from publish_retail_rent import json_bytes


class MonthlyPublications(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        pr.git("init", "--quiet", "--initial-branch=main")
        pr.git("config", "user.name", "Test")
        pr.git("config", "user.email", "test@example.com")
        pr.git("config", "commit.gpgsign", "false")
        Path(pr.PUBLICATION).mkdir(parents=True)
        Path(pr.CATALOG.decode()).write_bytes(json_bytes({"version": "a" * 64}))
        for name in pr.SUPPLEMENTS:
            self.publish(name, 1)
        pr.git("add", "--all")
        pr.git("commit", "-qm", "base")
        self.base = pr.sha(pr.git("rev-parse", "HEAD"))
        self.summary = {"version": "a" * 64, "changed": 0, "removed": 0, "supplements": pr.supplement_versions()}

    def publish(self, name, value):
        area = Path("data/published", name, "areas/13121.json")
        area.parent.mkdir(parents=True, exist_ok=True)
        doc = {"schemaVersion": 1, "dataset": name, "sha256": {}}
        if value is not None:
            data = json_bytes({"areaCode": "13121", "sample": value})
            area.write_bytes(data)
            doc["sha256"]["13121"] = sha256(data).hexdigest()
        else:
            area.unlink()
        doc["version"] = digest(doc)
        doc["areas"] = {k: f"versions/{doc['version']}/{k}.json" for k in doc["sha256"]}
        (area.parent.parent / "current.json").write_bytes(json_bytes(doc))
        return area

    def test_publishing_only_new_supplements_changes_the_review_id(self):
        self.assertFalse(pr.verify_tree(self.base, pr.prepare_tree(self.base), self.summary))
        older = pr.publication_version(self.summary)
        self.publish("family-services", 2)
        self.publish("insight-comparisons", None)
        tree = pr.prepare_tree(self.base)
        with self.assertRaises(pr.UpdateError):
            pr.verify_tree(self.base, tree, self.summary)
        self.summary["supplements"] = pr.supplement_versions()
        self.assertNotEqual(pr.publication_version(self.summary), older)
        self.assertTrue(pr.verify_tree(self.base, tree, self.summary))
        self.assertEqual(pr.git("diff", "--cached", "--name-only"), b"")

    def test_reject_unindexed_payload_or_mismatched_bytes(self):
        area = self.publish("family-services", 2)
        self.summary["supplements"] = pr.supplement_versions()
        area.write_bytes(b"{}")
        with self.assertRaises(pr.UpdateError):
            pr.verify_tree(self.base, pr.prepare_tree(self.base), self.summary)
        area.with_name("27144.json").write_bytes(b"{}")
        with self.assertRaises(pr.UpdateError):
            pr.verify_tree(self.base, pr.prepare_tree(self.base), self.summary)
        area.with_name("draft.txt").write_text("not approved")
        with self.assertRaises(pr.UpdateError):
            pr.prepare_tree(self.base)

    def test_no_drafts_or_live_retrieval_in_publication(self):
        flow = (ROOT / ".github/workflows/update-regional-insights.yml").read_text()
        for name in pr.SUPPLEMENTS:
            self.assertEqual(flow.count(f"scripts/publish_{name.replace('-', '_')}.py --update"), 2)
            self.assertIn(f"data/published/{name}", flow)
        self.assertNotIn("draft_regional_insight", flow)
        self.assertNotIn("OPENAI_API_KEY", flow)
        self.assertNotIn("update_family_source", flow)


if __name__ == "__main__":
    unittest.main()
