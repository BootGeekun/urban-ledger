"""Keep the App key in the publisher, outside collection and PR verification."""

from pathlib import Path
import unittest


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"


class PublisherBoundaryTests(unittest.TestCase):
    def test_only_the_publisher_job_reads_the_environment_key(self):
        for name, job in (("update-source", "review"), ("collect-project-source", "publish")):
            with self.subTest(workflow=name):
                workflow = (WORKFLOWS / f"{name}.yml").read_text()
                before, publisher = workflow.split(f"\n  {job}:\n")
                self.assertNotIn("data-publisher", before)
                # Only the read-only XCT001 preparation can receive its own non-publishing key.
                if name == "update-source":
                    api_key = "REINFOLIB_API_KEY: ${{ inputs.source == 'appraisal-roads' && secrets.REINFOLIB_API_KEY || '' }}"
                    self.assertIn(api_key, before.split("        id: prepare\n", 1)[1])
                    self.assertNotIn("REINFOLIB_API_KEY", publisher)
                    before = before.replace(api_key, "", 1)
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
        for name in ("verify-public-data", "admit-data-update"):
            workflow = (WORKFLOWS / f"{name}.yml").read_text()
            self.assertNotIn("secrets: inherit", workflow)
            if name == "admit-data-update":
                workflow, refresh = workflow.split("\n  refresh:\n")
                self.assertIn("environment: data-publisher", refresh)
                self.assertIn("github.ref == 'refs/heads/main'", refresh)
                self.assertEqual(refresh.count("secrets.DATA_PUBLISHER_PRIVATE_KEY"), 1)
                self.assertNotIn("permission-pull-requests: write", refresh)
                self.assertNotIn("contents: write", refresh.split("    steps:", 1)[0])
                self.assertEqual(refresh.count("if: steps.prepare.outputs.revision != ''"), 2)
                self.assertLess(refresh.index("scripts/refresh_publication.py"), refresh.index("private-key:"))
                self.assertIn("PUBLISHER_TOKEN: ${{ steps.publisher-token.outputs.token }}", refresh)
            self.assertNotIn("DATA_PUBLISHER_PRIVATE_KEY", workflow)

    def test_every_call_forwards_only_the_publisher_key_by_name(self):
        # Missing even one hop leaves the Environment secret empty in the final job.
        routes = {
            "check-data-updates": ("update-source", "collect-development-discovery"),
            "check-census-small-areas": ("update-source",),
            "update-retail-rent": ("update-source",),
            "collect-project-history": ("collect-development-discovery",),
            "collect-development-discovery": ("collect-project-source",),
        }
        key = "DATA_PUBLISHER_PRIVATE_KEY"
        mapping = "    secrets:\n      DATA_PUBLISHER_PRIVATE_KEY: ${{ secrets.DATA_PUBLISHER_PRIVATE_KEY }}\n"
        for caller, targets in routes.items():
            with self.subTest(caller=caller):
                text = (WORKFLOWS / f"{caller}.yml").read_text()
                self.assertNotIn("secrets: inherit", text)
                self.assertNotIn("environment: data-publisher", text)
                if caller == "check-data-updates":
                    api_key = "REINFOLIB_API_KEY: ${{ matrix.source == 'appraisal-roads' && secrets.REINFOLIB_API_KEY || '' }}"
                    self.assertIn(api_key, text.split("  check:\n", 1)[1].split("  development-projects:", 1)[0])
                    text = text.replace(api_key, "", 1)
                self.assertEqual(text.count("secrets."), len(targets))
                for target in targets:
                    self.assertIn(f"    uses: ./.github/workflows/{target}.yml\n" + mapping, text)
                    callee = (WORKFLOWS / f"{target}.yml").read_text()
                    self.assertIn(f"  workflow_call:\n    secrets:\n      {key}:\n        required: true\n", callee)

    def test_project_lock_and_retry_include_publication(self):
        workflow = (WORKFLOWS / "collect-project-source.yml").read_text()
        lock, jobs = workflow.split("\njobs:\n")
        self.assertIn("group: project-history-${{ inputs.source }}", lock)
        self.assertIn("artifact-ids: ${{ needs.collect.outputs.artifact_id }}", jobs)
        collect, publish = jobs.split("\n  publish:\n")
        self.assertLess(collect.index("Record success or keep the source eligible to retry"),
                        collect.index("Save the prepared project history"))
        self.assertIn("steps.observation.outcome == 'success' && steps.observation.outputs.publish != 'true'", collect)
        self.assertIn("steps.observation.outcome == 'success' && needs.collect.result == 'success'", publish)
        self.assertIn("key: project-collection-success-v1-", publish)
        self.assertNotIn("project-collection-retry", publish)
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
