from copy import deepcopy
from hashlib import sha256
import io
import json
import unittest
from unittest.mock import patch

import test_project_analysis as fixture
from insights.project_analysis import compose, prepare, save_edition
from insights.project_followup import compare, inspect_current, load_previous, main
from insights.projects import instant


PID = "fiction"
OTHER = "other"
NOW = fixture.NOW
AFTER = instant("2026-12-18T18:00:00+09:00")


class FollowupTests(unittest.TestCase):
    def setUp(self):
        self.tables = [fixture.table()]
        fixture.CompilationTests.setUp(self)
        self.story["decisions"]["buy"] = {
            **self.story["decisions"]["buy"], "claimIds": ["until"], "tableIds": ["test"],
        }
        self.stories = {PID: self.story}
        self.review = compose(self.facts, self.stories)
        _, self.trace = self.prepare_with_trace()

    def prepare(self, **options):
        return self.prepare_with_trace(**options)[0]

    def prepare_with_trace(self, *, as_of=NOW, cases=None, selection=None):
        with patch("insights.project_analysis.ProjectLedger", fixture.Ledger), patch(
            "insights.project_analysis.selected_tables", return_value=(deepcopy(self.tables), [])
        ):
            return prepare(
                {"schemaVersion": 1, "projects": [self.case] if cases is None else cases},
                {PID: self.profile} if selection is None else selection, self.root, self.root, as_of,
            )

    def current(self, *, as_of=AFTER, cases=None, selection=None):
        facts, trace = self.prepare_with_trace(as_of=as_of, cases=cases, selection=selection)
        return {item["id"]: (item, trace[item["id"]]) for item in facts["projects"]}

    def rows(self, current, as_of=AFTER):
        return compare(self.review, self.trace, current, as_of)["projects"]

    def inspect(self, cases=None, selection=None):
        with patch("insights.project_analysis.ProjectLedger", fixture.Ledger), patch(
            "insights.project_analysis.selected_tables", return_value=(deepcopy(self.tables), [])
        ):
            return inspect_current(
                {"schemaVersion": 1, "projects": [self.case] if cases is None else cases},
                {PID: self.profile} if selection is None else selection, self.root, self.root, AFTER,
            )

    def second_case(self):
        observation = json.loads(self.file.read_bytes())
        observation["projects"].append({**observation["projects"][0], "id": OTHER, "title": "架空の別事業"})
        self.file.write_text(json.dumps(observation), encoding="utf-8")
        self.source["sha256"] = sha256(self.file.read_bytes()).hexdigest()
        index = self.root / "data/published/project-history-index" / fixture.KEY / "current.json"
        body = json.loads(index.read_bytes())
        body["observations"][0]["sha256"] = self.source["sha256"]
        index.write_text(json.dumps(body), encoding="utf-8")
        other = deepcopy(self.case)
        other["id"], other["title"] = OTHER, "架空の別事業"
        other["evidence"]["notice"]["record"]["value"] = OTHER
        profile = deepcopy(self.profile)
        profile["identity"].update({"record": OTHER, "name": other["title"]})
        return [self.case, other], {PID: self.profile, OTHER: profile}

    def linked_edition(self):
        cases, selection = self.second_case()
        facts, self.trace = self.prepare_with_trace(cases=cases, selection=selection)
        first, second = facts["projects"]
        self.review = compose(facts, {
            PID: {**self.story, "basis": first["basis"], "related": [{
                "id": OTHER, "basis": second["basis"], "here": "past", "there": "until", "note": "関連。",
            }]},
            OTHER: {**self.story, "basis": second["basis"]},
        })
        return cases, selection

    def test_later_check_and_unused_statistics_trace_are_unchanged(self):
        current = self.current()
        current[PID][1]["statistics"]["housing-starts"] = {"manifest": "9" * 64}
        row = self.rows(current)[PID]
        self.assertEqual(row["status"], "unchanged")
        self.assertEqual(row["readings"], [])

    def test_changed_claim_reaches_only_its_reading_and_history(self):
        self.case["claims"][1]["text"] = "意見受付を終了しました。"
        row = self.rows(self.current())[PID]
        self.assertEqual(row["status"], "review")
        self.assertEqual(row["claims"], ["until"])
        self.assertEqual(row["readings"], ["buy"])
        self.assertTrue(row["changes"])

    def test_changed_table_reaches_only_the_reading_that_cites_it(self):
        self.tables[0]["series"][0]["values"][1] += 1
        row = self.rows(self.current())[PID]
        self.assertEqual(row["status"], "review")
        self.assertEqual(row["tables"], ["test"])
        self.assertEqual(row["readings"], ["buy"])
        self.assertEqual(row["changes"], [])

    def test_new_pinned_bytes_reach_claims_even_when_the_public_source_is_unchanged(self):
        self.second_case()
        current = self.current()
        self.assertEqual(current[PID][0]["sources"], self.review["projects"][0]["sources"])
        row = self.rows(current)[PID]
        self.assertEqual(row["status"], "review")
        self.assertEqual(set(row["claims"]), {"past", "until"})
        self.assertEqual(set(row["readings"]), {"lead", *fixture.ALL})

    def test_claim_deadline_at_the_exact_instant(self):
        deadline = instant(fixture.DEADLINE)
        row = self.rows(self.current(as_of=deadline), deadline)[PID]
        self.assertEqual(row["status"], "review")
        self.assertEqual(row["expired"], ["until"])
        self.assertEqual(row["readings"], ["buy"])
        self.assertFalse(row["reviewDue"])

    def test_editorial_deadline_reaches_every_reading(self):
        deadline = instant(self.story["reviewBy"])
        row = self.rows(self.current(as_of=deadline), deadline)[PID]
        self.assertEqual(row["status"], "review")
        self.assertTrue(row["reviewDue"])
        self.assertEqual(set(row["readings"]), {"lead", *fixture.ALL})

    def test_projects_enter_and_leave_the_edition(self):
        cases, selection = self.second_case()
        rows = self.rows(self.current(cases=cases[1:], selection={OTHER: selection[OTHER]}))
        self.assertEqual(rows[PID]["status"], "absent")
        self.assertEqual(rows[OTHER]["status"], "new")

    def test_related_project_with_unrelated_change_only_requires_rebinding(self):
        cases, selection = self.linked_edition()
        cases[1]["claims"][0]["text"] = "この事業について別の案が出ました。"
        row = self.rows(self.current(cases=cases, selection=selection))[PID]
        self.assertEqual(row["rebind"], [OTHER])
        self.assertEqual(row["related"], [])
        self.assertEqual(row["readings"], [])

    def test_missing_related_project_marks_the_link(self):
        self.linked_edition()
        rows = self.rows(self.current())
        self.assertEqual(rows[OTHER]["status"], "absent")
        self.assertEqual(rows[PID]["status"], "review")
        self.assertEqual(rows[PID]["related"], [OTHER])
        self.assertEqual(rows[PID]["readings"], [])

    def test_unverified_related_project_marks_the_link(self):
        cases, selection = self.linked_edition()
        current = self.current(cases=cases, selection=selection)
        current[OTHER] = {"unreadable": [], "unverified": ["notice"]}
        rows = self.rows(current)
        self.assertEqual(rows[OTHER]["status"], "unverified")
        self.assertEqual(rows[PID]["status"], "review")
        self.assertEqual(rows[PID]["related"], [OTHER])

    def test_current_inspection_distinguishes_unreadable_and_unverified_sources(self):
        self.assertEqual(self.inspect(), self.current())
        self.file.write_text("{}", encoding="utf-8")
        self.assertEqual(self.inspect()[PID], {"unreadable": [], "unverified": ["notice"]})
        self.file.unlink()
        self.assertEqual(self.inspect()[PID], {"unreadable": ["notice"], "unverified": []})

    def test_current_inspection_rejects_duplicate_slugs_and_official_identities(self):
        with self.assertRaises(ValueError):
            self.inspect(cases=[self.case, self.case])
        with self.assertRaises(ValueError):
            self.inspect(selection={})
        with self.assertRaises(ValueError):
            self.inspect(cases=[self.case, {**self.case, "id": OTHER}],
                         selection={PID: self.profile, OTHER: self.profile})

    def test_previous_edition_signatures_bind_review_to_edition(self):
        edition = self.root / "edition"
        with patch("builtins.print"):
            save_edition(edition, self.facts, self.trace, self.stories)
        self.assertEqual(load_previous(edition), (self.review, self.trace))
        path = edition / "review.json"
        review = json.loads(path.read_bytes())
        review["projects"][0]["lead"]["reading"] = "編集済みです。"
        path.write_text(json.dumps(review), encoding="utf-8")
        with self.assertRaises(ValueError):
            load_previous(edition)

    def test_expiry_reaches_readers_of_a_table_based_on_the_claim(self):
        old = self.review["projects"][0]
        old["comparisons"][0]["claimId"] = "until"
        old["decisions"]["buy"]["claimIds"] = ["past"]
        current = self.current()
        current[PID][0]["comparisons"][0]["claimId"] = "until"
        row = self.rows(current, instant(fixture.DEADLINE))[PID]
        self.assertEqual(row["readings"], ["buy"])
        self.assertTrue(row["changes"])

    def test_expiry_reaches_just_the_other_end_of_a_link(self):
        cases, selection = self.linked_edition()
        deadline = instant(fixture.DEADLINE)
        # Move only the remote endpoint over its deadline.
        self.review["projects"][0]["timeline"][1].pop("expiresAt")
        cases[0]["claims"][1].pop("expiresAt")
        rows = self.rows(self.current(cases=cases, selection=selection, as_of=deadline), deadline)
        self.assertEqual(rows[PID]["related"], [OTHER])
        self.assertEqual(rows[OTHER]["expired"], ["until"])

    def test_check_does_not_hide_good_results_after_a_missing_document(self):
        cases, selection = self.linked_edition()
        cases[0]["evidence"]["extra"] = dict(self.source, kind="primary", path="not-here.txt")
        results = self.inspect(cases, selection)
        rows = self.rows(results)
        self.assertEqual(rows[PID]["status"], "unverified")
        self.assertEqual(rows[PID]["unreadable"], ["extra"])
        self.assertEqual(rows[OTHER]["status"], "unchanged")
        self.assertNotIn("not-here", json.dumps(rows))

    def test_check_time_cannot_predate_the_edition(self):
        with self.assertRaises(ValueError):
            self.rows(self.current(), instant("2026-12-18T06:59:59+09:00"))

    def test_private_cli_keeps_diagnostic_on_failure_and_refuses_reuse(self):
        folder = self.root / "work"
        edition = folder / "edition"
        with patch("builtins.print"):
            save_edition(edition, self.facts, self.trace, self.stories)
        cases, selection, out = (folder / name for name in ("cases.json", "selection.json", "check.json"))
        cases.write_text(json.dumps({"schemaVersion": 1, "projects": [self.case]}))
        selection.write_text(json.dumps({PID: self.profile}))
        self.file.unlink()
        # The review folder must be outside the ledger, even for a failed check.
        data = self.root / "data"
        ledger = self.root / "ledger"
        ledger.mkdir()
        data.rename(ledger / "data")
        argv = ["project_followup", "--edition", str(edition), "--input", str(cases), "--selection", str(selection),
                "--ledger", str(ledger), "--primary-root", str(folder), "--out", str(out)]
        with patch("sys.argv", argv), patch("insights.project_followup.datetime") as clock, patch(
            "insights.project_analysis.ProjectLedger", fixture.Ledger
        ), patch("sys.stderr", io.StringIO()), patch("builtins.print"):
            clock.now.return_value = AFTER
            with self.assertRaises(SystemExit) as failed:
                main()
            self.assertEqual(failed.exception.code, 1)
            diagnostic = out.read_bytes()
            self.assertEqual(json.loads(diagnostic)["counts"], {"unverified": 1})
            self.assertEqual(out.stat().st_mode & 0o077, 0)
            self.assertNotIn(str(self.root).encode(), diagnostic)
            with self.assertRaises(SystemExit) as refused:
                main()
            self.assertEqual(refused.exception.code, 2)
            self.assertEqual(out.read_bytes(), diagnostic)

    def test_bad_official_identity_does_not_prevent_the_next_inspection(self):
        cases, selection = self.linked_edition()
        for invalid in ({}, None, {"identity": None}, {"identity": {"record": "fiction"}},
                        {"identity": {"collector": fixture.KEY}},
                        {"identity": {"collector": [], "record": "fiction"}},
                        {"identity": {"collector": fixture.KEY, "record": {}}}):
            with self.subTest(selection=invalid):
                rows = self.rows(self.inspect(cases, {**selection, PID: invalid}))
                self.assertEqual(rows[PID]["status"], "unverified")
                self.assertEqual(rows[OTHER]["status"], "unchanged")
