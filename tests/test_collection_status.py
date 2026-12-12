"""Exercise the collection status CLI against local Git and pull fixtures."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "collection_status.py"
REPOSITORY = "example/urban-ledger"
NOW = "2026-12-12T12:30:00Z"


class CollectionStatusTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.git("init", "--quiet", "--initial-branch=main")
        self.git("config", "user.name", "Collection Test")
        self.git("config", "user.email", "test@example.com")
        self.git("remote", "add", "origin", f"git@github.com:{REPOSITORY}.git")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

    def write(self, name, data):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def publish_statistics(self, source, version, **fields):
        identity = {"itemCode": "3001"} if source == "retail-rent" else {"dataset": source}
        self.write(f"data/published/{source}/current.json", {**identity, "version": version, **fields})

    def observe(self, source, at, **fields):
        self.write(f"data/published/project-history/{source}/{at.replace(':', '-')}.json",
                   {"source": source, "observedAt": at, **fields})

    def commit(self):
        self.git("add", "data")
        self.git("commit", "--quiet", "-m", "fixture")
        return self.git("rev-parse", "HEAD")

    def pull(self, number, branch, head, *, state="open", base="main", repository=REPOSITORY):
        return {"number": number, "created_at": "2026-12-10T13:00:00Z", "state": state,
                "head": {"ref": branch, "sha": head, "repo": {"full_name": repository}},
                "base": {"ref": base, "repo": {"full_name": REPOSITORY}}}

    def status(self, pulls):
        path = self.write("pulls.json", pulls)
        return json.loads(subprocess.check_output([
            sys.executable, "-B", str(SCRIPT), "--pulls-json", str(path), "--now", NOW,
        ], cwd=self.repo, text=True))

    def test_reads_exact_refs_and_classifies_pending_reviews(self):
        source = "tokyo-yurakucho"
        accepted_at = "2026-12-09T08:00:00Z"
        proposed_at = "2026-12-11T08:00:00Z"
        self.publish_statistics("retail-rent", "a" * 64, through="2026-09")
        self.publish_statistics("resident-ages", "b" * 64, years=[2025, 2026])
        self.observe(source, accepted_at)
        accepted = self.commit()
        self.git("update-ref", "refs/remotes/origin/main", accepted)
        self.publish_statistics("retail-rent", "c" * 64, through="2026-10")
        self.observe(source, proposed_at)
        proposed = self.commit()
        statistics_branch = "automation/retail-rent-review"
        self.git("update-ref", f"refs/remotes/origin/{statistics_branch}", proposed)
        self.publish_statistics("retail-rent", "d" * 64, through="2026-11")

        report = self.status([
            self.pull(32, statistics_branch, "e" * 40),
            self.pull(31, "automation/retail-rent-123-1", proposed),
            self.pull(39, statistics_branch, proposed, state="closed"),
            self.pull(40, statistics_branch, proposed, repository="fork/urban-ledger"),
            self.pull(41, statistics_branch, proposed, base="feature"),
            self.pull(42, "automation/unknown-review", proposed),
            self.pull(43, f"automation/project-history-{source}", proposed),
        ])

        self.assertEqual(report["accepted_main_sha"], accepted)
        self.assertEqual(report["worker_deployment"], "unknown")
        sources = report["sources"]
        retail = sources["retail-rent"]
        self.assertEqual(retail["accepted"], {"version": "a" * 64, "through": "2026-09"})
        self.assertEqual(retail["pending"], [
            {"number": 31, "age_days": 1, "head_sha": proposed,
             "proposed": {"version": "c" * 64, "through": "2026-10"}},
            {"number": 32, "age_days": 1, "head_sha": "e" * 40, "proposed": None},
        ])
        self.assertEqual(sources[source]["accepted"], {"latest_observation": accepted_at})
        self.assertEqual(sources[source]["pending"][0]["proposed"], {"latest_observation": proposed_at})
        self.assertEqual(sources["resident-ages"]["accepted"]["through"], 2026)
        self.assertEqual(sources["census-small-areas"], {"accepted": None, "pending": []})
        self.assertEqual(sources["aichi-eia"], {"accepted": None, "pending": []})
        self.assertNotIn("unknown", sources)


if __name__ == "__main__":
    unittest.main()
