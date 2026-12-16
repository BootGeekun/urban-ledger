"""Exercise the project admission policy against temporary Git histories."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

from collect_project_history import SOURCES as HISTORY_SOURCES
from project_history_index import index_path, rebuild
from project_update_policy import PROGRESS, PUBLISHED, RETAIL, check_project


DISCOVERY = "nagoya-eia"
BASELINE = "2026-12-12T00:00:00Z"
FIRST = "2026-12-13T00:00:00Z"
SECOND = "2026-12-14T00:00:00Z"
FIRST_PDF = "https://www.city.nagoya.jp/documents/1/first.pdf"
SECOND_PDF = "https://www.city.nagoya.jp/documents/1/second.pdf"
NOTICE = {
    "filedOn": "2026-10-16", "municipality": "寝屋川市", "storeName": "試験店舗",
    "prefecturalOpinion": "審査中", "summaryUrl": "https://www.pref.osaka.lg.jp/documents/1/old.pdf",
}


class ProjectUpdatePolicyTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(directory)
        self.git("init", "-qb", "main")
        self.git("config", "user.name", "Policy Test")
        self.git("config", "user.email", "policy@example.org")
        self.write(DISCOVERY, BASELINE, {
            "source": DISCOVERY, "publisher": "名古屋市", "project": "環境アセスメント実施事業一覧",
            "areaCodes": ["23100"], "url": "https://www.city.nagoya.jp/kankyo/",
            "schemaVersion": 1, "baselineObservedAt": BASELINE, "originals": [],
            "projects": [{"id": "one", "title": "Official project", "listed": True, "firstObservedAt": BASELINE,
                          "documents": [{"url": FIRST_PDF}, {"url": SECOND_PDF}]}],
            "pdfFingerprints": {FIRST_PDF: {"sha256": "1" * 64, "bytes": 100}},
        })
        legacy = {"sourceUpdatedOn": None, "pageSha256": "0" * 64}
        self.write(PROGRESS, BASELINE, {
            **legacy, "source": PROGRESS, **HISTORY_SOURCES[PROGRESS],
            "facts": {"listedReports": [{
                "asOfMonth": "2026-04", "url": "https://www.tokyometro-newline.jp/yurakucho/pdf/progress/2026/04.pdf",
            }]},
        })
        self.write(RETAIL, BASELINE, {
            **legacy, "source": RETAIL, **HISTORY_SOURCES[RETAIL],
            "facts": {"fiscalYear": 2026, "notices": [NOTICE]},
        })
        self.base = self.commit()

    def git(self, *args):
        return subprocess.check_output(["git", *args], text=True).strip()

    def commit(self, *, refresh=True):
        if refresh:
            for directory in Path(PUBLISHED).iterdir():
                if any(directory.glob("*.json")):
                    path = Path(index_path(directory.name))
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(rebuild(Path.cwd(), directory.name))
        self.git("add", "-A")
        self.git("commit", "-qm", "Record project data")
        return self.git("rev-parse", "HEAD")

    def read(self, source=DISCOVERY):
        return json.loads(max(Path(PUBLISHED, source).glob("*.json")).read_bytes())

    def write(self, source, stamp, data):
        path = Path(PUBLISHED, source, stamp.replace(":", "-") + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({**data, "observedAt": stamp}), encoding="utf-8")
        return path

    def evidence(self):
        change = self.read()
        change["pdfFingerprints"][SECOND_PDF] = {"sha256": "2" * 64, "bytes": 101}
        return change

    def test_new_official_fingerprint_and_validator_refresh_are_routine(self):
        change = self.evidence()
        change["pdfFingerprints"][FIRST_PDF]["etag"] = '"revalidated"'
        self.write(DISCOVERY, FIRST, change)
        head = self.commit()
        self.git("checkout", "-q", "--detach", self.base)
        Path("unrelated").write_text("new accepted file")
        check_project(DISCOVERY, self.commit(), head)

    def test_validator_only_and_unlinked_fingerprints_need_review(self):
        for reason, change in (
            ("only refresh HTTP validators", {FIRST_PDF: {"sha256": "1" * 64, "bytes": 100, "etag": '"new"'}}),
            ("Prior project evidence was removed", {SECOND_PDF: {"sha256": "2" * 64, "bytes": 101}}),
            ("not linked from the official listing", {FIRST_PDF: {"sha256": "1" * 64, "bytes": 100},
             "https://example.org/document.pdf": {"sha256": "2" * 64, "bytes": 101}}),
            ("Invalid project PDF fingerprint", {FIRST_PDF: {"sha256": "1" * 64, "bytes": 100},
             SECOND_PDF: {"sha256": "2" * 64, "bytes": 101, "etag": "invalid"}}),
        ):
            with self.subTest(reason=reason):
                self.git("reset", "--hard", self.base)
                self.write(DISCOVERY, FIRST, {**self.read(), "pdfFingerprints": change})
                with self.assertRaisesRegex(ValueError, reason):
                    check_project(DISCOVERY, self.base, self.commit())

    def test_review_checks_every_snapshot_including_a_transient_fact_change(self):
        original = self.read()
        change = self.evidence()
        change["projects"][0]["listed"] = False
        self.write(DISCOVERY, FIRST, change)
        self.write(DISCOVERY, SECOND, original)
        with self.assertRaisesRegex(ValueError, "Project facts or archive changed"):
            check_project(DISCOVERY, self.base, self.commit())

    def test_existing_evidence_and_history_are_immutable(self):
        change = self.evidence()
        change["pdfFingerprints"][FIRST_PDF]["sha256"] = "3" * 64
        path = self.write(DISCOVERY, FIRST, change)
        with self.assertRaisesRegex(ValueError, "Existing project PDF content changed"):
            check_project(DISCOVERY, self.base, self.commit())
        path.unlink()
        max(Path(PUBLISHED, DISCOVERY).glob("*.json")).unlink()
        with self.assertRaisesRegex(ValueError, "outside append-only observations"):
            check_project(DISCOVERY, self.base, self.commit())

    def test_missing_forged_or_unrelated_index_needs_review(self):
        self.write(DISCOVERY, FIRST, self.evidence())
        for label, change in [
            ("unchanged", lambda: None),
            ("forged", lambda: Path(index_path(DISCOVERY)).write_text("{}")),
            ("deleted", lambda: Path(index_path(DISCOVERY)).unlink()),
            ("unrelated", lambda: Path(index_path(RETAIL)).write_text("{}")),
        ]:
            with self.subTest(label=label):
                change()
                with self.assertRaisesRegex(ValueError, "outside append-only observations"):
                    check_project(DISCOVERY, self.base, self.commit(refresh=False))
                self.git("checkout", "-q", "--detach", self.base)
                self.write(DISCOVERY, FIRST, self.evidence())

    def test_candidate_cannot_insert_before_newer_accepted_observation(self):
        self.write(DISCOVERY, FIRST, self.evidence())
        head = self.commit()
        self.git("checkout", "-q", "--detach", self.base)
        self.write(DISCOVERY, SECOND, self.evidence())
        with self.assertRaisesRegex(ValueError, "not newer than accepted history"):
            check_project(DISCOVERY, self.commit(), head)

    def test_append_only_format_and_id_checks_use_constant_reasons(self):
        change = self.evidence()
        change["schemaVersion"] = 2
        path = self.write(DISCOVERY, FIRST, change)
        with self.assertRaisesRegex(ValueError, "Project schema changed"):
            check_project(DISCOVERY, self.base, self.commit())
        path.write_bytes(path.read_bytes().replace(b'"listed": true', b'"listed": false, "listed": true'))
        with self.assertRaisesRegex(ValueError, "^Malformed project observation$"):
            check_project(DISCOVERY, self.base, self.commit())

    def test_later_progress_report_and_single_new_retail_notice_are_routine(self):
        progress = self.read(PROGRESS)
        progress["facts"]["listedReports"].append({
            "asOfMonth": "2026-11", "url": "https://www.tokyometro-newline.jp/yurakucho/pdf/progress/2026/11.pdf",
        })
        progress["pageSha256"] = "a" * 64
        self.write(PROGRESS, FIRST, progress)
        check_project(PROGRESS, self.base, self.commit())
        self.git("reset", "--hard", self.base)

        retail = self.read(RETAIL)
        retail["facts"]["notices"].append({
            "filedOn": "2026-12-12", "municipality": "吹田市", "storeName": "新店",
            "prefecturalOpinion": "審査中", "summaryUrl": "https://www.pref.osaka.lg.jp/documents/1/notice.pdf",
        })
        retail["pageSha256"] = "a" * 64
        self.write(RETAIL, FIRST, retail)
        check_project(RETAIL, self.base, self.commit())

    def test_amended_progress_report_and_backfilled_retail_notice_need_review(self):
        progress = self.read(PROGRESS)
        progress["pageSha256"] = "a" * 64
        progress["facts"]["listedReports"][0]["url"] += ".old"
        self.write(PROGRESS, FIRST, progress)
        with self.assertRaisesRegex(ValueError, "beyond a single append"):
            check_project(PROGRESS, self.base, self.commit())
        self.git("reset", "--hard", self.base)

        retail = self.read(RETAIL)
        retail["pageSha256"] = "a" * 64
        retail["facts"]["notices"].append({
            **retail["facts"]["notices"][-1], "filedOn": "2026-04-01",
            "summaryUrl": "https://www.pref.osaka.lg.jp/documents/1/notice.pdf",
        })
        self.write(RETAIL, FIRST, retail)
        with self.assertRaisesRegex(ValueError, "Unexpected new retail notice"):
            check_project(RETAIL, self.base, self.commit())
