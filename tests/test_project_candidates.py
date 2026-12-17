from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from insights.inputs import digest
from insights.project_candidates import INDEX_URL, SOURCE, collect_candidates, main
from project_history_index import PUBLISHED, index_bytes, index_path


FIRST = "2026-12-01T01:00:00Z"
SECOND = "2026-12-04T01:00:00Z"
PRIMARY = "https://www.mlit.go.jp/toshi/example.pdf"


def certification(number, *, location="大阪府みどり市 （中央区の地区名）", **overrides):
    return {
        "id": str(number), "title": f"架空事業{number}", "region": location, "certifiedOn": "2022-10-21",
        "changedOn": [], "url": INDEX_URL, "areaCodes": ["27000"], "listed": True,
        "firstObservedAt": FIRST, "sourceLinks": [PRIMARY], **overrides,
    }


class ProjectCandidateTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.base / "fixture"
        registry = self.root / "data/published/resident-registry"
        registry.mkdir(parents=True)
        self.index = self.root / index_path(SOURCE)
        self.index.parent.mkdir(parents=True)
        self.history = self.root / PUBLISHED / SOURCE
        self.history.mkdir(parents=True)
        places = [
            ("27100", "みどり市", "大阪府", "designated_city", 2026),
            ("27101", "みどり市中央区", "大阪府", "designated_city_ward", 2026),
            ("27102", "みどり市旧区", "大阪府", "designated_city_ward", 2024),
            ("13103", "港区", "東京都", "special_ward", 2026),
        ]
        catalog = {"areas": [
            {"areaCode": code, "areaName": name, "prefectureName": prefecture,
             "geographyType": kind, "firstYear": 2014, "lastYear": last}
            for code, name, prefecture, kind, last in places
        ]}
        raw = json.dumps(catalog).encode()
        (registry / "catalog.json").write_bytes(raw)
        manifest = {"dataset": "resident-registry", "years": [2026],
                    "catalog": {"path": "catalog.json", "sha256": sha256(raw).hexdigest()},
                    "sha256": {row["areaCode"]: "1" * 64 for row in catalog["areas"]}}
        version = digest(manifest)
        manifest.update(version=version, areas={code: f"versions/{version}/{code}.json" for code in manifest["sha256"]})
        (registry / "current.json").write_text(json.dumps(manifest), encoding="utf-8")

    def adopt(self, stamp, rows, **overrides):
        raw = json.dumps({
            "schemaVersion": 1, "source": SOURCE, "url": INDEX_URL, "publisher": "国土交通省",
            "project": "認定民間都市再生事業計画一覧", "areaCodes": [], "projects": rows,
            "observedAt": stamp, "baselineObservedAt": FIRST, "pdfFingerprints": {}, "originals": [], **overrides,
        }).encode()
        path = self.history / (stamp.replace(":", "-") + ".json")
        path.write_bytes(raw)
        self.index.write_bytes(index_bytes(SOURCE, [(path.name, raw)], self.index.read_bytes() if self.index.exists() else None))
        return path

    def test_initial_inventory_only_matches_whole_locality_names(self):
        self.adopt(FIRST, [
            certification(1),
            certification(2, location="大阪府みどり市中央区(架空駅周辺地域）"),
            certification(3, location="大阪府 （みどり市中央区）"),
            certification(4, location="みどり市中央区"),
            certification(5, location="大阪府みどり市旧区"),
            certification(6, location="大阪府みどり市中央区一丁目"),
            certification(7, location="東京都港区", areaCodes=["13000"]),
            certification(8, location="東京都港区", areaCodes=["27000"]),
        ])
        result = collect_candidates(self.root)
        self.assertEqual(result["visibility"], "private_review")
        self.assertIsNone(result["source"]["previous"])
        self.assertEqual(result["summary"]["byStatus"]["initial_inventory"], 8)
        self.assertEqual(result["summary"]["matchedAreaCount"], 3)
        self.assertEqual(result["summary"]["unmatchedAreaCount"], 5)
        matches = [row["areaCandidate"]["areaCode"] if row["areaCandidate"] else None for row in result["candidates"]]
        self.assertEqual(matches, ["27100", "27101", None, None, None, None, "13103", None])

    def test_classifies_observed_changes_without_reinterpreting_the_certification_date(self):
        self.adopt(FIRST, [certification(1), certification(2), certification(3), certification(4, listed=False)])
        self.adopt(SECOND, [
            certification(1, changedOn=["2025-06-30"]), certification(2, listed=False),
            certification(4), certification(5, firstObservedAt=SECOND),
        ], pdfFingerprints={PRIMARY: {"sha256": "2" * 64}})
        rows = {row["certificationNumber"]: row for row in collect_candidates(self.root)["candidates"]}
        self.assertEqual(rows["1"]["status"], "changed_listing")
        self.assertEqual(rows["1"]["changedFields"], ["changedOn"])
        self.assertEqual(rows["2"]["status"], "possible_withdrawal")
        self.assertIs(rows["2"]["listedInLatest"], False)
        self.assertEqual(rows["3"]["status"], "possible_withdrawal")
        self.assertIsNone(rows["3"]["listedInLatest"])
        self.assertEqual(rows["4"]["status"], "relisted")
        self.assertEqual(rows["5"]["status"], "newly_listed")
        self.assertEqual(rows["5"]["certifiedOn"], "2022-10-21")
        self.assertEqual(rows["5"]["firstObservedAt"], SECOND)

    def test_documents_are_compared_only_if_both_versions_were_fingerprinted(self):
        other = "https://www.mlit.go.jp/toshi/another.pdf"
        rows = [certification(1), certification(2, sourceLinks=[other])]
        self.adopt(FIRST, rows, pdfFingerprints={PRIMARY: {"sha256": "1" * 64}})
        self.adopt(SECOND, rows, pdfFingerprints={PRIMARY: {"sha256": "2" * 64}, other: {"sha256": "3" * 64}})
        result = collect_candidates(self.root)
        self.assertEqual(result["candidates"][0]["changedFields"], ["primaryDocumentSha256"])
        self.assertEqual(result["candidates"][1]["status"], "unchanged_listing")
        self.assertEqual(result["summary"]["newDocumentFingerprints"], 1)

    def test_does_not_read_unindexed_files_and_rejects_an_indexed_checksum_mismatch(self):
        prior = self.adopt(FIRST, [certification(1)])
        self.adopt(SECOND, [certification(1)])
        (self.history / "2099-12-31T00-00-00Z.json").write_bytes(b"unindexed")
        self.assertEqual(collect_candidates(self.root)["source"]["latest"]["observedAt"], SECOND)
        prior.write_bytes(prior.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            collect_candidates(self.root)

    def test_rejects_wrong_observation_identity_and_nonofficial_document(self):
        path = self.adopt(FIRST, [certification(1, sourceLinks=["https://www.mlit.go.jp.example.org/report.pdf"])])
        with self.assertRaisesRegex(ValueError, "document URL"):
            collect_candidates(self.root)
        body = json.loads(path.read_bytes())
        body["observedAt"] = SECOND
        path.write_text(json.dumps(body), encoding="utf-8")
        self.index.write_bytes(index_bytes(SOURCE, [(path.name, path.read_bytes())]))
        with self.assertRaisesRegex(ValueError, "Invalid adopted MLIT observation"):
            collect_candidates(self.root)

    def test_cli_writes_private_file_and_refuses_repository_destination(self):
        self.adopt(FIRST, [certification(1)])
        result = self.base / "private" / "candidates.json"
        with redirect_stdout(StringIO()):
            main(["--ledger", str(self.root), "--out", str(result)])
        self.assertEqual(result.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(result.read_bytes())["summary"]["candidateCount"], 1)
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            main(["--ledger", str(self.root), "--out", str(self.root / "candidates.json")])
        self.assertFalse((self.root / "candidates.json").exists())


if __name__ == "__main__":
    unittest.main()
