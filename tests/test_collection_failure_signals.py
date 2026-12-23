from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collection_failure_signals as signals


def step(name, conclusion="success", **details):
    return {"name": name, "conclusion": conclusion, **details}


def job(name, conclusion="success", steps=(), job_id=101):
    return {"id": job_id, "name": name, "conclusion": conclusion, "steps": list(steps)}


class JobSignalsTest(unittest.TestCase):
    def test_failed_proposal_lookup_and_successful_source_fetch_are_independent(self):
        result = job("check (nta-road-maps) / check", "failure",
                     [step(signals.COMPARE), step("Check for an existing source update PR", "failure")])
        self.assertEqual(signals.successful_steps(signals.REGULAR, result),
                         {("nta-road-maps", "check", "compare-source")})
        self.assertEqual(signals.failed_jobs(signals.REGULAR, [result], "failure"),
                         [signals.FailedJob(101, "nta-road-maps", "check", "check-proposal", "failure")])

    def test_table_archive_and_official_read_failures_have_distinct_steps(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/update-source.yml").read_text()
        self.assertIn("- name: Record verified table access\n        if: steps.tables.outputs.reread == 'true'", workflow)
        for stage, name, label in (
            ("check", "Identify the shared archive for this source", "identify-archive"),
            ("prepare", "Restore statistical tables for this collection", "restore-table-inputs"),
            ("review", "Check table files against the official source plan before authorizing uploads", "verify-tables"),
        ):
            with self.subTest(stage=stage):
                self.assertIn(f"- name: {name}\n", workflow)
                result = job(f"check (resident-registry) / {stage}", "failure", [step(name, "failure")])
                failed, = signals.failed_jobs(signals.REGULAR, [result], "failure")
                self.assertEqual(failed, signals.FailedJob(101, "resident-registry", stage, label, "failure"))
                self.assertEqual(failed.step in signals.FETCH_STEPS, stage == "review")

    def test_review_needs_a_confirmed_table_download_even_when_the_plan_passed(self):
        name = "check / review"
        checked = step("Check table files against the official source plan before authorizing uploads")
        confirm = [step(signals.CONFIRM), checked, step(signals.VERIFIED_ACCESS)]
        expected = ("census-small-areas", "review", "verify-tables")
        for outcome in ("skipped", "cancelled", "failure", "success"):
            with self.subTest(outcome=outcome):
                steps = [*confirm, step("Record verified table access", outcome), step(signals.REVIEW, "failure")]
                result = job(name, "failure", steps)
                self.assertEqual(expected in signals.successful_steps(signals.CENSUS, result), outcome == "success")
        for access in ("skipped", "success"):
            result = job(name, steps=[checked, step(signals.REVIEW), step(signals.VERIFIED_ACCESS, access)])
            self.assertNotIn(expected, signals.successful_steps(signals.CENSUS, result))

    def test_fetch_can_recover_even_if_later_patch_lookup_fails(self):
        name = "check (nta-road-maps) / check"
        later = step("Locate a previously verified patch", "failure")
        result = job(name, "failure", [step(signals.COMPARE), later])
        self.assertEqual(signals.successful_steps(signals.REGULAR, result),
                         {("nta-road-maps", "check", "compare-source")})
        for conclusion in ("failure", "skipped", "cancelled"):
            result = job(name, "failure", [step(signals.COMPARE, conclusion), later])
            self.assertEqual(signals.successful_steps(signals.REGULAR, result), set())

    def test_scheduler_failures_are_distinct_from_source_failures(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows" / signals.REGULAR).read_text()
        for stage, steps in signals.SCHEDULER_STEPS.items():
            for name, label in steps.items():
                self.assertIn(f"- name: {name}\n", workflow.split(f"\n  {stage}:\n")[1].split("\n\n", 1)[0])
                failure = job(stage, "failure", [step(name, "failure")])
                self.assertEqual(signals.failed_jobs(signals.REGULAR, [failure], "failure"),
                                 [signals.FailedJob(101, "collection-scheduler", stage, label, "failure")])
                self.assertEqual(signals.succeeded_attempts(signals.REGULAR, [job(stage, steps=[step(name)])]),
                                 {("collection-scheduler", stage)})

    def test_regular_and_manual_retail_share_source_and_stage(self):
        steps = [step(signals.COMPARE, "failure")]
        regular = signals.failed_jobs(".github/workflows/check-data-updates.yml", [
            job("check (retail-rent) / check", "failure", steps),
        ], "failure")
        manual = signals.failed_jobs(signals.RETAIL, [job("update / check", "failure", steps)], "failure")
        self.assertEqual(regular, manual)
        self.assertEqual(regular, [signals.FailedJob(101, "retail-rent", "check", "compare-source", "failure")])

    def test_scheduled_and_manual_development_share_sources(self):
        collector = "collect (tokyo-yurakucho-progress)"
        steps = [step(signals.OBSERVER)]
        for workflow, name in (
            (signals.REGULAR, f"development-projects / {collector}"),
            (signals.DISCOVERY, collector), (signals.HISTORY, f"collect / {collector}"),
        ):
            with self.subTest(workflow=workflow):
                self.assertEqual(signals.succeeded_attempts(workflow, [job(name, steps=steps)]),
                                 {("tokyo-yurakucho-progress", "collect")})

        older_history = job(collector, steps=[step(signals.HISTORY_OBSERVER)])
        self.assertEqual(signals.succeeded_attempts(signals.HISTORY, [older_history]),
                         {("tokyo-yurakucho-progress", "collect")})

    def test_project_publication_failure_is_independent_of_collection(self):
        for workflow, prefix in ((signals.REGULAR, "development-projects / "),
                                 (signals.HISTORY, "collect / "), (signals.DISCOVERY, "")):
            name = prefix + "collect (tokyo-yurakucho-progress) / "
            publication = job(name + "publish", "failure", [step(signals.PUBLISH_PROJECT, "failure")])
            jobs = [job(name + "collect", steps=[step(signals.OBSERVER)]), publication]
            self.assertEqual(signals.failed_jobs(workflow, jobs, "failure"), [
                signals.FailedJob(101, "tokyo-yurakucho-progress", "publish", "submit-review", "failure")])
            self.assertEqual(signals.succeeded_attempts(workflow, jobs), {("tokyo-yurakucho-progress", "collect")})

    def test_census_prepare_and_review_are_independent_attempts(self):
        jobs = [job("check / compare", steps=[step(signals.COMPARE)]),
                job("check / prepare", steps=[step(signals.PREPARE)]),
                job("check / review", steps=[step(signals.REVIEW)])]
        self.assertEqual(signals.succeeded_attempts(signals.CENSUS, jobs),
                         {("census-small-areas", "prepare"), ("census-small-areas", "review")})

    def test_successful_planner_or_interval_skip_does_not_count_as_collection(self):
        jobs = [job("development-projects / plan", steps=[step(signals.PLANNER)]),
                job("development-projects / collect (aichi-eia)", steps=[step(signals.OBSERVER, "skipped")]),
                job("check (retail-rent) / check", steps=[step(signals.COMPARE, "skipped")]),
                job("check (resident-ages) / check", "failure", [step(signals.COMPARE)])]
        self.assertEqual(signals.succeeded_attempts(signals.REGULAR, jobs), {("development-projects", "plan")})

    def test_expired_sale_workflow_does_not_prove_recovery(self):
        for stage, name in (("check", signals.COMPARE), ("prepare", "Prepare the source update"),
                            ("review", signals.CONFIRM), ("review", signals.REVIEW)):
            label = f"check (osaka-sale-offers) / {stage}"
            attempted = step(name)
            with self.subTest(stage=stage, step=name):
                expired = job(label, steps=[attempted, step(signals.VERIFIED_ACCESS, "skipped")])
                self.assertEqual(signals.successful_steps(signals.REGULAR, expired), set())
                fetched = job(label, steps=[attempted, step(signals.VERIFIED_ACCESS)])
                expected = {("osaka-sale-offers", stage)}
                self.assertEqual(signals.succeeded_attempts(signals.REGULAR, [fetched]), expected)
                self.assertEqual(signals.succeeded_attempts(signals.REGULAR, [job(label, steps=[attempted])]),
                                 expected)

    def test_ignores_cancelled_matrix_siblings_and_reports_timed_out_job(self):
        jobs = [job("check (resident-ages) / check", "cancelled"),
                job("check (retail-rent) / review", "skipped"),
                job("check (housing-starts) / check", "timed_out", [
                    step(signals.COMPARE, "cancelled", started_at="2026-12-11T02:00:00Z"),
                ], job_id=102)]
        self.assertEqual(signals.failed_jobs(signals.REGULAR, jobs, "failure"), [
            signals.FailedJob(102, "housing-starts", "check", "compare-source", "timed_out",
                              "2026-12-11T02:00:00Z"),
        ])
        self.assertEqual(signals.failed_jobs(signals.REGULAR, jobs[:2], "cancelled"), [])

    def test_offline_retail_failure_is_not_a_collection_incident(self):
        self.assertEqual(signals.failed_jobs(signals.RETAIL, [job("verify", "failure")], "failure"), [])

    def test_run_failure_without_job_gets_a_workflow_identity(self):
        self.assertEqual(signals.failed_jobs(signals.HISTORY, [], "startup_failure"), [
            signals.FailedJob(None, "development-projects", "workflow", "job", "startup_failure"),
        ])
        self.assertEqual(signals.failed_jobs(signals.HISTORY, [], "cancelled"), [])
        self.assertEqual(signals.failed_jobs("verify-public-data.yml", [], "failure"), [])

    def test_unknown_metadata_is_replaced_by_workflow_and_step_labels(self):
        failures = signals.failed_jobs(signals.REGULAR, [
            job("check (secret-value) / check", "failure", [step("arbitrary log text", "failure")]),
        ], "failure")
        self.assertEqual(failures, [signals.FailedJob(101, "public-data-sources", "workflow", "job", "failure")])


class FailureCauseTest(unittest.TestCase):
    def setUp(self):
        self.failed = signals.FailedJob(101, "retail-rent", "check", "compare-source", "failure")

    def classify(self, text, status=1):
        return signals.classify_failure(self.failed, f"{text}\n##[error]Process completed with exit code {status}.\n")

    def test_terminal_http_error_from_collector_drops_suffix(self):
        for code, transient in [(403, True), (404, False), (408, True), (425, True), (429, True), (503, True)]:
            with self.subTest(code=code):
                self.assertEqual(self.classify(f"check_retail_rent_update.py: HTTP Error {code}: https://secret", 75),
                                 signals.Cause(f"http-{code}", transient))

    def test_table_verification_uses_source_retry_rules_only_for_official_reads(self):
        self.failed = signals.FailedJob(101, "resident-registry", "review", "verify-tables", "failure")
        for status, message, expected in (
            (1, "HTTP Error 403: source request failed", signals.Cause("http-403", True)),
            (75, "HTTP Error 503: source request failed", signals.Cause("http-503", True)),
            (75, "official table changed after preparation", signals.Cause("retry-source", True)),
            (124, "", signals.Cause("transport-timeout", True)),
            (65, "wrong edition", signals.Cause("validation-failed")),
        ):
            with self.subTest(status=status, message=message):
                self.assertEqual(self.classify("table_updates.py: " + message, status), expected)
        self.failed = signals.FailedJob(101, "resident-registry", "prepare", "restore-table-inputs", "failure")
        self.assertFalse(self.classify("table_restore.py: GitHub HTTP 403").transient)

    def test_public_refusal_is_retryable_only_during_source_requests(self):
        self.failed = signals.FailedJob(101, "nta-road-maps", "check", "compare-source", "failure")
        refusal = "update_annual_property.py: HTTP Error 403: NTA refused access"
        self.assertEqual(self.classify(refusal, 77), self.classify(refusal, 65))
        self.assertTrue(self.classify(refusal, 77).transient)
        original = "update_annual_property.py: Unexpected NTA transport response: index.htm: HTTP Error 403: Forbidden"
        self.assertEqual(self.classify(original, 65), signals.Cause("http-403", True))
        self.failed = signals.FailedJob(101, "nta-road-maps", "prepare", "prepare-update", "failure")
        self.assertEqual(self.classify(refusal, 77), signals.Cause("http-403", True))
        for source, stage, step in [("appraisal-roads", "prepare", "prepare-update"),
                                    ("nta-road-maps", "review", "publisher-token"),
                                    ("tokyo-eia", "publish", "submit-review")]:
            self.failed = signals.FailedJob(101, source, stage, step, "failure")
            self.assertFalse(self.classify(refusal).transient)

    def test_transport_failure_requires_a_fatal_line(self):
        self.assertEqual(self.classify("Project history review failed: <urlopen error [Errno -3] Temporary failure in name resolution>"),
                         signals.Cause("dns-temporary", True))
        for output in ("Warning: attachment got HTTP Error 503: retrying", "TimeoutError: a warning without a traceback",
                       "Source update review can be retried: the publication base changed"):
            with self.subTest(output=output):
                self.assertEqual(self.classify(output), signals.Cause("job-failed"))

    def test_development_wrapper_preserves_fatal_transport_cause(self):
        collector = signals.FailedJob(149849289618, "aichi-eia", "collect", "collect-notices", "failure")
        wrapper = ("Project history review failed: Command ['/opt/python3', '-B', "
                   "'scripts/collect_development_discovery.py', '--source', 'aichi-eia', "
                   "'--history-dir', '/tmp/private/history'] returned non-zero exit status 1.")
        status = "##[error]Process completed with exit code 1."
        wrapped_fatal = f"aichi-eia: HTTP Error 503: private\n{wrapper}\n{status}"
        wrapped_warning = f"Warning: aichi-eia attachment: HTTP Error 503: private\n{wrapper}\n{status}"
        self.assertEqual(signals.classify_failure(collector, wrapped_fatal), signals.Cause("http-503", True))
        self.assertEqual(signals.classify_failure(collector, wrapped_warning), signals.Cause("job-failed"))

    def test_explicit_retry_status_only_applies_to_source_collection(self):
        self.assertEqual(self.classify("check_retail_rent_update.py: intermediate revision changed", 75),
                         signals.Cause("retry-source", True))
        review = signals.FailedJob(101, "retail-rent", "review", "submit-review", "failure")
        self.assertEqual(signals.classify_failure(review, "##[error]Process completed with exit code 75."),
                         signals.Cause("job-failed"))

    def test_uses_terminal_exception_of_chain_and_allows_only_known_types(self):
        traceback = ('Traceback (most recent call last):\n  File "private.py", line 1, in test\n'
                     'urllib.error.HTTPError: HTTP Error 503: https://secret\n')
        self.assertEqual(self.classify(traceback), signals.Cause("http-503", True))
        wrapped = (traceback + '\nThe above exception was the direct cause of the following exception:\n'
                   '\nTraceback (most recent call last):\n  File "private.py", line 2, in test\n')
        self.assertEqual(self.classify(wrapped + "ValueError: private input"), signals.Cause("ValueError"))
        self.assertEqual(self.classify(wrapped + "CustomPrivateError: sensitive data"), signals.Cause("job-failed"))
        self.assertEqual(self.classify(wrapped + "RetrySource: <urlopen error timed out>"),
                         signals.Cause("transport-timeout", True))

    def test_ignores_failure_outside_the_failed_steps_time_window(self):
        failure = signals.FailedJob(101, "retail-rent", "check", "compare-source", "failure",
                                    "2026-12-11T03:00:00Z", "2026-12-11T03:00:02Z")
        log = ('2026-12-11T02:59:59.001Z check_retail_rent_update.py: HTTP Error 503: private\n'
               '2026-12-11T02:59:59.090Z ##[error]Process completed with exit code 1.\n'
               '2026-12-11T03:00:02.903Z ##[error]Process completed with exit code 65.\n')
        self.assertEqual(signals.classify_failure(failure, log), signals.Cause("validation-failed"))

    def test_job_timeout_and_workflow_fallback_are_distinct(self):
        timeout = signals.FailedJob(101, "aichi-eia", "collect", "collect-notices", "timed_out")
        fallback = signals.FailedJob(None, "development-projects", "workflow", "job", "startup_failure")
        self.assertEqual(signals.classify_failure(timeout), signals.Cause("job-timeout", True))
        self.assertEqual(signals.classify_failure(fallback), signals.Cause("workflow-failed"))


if __name__ == "__main__":
    unittest.main()
