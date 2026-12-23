"""Test source patch reuse with synthetic GitHub API responses."""

import hashlib
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from find_source_patch import PRODUCERS, LookupError, artifact_name, find_source_patch, github_api
from source_registry import FAMILY_SOURCES, SOURCES


BASE = 'a' * 40
REVISION = '2026-12:verified'
REPO = 'own/data'
SOURCE = 'retail-rent'
PRODUCER = '.github/workflows/check-data-updates.yml'


class FindSourcePatchTests(unittest.TestCase):
    def setUp(self):
        self.name = artifact_name(SOURCE, REVISION, BASE)
        self.api = self.enterContext(patch('find_source_patch.github_api'))
        self.pages = []
        self.runs = {}
        self.api.side_effect = self.response

    def response(self, endpoint, *fields, paginate=False):
        if endpoint == f'repos/{REPO}':
            return {'id': 5, 'default_branch': 'trunk'}
        if endpoint == f'repos/{REPO}/actions/artifacts':
            self.assertEqual(fields, (f'name={self.name}', 'per_page=100'))
            self.assertTrue(paginate)
            return self.pages
        return self.runs[int(endpoint.rsplit('/', 1)[-1])]

    def artifact(self, artifact_id, run_id, **run_metadata):
        return {
            'name': self.name,
            'id': artifact_id,
            'expired': False,
            'expires_at': '2099-01-01T00:00:00Z',
            'workflow_run': {
                'id': run_id, 'repository_id': 5, 'head_repository_id': 5,
                'head_sha': BASE, 'head_branch': 'trunk', **run_metadata,
            },
        }

    def workflow_run(self, run_id, **overrides):
        self.runs[run_id] = {
            'id': run_id, 'repository': {'id': 5}, 'head_repository': {'id': 5},
            'head_sha': BASE, 'head_branch': 'trunk', 'event': 'workflow_dispatch',
            'path': PRODUCER, **overrides,
        }

    def lookup(self):
        return find_source_patch(SOURCE, REVISION, BASE, REPO)

    def test_patch_lookup_covers_every_registered_source(self):
        self.assertEqual(PRODUCERS.keys(), SOURCES.keys())

    def test_family_surveys_only_reuse_common_workflow_patches(self):
        for source in FAMILY_SOURCES:
            with self.subTest(source=source):
                self.name = artifact_name(source, REVISION, BASE)
                self.pages = [{'artifacts': []}]
                self.assertIsNone(find_source_patch(source, REVISION, BASE, REPO)['artifact_id'])
                self.pages = [{'artifacts': [self.artifact(11, 20), self.artifact(12, 21)]}]
                self.workflow_run(20, event='schedule')
                self.workflow_run(21, path='.github/workflows/update-regional-insights.yml')
                self.assertEqual(find_source_patch(source, REVISION, BASE, REPO)['artifact_id'], 11)

    def test_reprepare_when_a_revision_has_no_digest_of_the_file(self):
        from find_source_patch import for_collection
        for source in ("resident-ages", "resident-registry", "census-small-areas", "housing-starts",
                       "family-schools", "station-passengers"):
            with self.subTest(source=source):
                self.assertEqual(for_collection(source, REVISION, BASE, REPO),
                                 dict(name=artifact_name(source, REVISION, BASE), run_id=None, artifact_id=None))
        self.api.assert_not_called()
        source = "condo-transactions"
        self.name = artifact_name(source, REVISION, BASE)
        self.pages = [{"artifacts": [self.artifact(11, 20)]}]
        self.workflow_run(20, event="workflow_dispatch")
        self.assertEqual(for_collection(source, REVISION, BASE, REPO)["artifact_id"], 11)

    def test_municipal_sale_offers_can_reach_patch_preparation(self):
        for source in ("osaka-sale-offers", "shinshiro-sale-offers"):
            self.name = artifact_name(source, REVISION, BASE)
            self.pages = [{"artifacts": [self.artifact(11, 20)]}]
            self.workflow_run(20, event="workflow_dispatch")
            self.assertEqual(find_source_patch(source, REVISION, BASE, REPO)["artifact_id"], 11)

    def test_stable_name_and_missing_artifact(self):
        self.pages = [{'artifacts': []}]
        digest = hashlib.sha256(REVISION.encode()).hexdigest()
        self.assertEqual(self.lookup(), {
            'name': f'source-patch-v1-{SOURCE}-{BASE}-{digest}',
            'run_id': None, 'artifact_id': None,
        })

    def test_checks_run_metadata_and_all_pages(self):
        self.pages = [
            {'artifacts': [self.artifact(12, 21), self.artifact(13, 22),
                           self.artifact(14, 23, head_repository_id=6)]},
            {'artifacts': [self.artifact(11, 20), self.artifact(15, 24)]},
        ]
        self.workflow_run(20, event='schedule')
        self.workflow_run(21, event='pull_request_target')
        self.workflow_run(22, path='.github/workflows/another.yml')
        self.workflow_run(24, head_repository={'id': 6})
        self.assertEqual(self.lookup(), {'name': self.name, 'run_id': 20, 'artifact_id': 11})

    def test_selects_latest_usable_artifact(self):
        self.pages = [{'artifacts': [
            {**self.artifact(11, 20), 'created_at': '2026-12-09T01:00:00Z'},
            {**self.artifact(12, 21), 'created_at': '2026-12-09T00:00:00Z'},
            {**self.artifact(13, 22), 'expired': True},
            {**self.artifact(14, 23), 'expires_at': '2000-01-01T00:00:00Z'},
            {**self.artifact(15, 24), 'name': self.name + '-other'},
            self.artifact(16, 25, head_sha='b' * 40),
            self.artifact(17, 26, head_branch='other'),
        ]}]
        self.workflow_run(20, path='.github/workflows/update-retail-rent.yml')
        self.workflow_run(21)
        self.assertEqual(self.lookup(), {'name': self.name, 'run_id': 20, 'artifact_id': 11})

    def test_rejects_retail_workflow_for_land_prices(self):
        self.name = artifact_name('land-prices', REVISION, BASE)
        self.pages = [{'artifacts': [self.artifact(11, 20)]}]
        self.workflow_run(20, path='.github/workflows/update-retail-rent.yml')
        result = find_source_patch('land-prices', REVISION, BASE, REPO)
        self.assertIsNone(result['artifact_id'])

    def test_census_accepts_patches_only_from_its_own_weekly_workflow(self):
        self.name = artifact_name('census-small-areas', REVISION, BASE)
        self.pages = [{'artifacts': [self.artifact(11, 20), self.artifact(12, 21)]}]
        self.workflow_run(20, path='.github/workflows/check-census-small-areas.yml', event='schedule')
        self.workflow_run(21, path='.github/workflows/check-data-updates.yml')
        result = find_source_patch('census-small-areas', REVISION, BASE, REPO)
        self.assertEqual(result['artifact_id'], 11)

    def test_api_failure_during_run_verification_propagates(self):
        self.pages = [{'artifacts': [self.artifact(11, 20)]}]
        self.api.side_effect = [
            {'id': 5, 'default_branch': 'trunk'},
            self.pages,
            LookupError('Temporary GitHub API failure'),
        ]
        with self.assertRaisesRegex(LookupError, 'Temporary GitHub API failure'):
            self.lookup()


class GitHubApiTests(unittest.TestCase):
    @patch('find_source_patch.subprocess.run')
    def test_decodes_consecutive_pages(self, run):
        run.return_value.stdout = ' {"artifacts":[1]}{"artifacts":[2]}\n'
        self.assertEqual(github_api('repos/own/data/actions/artifacts', paginate=True),
                         [{'artifacts': [1]}, {'artifacts': [2]}])

    @patch('find_source_patch.subprocess.run')
    def test_cli_failure_does_not_report_subprocess_output(self, run):
        run.side_effect = subprocess.CalledProcessError(
            1, ['gh'], output='sensitive output', stderr='sensitive error',
        )
        with self.assertRaisesRegex(LookupError,
                                    '^GitHub API request failed during source patch lookup$'):
            github_api('repos/own/data')


if __name__ == '__main__':
    unittest.main()
