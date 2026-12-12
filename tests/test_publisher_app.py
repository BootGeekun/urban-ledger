"""Keep the App key in the publisher, outside collection and PR verification."""

from pathlib import Path
import unittest


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"


class PublisherBoundaryTests(unittest.TestCase):
    def test_credentials_are_job_local_and_not_forwarded_by_callers(self):
        for name, job in (("update-source", "review"), ("collect-project-source", "publish")):
            with self.subTest(workflow=name):
                workflow = (WORKFLOWS / f"{name}.yml").read_text()
                before, publisher = workflow.split(f"\n  {job}:\n")
                self.assertNotIn("data-publisher", before)
                self.assertNotIn("secrets.", before)
                self.assertNotIn(": write", before)
                self.assertIn("environment: data-publisher", publisher)
                self.assertIn("github.event.repository.default_branch", publisher)
                self.assertEqual(publisher.count("secrets.DATA_PUBLISHER_PRIVATE_KEY"), 1)
                self.assertIn("vars.DATA_PUBLISHER_APP_ID == '' && github.token || steps.publisher-token.outputs.token",
                              publisher)
                self.assertIn('if [[ -z "$GH_TOKEN" ]]', publisher)
                self.assertIn("permission-contents: write", publisher)
                self.assertIn("permission-pull-requests: write", publisher)
                self.assertNotIn("owner:", publisher)
        for name in ("check-data-updates", "collect-development-discovery", "verify-public-data", "admit-data-update"):
            workflow = (WORKFLOWS / f"{name}.yml").read_text()
            self.assertNotIn("secrets: inherit", workflow)
            self.assertNotIn("DATA_PUBLISHER_PRIVATE_KEY", workflow)

    def test_project_lock_and_retry_include_publication(self):
        workflow = (WORKFLOWS / "collect-project-source.yml").read_text()
        lock, jobs = workflow.split("\njobs:\n")
        self.assertIn("group: project-history-${{ inputs.source }}", lock)
        self.assertIn("artifact-ids: ${{ needs.collect.outputs.artifact_id }}", jobs)
        self.assertIn("steps.candidate.outputs.artifact-id == ''", jobs)
        self.assertIn("steps.candidate.outcome != 'failure'", jobs)
        self.assertIn("steps.observation.outcome == 'success' && needs.collect.result == 'success'", jobs)
        self.assertNotIn("secrets: inherit", jobs)

    def test_probe_is_manual_and_does_not_use_the_scheduled_app_switch(self):
        workflow = (WORKFLOWS / "check-publisher.yml").read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("schedule:", workflow)
        self.assertNotIn("pull_request:", workflow)
        self.assertIn("github.ref == 'refs/heads/main'", workflow)
        self.assertIn("vars.ROUTINE_DATA_MERGE != 'enabled'", workflow)
        self.assertIn("environment: data-publisher", workflow)
        self.assertIn("app-id: ${{ inputs.app_id }}", workflow)
        self.assertIn("ACTIONS_READ_TOKEN: ${{ github.token }}", workflow)
        self.assertIn("GH_TOKEN: ${{ steps.publisher-token.outputs.token }}", workflow)
        self.assertNotIn("contents: write", workflow.split("    steps:", 1)[0])
        self.assertNotIn("pull-requests: write", workflow.split("    steps:", 1)[0])
        verify = (WORKFLOWS / "verify-public-data.yml").read_text()
        self.assertIn("startsWith(github.head_ref, 'check/publisher-')", verify)
        self.assertIn("github.event.action, github.event.pull_request.number", verify)
