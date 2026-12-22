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

    def test_family_versions_come_from_survey_manifests_at_the_exact_revision(self):
        def record(source, years, revision, **override):
            self.write(f"data/raw/{source}/manifest.json", {
                "schemaVersion": 1, "source": source, "revision": revision,
                "discovery": {"years": years, "planYears": [2030]}, **override,
            })

        record("family-after-school", [2024, 2025], "d" * 64)
        record("family-childcare", [2025, 2026], "a" * 64)
        record("family-medical-aid", ["2025", "2026"], "x")
        record("family-schools", [], "c" * 64)
        accepted = self.commit()
        self.git("update-ref", "refs/remotes/origin/main", accepted)
        record("family-childcare", [2025, 2026], "b" * 64)
        proposed = self.commit()
        record("family-childcare", [2099], "f" * 64)
        sources = self.status([self.pull(42, "automation/family-childcare-review", proposed)])["sources"]
        self.assertEqual(sources["family-childcare"]["accepted"], {"through": 2026, "version": "a" * 64})
        self.assertEqual(sources["family-childcare"]["pending"][0]["proposed"],
                         {"through": 2026, "version": "b" * 64})
        self.assertEqual(sources["family-after-school"]["accepted"], {"through": 2025, "version": "d" * 64})
        self.assertIsNone(sources["family-medical-aid"]["accepted"])
        self.assertIsNone(sources["family-schools"]["accepted"])

    def test_groups_project_collectors_by_management_domain(self):
        self.observe("tokyo-yurakucho", "2026-12-09T08:00:00Z")
        accepted = self.commit()
        self.git("update-ref", "refs/remotes/origin/main", accepted)

        report = self.status([
            self.pull(31, "automation/project-history-osaka-naniwasuji", accepted),
            self.pull(32, "automation/project-history-osaka-pref-eia", "e" * 40),
            self.pull(33, "automation/project-history-osaka-retail-new-fy2026", accepted, state="closed"),
            self.pull(34, "automation/project-history-tokyo-eia", accepted),
            self.pull(35, "automation/project-history-tokyo-yurakucho", accepted),
            self.pull(36, "automation/retail-rent-review", accepted),
        ])

        projects = report["projects"]
        self.assertEqual(projects["source_count"], 13)
        self.assertEqual(projects["collector_count"], 20)
        domains = projects["sources"]
        self.assertEqual(set(domains), {
            "city.fukuoka.lg.jp", "city.tokyo-nakano.lg.jp", "hakozaki-block.jp", "kr-railway.co.jp",
            "city.koto.lg.jp", "city.nagoya.jp", "city.osaka.lg.jp", "city.yokohama.lg.jp",
            "metro.tokyo.lg.jp", "mlit.go.jp", "pref.aichi.jp", "pref.osaka.lg.jp", "tokyometro-newline.jp",
        })
        self.assertEqual(domains["pref.osaka.lg.jp"], {
            "name": "大阪府",
            "collectors": ["osaka-naniwasuji", "osaka-pref-eia", "osaka-retail-new-fy2026"],
            "pending_pr_count": 2,
        })
        self.assertEqual(domains["city.osaka.lg.jp"]["pending_pr_count"], 0)
        self.assertEqual(domains["city.yokohama.lg.jp"]["collectors"],
                         ["yokohama-eia", "yokohama-planning-inspections"])
        self.assertEqual(domains["metro.tokyo.lg.jp"], {
            "name": "東京都", "collectors": ["tokyo-eia", "tokyo-planning-council"], "pending_pr_count": 1,
        })
        self.assertEqual(domains["city.koto.lg.jp"], {
            "name": "江東区", "collectors": ["tokyo-yurakucho"], "pending_pr_count": 1,
        })
        self.assertEqual(domains["tokyometro-newline.jp"], {
            "name": "東京メトロ", "collectors": ["tokyo-yurakucho-progress"], "pending_pr_count": 0,
        })
        self.assertEqual(sum(domain["pending_pr_count"] for domain in domains.values()), 4)
        self.assertEqual([pr["number"] for pr in report["sources"]["osaka-naniwasuji"]["pending"]], [31])
        self.assertEqual([pr["number"] for pr in report["sources"]["osaka-pref-eia"]["pending"]], [32])
        self.assertEqual(report["sources"]["osaka-retail-new-fy2026"]["pending"], [])


if __name__ == "__main__":
    unittest.main()
