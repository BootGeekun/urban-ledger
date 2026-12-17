from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from insights.inputs import digest
from insights.project_release import DATASET, MAX_PUBLIC_FILE_BYTES, PUBLIC, stage_release, verify_release
from publish_retail_rent import json_bytes


CODE = "01888"
AS_OF = "2024-02-29T12:15:30.1+09:00"
END = "2024-04-01T00:00:00+09:00"
AT_EDITION = "2024-02-29T03:15:30.100000Z"
SOURCE = "https://example.org/record.pdf#page=4"


def release_area():
    reading = {"headline": "架空の要点", "reading": "架空の読み方", "claimIds": ["history"], "tableIds": ["population"]}
    decision = {**reading, "changesIf": "架空の判断条件"}
    claim = {"kind": "procedure", "asOf": "資料公表日", "text": "架空の手続", "evidence": ["official"]}
    project = {
        "id": "sample", "title": "架空の計画", "areaCode": CODE, "areaName": "架空市", "category": "公共施設", "scope": "市内",
        "identity": {"issuer": "架空市", "name": "架空の施行計画", "anchor": "official", "record": "42",
                     "collector": "sample", "site": "架空市"},
        "basis": "a" * 64, "reviewBy": END, "state": "approved", "focus": "move", "lead": reading,
        "sources": {"official": {"url": SOURCE, "locator": "4ページ"}},
        "timeline": [{**claim, "id": "history", "role": "history", "eventDate": "2024-02-28",
                      "expiresAt": AT_EDITION, "state": "expired"},
                     {**claim, "id": "current", "role": "current", "expiresAt": END, "state": "current"}],
        "changes": [{"before": "history", "after": "current", "note": "架空の変更"}],
        "related": [], "decisions": {goal: decision for goal in ("sell", "buy", "move", "land")},
        "comparisons": [{"id": "population", "dataset": "resident-registry", "title": "架空の人口",
                         "unit": "人", "periodKind": "year", "periods": ["2023", "2024"],
                         "series": [{"label": "架空市", "values": [None, 50], "counts": [None, 2]}],
                         "summary": "架空の集計", "method": "架空の原表", "caution": "集計時点に注意",
                         "credit": "架空市", "sources": [SOURCE], "claimId": "history"}],
        "unknown": ["情報未確認"], "watch": ["要確認"], "limits": [],
    }
    other = {**deepcopy(project), "id": "other", "title": "架空の別計画"}
    other["identity"]["record"] = "43"
    project["related"] = [{"id": "other", "title": other["title"], "here": "history", "there": "current", "note": "架空の接点"}]
    return {**PUBLIC, "areaCode": CODE, "asOf": AS_OF, "projects": [project, other]}


class PublicReleaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def repack(self, bundle, *, raw=None):
        folder = self.root / "repacked"
        (folder / "areas").mkdir(parents=True, exist_ok=True)
        body = raw if raw is not None else json_bytes(bundle)
        (folder / "areas" / f"{CODE}.json").write_bytes(body)
        manifest = {**PUBLIC, "dataset": DATASET, "sha256": {CODE: sha256(body).hexdigest()}}
        version = digest(manifest)
        manifest.update(version=version, areas={CODE: f"versions/{version}/{CODE}.json"})
        (folder / "current.json").write_bytes(json_bytes(manifest))
        return folder

    def test_old_approved_editions_verify_at_as_of(self):
        folder = self.root / "staged"
        stage_release({CODE: release_area()}, folder)
        verify_release(folder)
        manifest = json.loads((folder / "current.json").read_bytes())
        self.assertEqual(manifest["areas"], {CODE: f"versions/{manifest['version']}/{CODE}.json"})

    def test_repacked_files_with_extra_fields_are_rejected_at_every_level(self):
        def contaminants(bundle):
            project = bundle["projects"][0]
            table = project["comparisons"][0]
            return {"bundle": bundle, "project": project, "identity": project["identity"],
                    "source": project["sources"]["official"], "claim": project["timeline"][0], "table": table,
                    "series": table["series"][0], "lead": project["lead"], "decision": project["decisions"]["buy"],
                    "change": project["changes"][0], "related": project["related"][0]}

        for level in contaminants(release_area()):
            with self.subTest(level=level), self.assertRaisesRegex(ValueError, "public report fields"):
                bundle = release_area()
                contaminants(bundle)[level]["draftNote"] = "未承認の架空メモ"
                verify_release(self.repack(bundle))

    def test_current_deadline_must_postdate_edition_and_history_state_must_match(self):
        for item, update in (
            ("current", {"expiresAt": AT_EDITION}),
            ("current", {"expiresAt": "2024-02-29T03:15:30.100900Z"}),
            ("current", {"expiresAt": AT_EDITION, "state": "expired"}),
            ("history", {"state": "current"}),
            ("history", {"expiresAt": END}),
            ("history", {"expiresAt": "2024-02-29T11:15:30+08:60"}),
            ("project", {"reviewBy": AT_EDITION}),
        ):
            with self.subTest(item=item, update=update), self.assertRaises(ValueError):
                bundle = release_area()
                project = bundle["projects"][0]
                target = project if item == "project" else next(c for c in project["timeline"] if c["id"] == item)
                target.update(update)
                verify_release(self.repack(bundle))

    def test_related_links_must_match_the_exact_local_case_and_claim(self):
        for update in ({"id": "sample"}, {"id": "unapproved"}, {"title": "架空の旧名"},
                       {"here": "missing"}, {"there": "missing"}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                bundle = release_area()
                bundle["projects"][0]["related"][0].update(update)
                verify_release(self.repack(bundle))

    def test_release_rejects_future_procedures_inverted_dates_and_duplicate_official_identity(self):
        bundle = release_area()
        project = bundle["projects"][0]
        current = project["timeline"][1]
        current["eventDate"] = "2024-03-01"
        with self.assertRaisesRegex(ValueError, "completed procedure"):
            verify_release(self.repack(bundle))
        current["kind"] = "plan"
        verify_release(self.repack(bundle))
        current["eventDate"] = "2024-02-27"
        with self.assertRaisesRegex(ValueError, "Inverted"):
            verify_release(self.repack(bundle))
        current["eventDate"] = "2024-02-28"
        bundle["projects"][1]["identity"]["record"] = project["identity"]["record"]
        with self.assertRaisesRegex(ValueError, "Duplicate official project identity"):
            verify_release(self.repack(bundle))

    def test_approved_project_requires_a_current_claim_and_readings_require_claim_ids(self):
        bundle = release_area()
        project = bundle["projects"][0]
        project["timeline"][1]["role"] = "history"
        with self.assertRaisesRegex(ValueError, "requires a current claim"):
            verify_release(self.repack(bundle))
        project["timeline"][1]["role"] = "current"
        project["lead"]["claimIds"] = []
        with self.assertRaisesRegex(ValueError, "public report list"):
            verify_release(self.repack(bundle))

    def test_invalid_references_sample_sizes_and_unapproved_states_are_rejected(self):
        for update in ("missing-source", "missing-table", "duplicate-claim", "wrong-period", "unsafe-count", "private-state"):
            with self.subTest(update=update), self.assertRaises(ValueError):
                bundle = release_area()
                project = bundle["projects"][0]
                if update == "missing-source":
                    project["timeline"][0]["evidence"] = ["missing"]
                elif update == "missing-table":
                    project["lead"]["tableIds"] = ["missing"]
                elif update == "duplicate-claim":
                    project["timeline"][1]["id"] = "history"
                elif update == "wrong-period":
                    project["comparisons"][0]["periods"][-1] = "2025"
                elif update == "unsafe-count":
                    project["comparisons"][0]["series"][0]["counts"][-1] = 2**53
                else:
                    project["state"] = "review_only"
                verify_release(self.repack(bundle))

    def test_duplicate_json_fields_are_rejected_even_with_matching_hashes(self):
        bundle = release_area()
        raw = json.dumps(bundle).encode().replace(b'"visibility": "approved"', b'"visibility": "private_review", "visibility": "approved"', 1)
        with self.assertRaisesRegex(ValueError, "Duplicate field"):
            verify_release(self.repack(bundle, raw=raw))

    def test_withdrawal_of_the_last_report_can_leave_an_empty_inventory(self):
        manifest = {**PUBLIC, "dataset": DATASET, "sha256": {}}
        manifest.update(version=digest(manifest), areas={})
        (self.root / "current.json").write_bytes(json_bytes(manifest))
        verify_release(self.root)

    def test_release_size_limit_uses_utf8_bytes_and_applies_to_manifest_and_area(self):
        bundle = release_area()
        source = bundle["projects"][0]["sources"]["official"]
        padding, remainder = divmod(MAX_PUBLIC_FILE_BYTES - len(json_bytes(bundle)), len("架".encode()))
        source["locator"] += "架" * padding + "x" * remainder
        folder = self.root / "staged"
        stage_release({CODE: bundle}, folder)
        self.assertEqual((folder / "areas" / f"{CODE}.json").stat().st_size, MAX_PUBLIC_FILE_BYTES)
        manifest = folder / "current.json"
        raw = manifest.read_bytes()
        manifest.write_bytes(raw.ljust(MAX_PUBLIC_FILE_BYTES, b" "))
        verify_release(folder)
        with manifest.open("ab") as file:
            file.write(b" ")
        with self.assertRaisesRegex(ValueError, "exceeds 512 KiB"):
            verify_release(folder)

        source["locator"] += "x"
        too_large = self.root / "too-large"
        with self.assertRaisesRegex(ValueError, "exceeds 512 KiB"):
            stage_release({CODE: bundle}, too_large)
        self.assertFalse(too_large.exists())

    def test_passes_only_utf8_json_and_positive_statistical_years(self):
        bundle = release_area()
        with self.assertRaises(UnicodeDecodeError):
            verify_release(self.repack(bundle, raw=json.dumps(bundle, ensure_ascii=False).encode("utf-16")))
        table = bundle["projects"][0]["comparisons"][0]
        table.update(periodKind="fiscal_year", periods=["0000", "2022"])
        with self.assertRaisesRegex(ValueError, "positive year"):
            verify_release(self.repack(bundle))

    def test_citations_use_https_hosts_the_worker_can_parse(self):
        for url in ("https://example.org/日本語#page=4", "https://xn--wgv71a.example/", "https://127.0.0.1:8080/path",
                    "https://[2001:db8::1]/path"):
            with self.subTest(url=url):
                bundle = release_area()
                bundle["projects"][0]["sources"]["official"]["url"] = url
                bundle["projects"][0]["comparisons"][0]["sources"] = [url]
                verify_release(self.repack(bundle))
        for url in ("https://%.example.test/document", "https://example.123/", "https://999.0.0.1/",
                    "https://example.org:65536/", "https://[fe80::1%25eth0]/", "https://[::1]extra/",
                    "https://xn--invalid-.example/", "https://user@example.org/", "https://example.org/白\u00a0空",
                    "https://example.org/白\ufeff空"):
            for citation in ("claim", "table"):
                with self.subTest(url=url, citation=citation), self.assertRaises(ValueError):
                    bundle = release_area()
                    project = bundle["projects"][0]
                    if citation == "claim":
                        project["sources"]["official"]["url"] = url
                    else:
                        project["comparisons"][0]["sources"] = [url]
                    verify_release(self.repack(bundle))


if __name__ == "__main__":
    unittest.main()
