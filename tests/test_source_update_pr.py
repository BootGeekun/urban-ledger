"""Exercise review publication with local Git and a fake GitHub API."""

from base64 import b64encode
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from subprocess import CompletedProcess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from source_update_pr import RetryableUpdateError, Review, UpdateError, git, main, patch_tree, sha


class FakeGitHub:
    def __init__(self, remote, base):
        self.remote = remote
        self.base = base
        self.pr = None
        self.closed = []
        self.legacy = []
        self.fail_creation = False
        self.lose_creation_response = False
        self.fail_open_pr = False
        self.before_push = None
        self.fetches = 0
        self.pushes = 0
        self.created_body = None

    def tip(self, ref):
        try:
            return sha(git('--git-dir', self.remote, 'rev-parse', '--verify', ref))
        except UpdateError:
            return None

    def review(self, revision, source='retail-rent'):
        review = Review(source, revision)

        def api(endpoint, *fields, method='GET', paginate=False):
            if endpoint == 'pulls' and method == 'POST':
                if self.fail_creation:
                    raise UpdateError('Pull request creation failed')
                self.created_body = next(field.removeprefix('body=') for field in fields if field.startswith('body='))
                self.pr = {
                    'number': 1 + len(self.closed), 'html_url': 'https://example.invalid/review',
                    'head': {'ref': review.branch, 'repo': {'full_name': review.repo},
                             'sha': self.tip(review.ref)},
                    'base': {'ref': review.base}, 'body': 'Review notes', 'merged_at': None,
                }
                if self.lose_creation_response:
                    raise RetryableUpdateError('Connection reset while opening pull request')
                return self.pr
            if endpoint == 'pulls' and 'state=open' in fields:
                if self.fail_open_pr:
                    raise RetryableUpdateError('HTTP 503')
                prs = self.legacy.copy()
                if self.pr:
                    prs.append({**self.pr, 'head': {**self.pr['head'], 'sha': self.tip(review.ref)}})
                return prs
            if endpoint == 'pulls' and 'state=closed' in fields:
                if 'per_page=1' not in fields or paginate:
                    raise AssertionError('Expected one closed pull request at most')
                return self.closed[-1:]
            if endpoint == 'git/ref/heads/main':
                return {'object': {'sha': self.base}}
            if endpoint == f'git/matching-refs/heads/{review.branch}':
                tip = self.tip(review.ref)
                return [{'ref': review.ref, 'object': {'sha': tip}}] if tip else []
            if endpoint.startswith('contents/'):
                path = endpoint.removeprefix('contents/')
                ref = self.tip(review.ref)
                if fields != (f'ref={ref}',) or method != 'GET':
                    raise AssertionError('Read the manifest at the verified proposal commit only')
                body = git('--git-dir', self.remote, 'show', f'{ref}:{path}')
                return {'type': 'file', 'path': path, 'encoding': 'base64',
                        'content': b64encode(body).decode() + '\n'}
            if endpoint.startswith('git/commits/'):
                commit = endpoint.rsplit('/', 1)[1]
                parents, author, message = git('--git-dir', self.remote, 'show', '-s',
                                               '--format=%P%x00%ae%x00%B', commit).decode().split('\0')
                return {'parents': [{'sha': parent} for parent in parents.split()],
                        'author': {'email': author}, 'message': message.rstrip('\n')}
            raise AssertionError(endpoint)

        def remote_git(action, *args):
            if action == 'push' and self.before_push:
                self.before_push()
            git(action, *(self.remote if arg.endswith('.git') else arg for arg in args))
            self.fetches += action == 'fetch'
            self.pushes += action == 'push'

        review.api = api
        review.remote_git = remote_git
        return review


class SourceUpdateTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        work = self.root / 'work'
        work.mkdir()
        previous = Path.cwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(work)
        self.summary = self.root / 'summary.md'
        self.enterContext(patch.dict(os.environ, {
            'GITHUB_REPOSITORY': 'own/data', 'BASE_BRANCH': 'main',
            'GITHUB_STEP_SUMMARY': str(self.summary),
        }))
        git('init', '-b', 'main')
        git('config', 'user.name', 'Reviewer')
        git('config', 'user.email', 'reviewer@example.invalid')
        self.data = Path('data/raw/rent/retail-prices')
        self.data.mkdir(parents=True)
        (self.data / 'old.json').write_text('{}\n')
        self.published = Path('data/published/retail-rent')
        (self.published / 'areas').mkdir(parents=True)
        (self.published / 'current.json').write_text(json.dumps({
            'through': '2026-10', 'areas': {'27127': 'versions/previous/27127.json'},
        }))
        (self.published / 'areas/27127.json').write_text('{}\n')
        Path('README.md').write_text('base\n')
        git('add', '.')
        git('commit', '-m', 'Base')
        self.base = sha(git('rev-parse', 'HEAD'))
        remote = str(self.root / 'remote.git')
        git('clone', '--bare', '.', remote)
        self.host = FakeGitHub(remote, self.base)
        self.out = self.enterContext(redirect_stdout(io.StringIO()))

    def patch(self, name, *, unrelated=False):
        (self.data / 'old.json').unlink()
        # NUL ensures Git emits a binary patch.
        (self.data / 'archive.zip').write_bytes(b'\0' + name.encode())
        (self.published / 'current.json').write_text(json.dumps({
            'through': '2026-11', 'areas': {'27127': 'versions/new/27127.json'},
        }))
        (self.published / 'areas/27127.json').write_text(json.dumps({'test': name}))
        if unrelated:
            Path('README.md').write_text('unexpected\n')
        git('add', '-A')
        target = self.root / f'{name}.patch'
        target.write_bytes(git('diff', '--cached', '--binary', '--full-index'))
        git('reset', '--hard', 'HEAD')
        return target

    def publish(self, revision, patch):
        self.host.review(revision).publish(self.base, patch)

    def advance_main(self, path, value):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
        git('add', str(path))
        git('commit', '-m', f'Update {path}')
        self.base = self.host.base = sha(git('rev-parse', 'HEAD'))
        git('push', self.host.remote, 'HEAD:main')

    def data_patch(self, path, value):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
        git('add', str(path))
        target = self.root / 'source.patch'
        target.write_bytes(git('diff', '--cached', '--binary', '--full-index'))
        git('reset', '--hard', 'HEAD')
        return target

    def test_renamed_pdf_is_rejected_before_the_road_store_is_used(self):
        source = "osaka-standard-roads"
        folder = Path(f"data/raw/{source}/revisions/2024") / ("a" * 64)
        folder.mkdir(parents=True)
        original = folder / "52.pdf"
        original.write_bytes(b"%PDF-1.7\x00")
        git("add", str(original))
        output = Path(f"data/published/{source}/areas/27127.json")
        with self.assertRaisesRegex(UpdateError, "raw original"):
            patch_tree(source, self.base, self.data_patch(output, original.read_text()))

    def test_l02_patch_accepts_both_publications_but_no_new_or_modified_archives(self):
        source = 'prefecture-land-price-survey'
        raw = Path('data/raw') / source
        first = raw / '2026-07-01/L02-26_GML-aaaaaaaaaaaa.zip'
        first.parent.mkdir(parents=True)
        first.write_bytes(b'\0retained')
        git('add', str(first))
        git('commit', '-m', 'Adopted L02 archive')
        base = sha(git('rev-parse', 'HEAD'))
        next_zip = first.with_name('L02-26_GML-bbbbbbbbbbbb.zip')
        next_zip.write_bytes(b'\0corrected')
        manifests = [raw / 'history-manifest.json', raw / 'manifest.json']
        manifests.extend(Path('data/published') / dataset / 'current.json' for dataset in (source, source + '-history'))
        for path in manifests:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{}\n')
        git('add', 'data')
        patch_path = self.root / 'l02.patch'
        patch_path.write_bytes(git('diff', '--cached', '--binary', '--full-index'))
        with self.assertRaisesRegex(UpdateError, 'Unexpected L02 update path'):
            patch_tree(source, base, patch_path)
        git("restore", "--staged", str(next_zip))
        patch_path.write_bytes(git('diff', '--cached', '--binary', '--full-index'))
        self.assertEqual(set(patch_tree(source, base, patch_path)[1]), {str(path) for path in manifests})
        first.write_bytes(b'\0overwritten')
        git('add', str(first))
        patch_path.write_bytes(git('diff', '--cached', '--binary', '--full-index'))
        with self.assertRaisesRegex(UpdateError, 'Unexpected L02 update path'):
            patch_tree(source, base, patch_path)

    def test_pending_offer_history_cannot_be_overwritten_or_reintroduced_after_closing(self):
        source = 'shinshiro-sale-offers'
        manifest = Path('data/raw') / source / 'manifest.json'
        current = Path('data/published') / source / 'current.json'
        self.advance_main(manifest, json.dumps({'editions': ['A']}))
        self.advance_main(current, '{}')

        def proposal(*editions):
            current.write_text(json.dumps({'observations': editions}))
            git('add', str(current))
            return self.data_patch(manifest, json.dumps({'editions': editions}))

        first = self.host.review('1', source)
        self.assertIsNone(first.proposed_offers())
        first.publish(self.base, proposal('A', 'B'))
        second = self.host.review('2', source)
        self.assertEqual(second.proposed_offers(), {'manifest': {'editions': ['A', 'B']}, 'unsubmitted': False})
        with self.assertRaisesRegex(UpdateError, 'append one'):
            second.publish(self.base, proposal('A', 'C'))
        second.publish(self.base, proposal('A', 'B', 'A'))
        self.assertEqual(second.proposed_offers()['manifest'], {'editions': ['A', 'B', 'A']})
        self.assertEqual(self.host.pushes, 2)
        self.host.closed.append(second.open_pr())
        self.host.pr = None
        self.assertIsNone(second.proposed_offers())
        with self.assertRaisesRegex(UpdateError, 'append one'):
            self.host.review('3', source).publish(self.base, proposal('A', 'B', 'A', 'C'))
        self.assertEqual(self.host.pushes, 2)

    def test_sale_offer_recovers_after_push_when_pr_creation_failed(self):
        source = 'shinshiro-sale-offers'
        path = Path('data/raw') / source / 'manifest.json'
        self.advance_main(path, json.dumps({'editions': ['A']}))
        first = self.host.review('price-B', source)
        self.host.fail_creation = True
        patch_b = self.data_patch(path, json.dumps({'editions': ['A', 'B']}))
        with self.assertRaisesRegex(UpdateError, 'creation failed'):
            first.publish(self.base, patch_b)
        self.assertEqual(first.proposed_offers(), {'manifest': {'editions': ['A', 'B']}, 'unsubmitted': True})
        self.assertEqual(self.host.pushes, 1)
        # Retrying an unchanged observation reuses the tip and can retry creating the PR.
        with self.assertRaisesRegex(UpdateError, 'creation failed'):
            first.publish(self.base, patch_b)
        self.assertEqual(self.host.pushes, 1)
        self.host.fail_creation = False
        followup = self.host.review('price-C', source)
        with self.assertRaisesRegex(UpdateError, 'append one'):
            followup.publish(self.base, self.data_patch(path, json.dumps({'editions': ['A', 'C']})))
        followup.publish(self.base, self.data_patch(path, json.dumps({'editions': ['A', 'B', 'C']})))
        self.assertEqual(followup.proposed_offers(), {
            'manifest': {'editions': ['A', 'B', 'C']}, 'unsubmitted': False,
        })
        self.assertEqual(self.host.pushes, 2)

    def test_sale_offer_patches_can_only_modify_the_two_existing_source_files(self):
        sources = ('osaka-sale-offers', 'shinshiro-sale-offers')
        paths = {
            source: (Path('data/raw') / source / 'manifest.json', Path('data/published') / source / 'current.json')
            for source in sources
        }
        for pair in paths.values():
            for path in pair:
                path.parent.mkdir(parents=True)
                path.write_text('{}\n')
        git('add', 'data')
        git('commit', '-m', 'Adopt municipal sale offer sources')
        base = sha(git('rev-parse', 'HEAD'))
        patch_path = self.root / 'sale-offers.patch'

        for source, other in (sources, sources[::-1]):
            manifest, current = paths[source]
            for path in (manifest, current):
                path.write_text('{"updated":true}\n')
            git('add', str(manifest), str(current))
            patch_path.write_bytes(git('diff', '--cached', '--binary', '--full-index'))
            self.assertEqual(set(patch_tree(source, base, patch_path)[1]), {str(manifest), str(current)})
            git('reset', '--hard', 'HEAD')

            unexpected = (
                (manifest.with_name('source.csv'), 'retained original'),
                (current.with_name('detail.json'), '{}'),
                (paths[other][0], '{"differentSource":true}'),
            )
            for path, content in unexpected:
                with self.subTest(source=source, path=path), self.assertRaises(UpdateError):
                    patch_tree(source, base, self.data_patch(path, content))
            git('rm', str(current))
            patch_path.write_bytes(git('diff', '--cached', '--binary', '--full-index'))
            with self.subTest(source=source), self.assertRaises(UpdateError):
                patch_tree(source, base, patch_path)
            git('reset', '--hard', 'HEAD')

        # A later data PR cannot introduce the publication if it is missing in the adopted base.
        old_current = paths[sources[0]][1]
        git('rm', str(old_current))
        git('commit', '-m', 'Fixture without one adopted publication')
        with self.assertRaises(UpdateError):
            patch_tree(sources[0], sha(git('rev-parse', 'HEAD')), self.data_patch(old_current, '{}\n'))

    def test_brief_pr_sync_delay_does_not_repeat_a_push(self):
        self.publish('a', self.patch('a'))
        review = self.host.review('b')
        read = review.open_pr
        stale = read()
        def delayed():
            if self.host.pushes == 2 and not pause.called:
                return stale
            return read()
        with patch('source_update_pr.sleep') as pause, patch.object(review, 'open_pr', side_effect=delayed):
            review.publish(self.base, self.patch('b'))
            pause.assert_called_once_with(1)
        self.assertEqual(self.host.pushes, 2)
        self.assertTrue(review.status()['pending'])

    def test_push_waits_for_a_delayed_ref_without_repeating_upload_or_push(self):
        for revision in ('a', 'b'):
            review = self.host.review(revision)
            read = review.branch_tip
            previous = read()
            before = self.host.pushes

            def delayed():
                return previous if self.host.pushes > before and not pause.called else read()

            with patch('source_update_pr.sleep') as pause, patch.object(review, 'branch_tip', side_effect=delayed):
                review.publish(self.base, self.patch(revision))
                pause.assert_called_once_with(1)
            self.assertEqual(self.host.pushes, before + 1)
            self.assertEqual(self.host.pr['number'], 1)
            self.assertTrue(review.status()['pending'])

    def test_ref_wait_rejects_competing_writers_and_stops_on_base_change_or_timeout(self):
        review = self.host.review('a')
        with patch('source_update_pr.sleep') as pause:
            for previous, other in (('old', 'third'), (None, 'third'), ('old', None), ('new', 'old')):
                with self.subTest(previous=previous, other=other), patch.object(review, 'branch_tip', return_value=other):
                    with self.assertRaisesRegex(UpdateError, 'branch changed'):
                        review.await_pushed_tip(previous, 'new', self.base)
                    pause.assert_not_called()
            with patch.object(review, 'branch_tip', return_value='old'):
                with self.assertRaises(RetryableUpdateError):
                    review.await_pushed_tip('old', 'new', self.base)
                self.assertEqual([call.args[0] for call in pause.call_args_list], [1, 2, 4, 8])
                pause.reset_mock()
                self.host.base = 'f' * 40
                with self.assertRaisesRegex(RetryableUpdateError, 'default branch advanced'):
                    review.await_pushed_tip('old', 'new', self.base)
                pause.assert_called_once_with(1)
            self.assertEqual(self.host.pushes, 0)

    def test_pr_sync_only_waits_for_the_previous_head_and_has_a_deadline(self):
        review = self.host.review('b')
        old = {'number': 1, 'head': {'sha': 'old'}}
        with patch('source_update_pr.sleep') as pause, patch.object(review, 'branch_tip', return_value='new'):
            for other in (None, dict(old, number=2), dict(old, head={'sha': 'unexpected'})):
                with patch.object(review, 'open_pr', return_value=other), self.assertRaises(UpdateError):
                    review.await_updated_pr(old, 'new', self.base)
            pause.assert_not_called()
            with patch.object(review, 'open_pr', return_value=old), self.assertRaises(RetryableUpdateError):
                review.await_updated_pr(old, 'new', self.base)
            self.assertEqual([call.args[0] for call in pause.call_args_list], [1, 2, 4, 8])

    def test_refresh_advancing_base_preserves_review_and_appends_commit(self):
        self.publish('a', self.patch('a'))
        for label in ('Approve workflows to run', 'Checks', 'Verify public data', 'Files changed'):
            self.assertIn(label, self.host.created_body)
        review = self.host.review('a')
        first = self.host.tip(review.ref)
        self.assertEqual(review.status(), {'pending': True, 'held': False, 'url': self.host.pr['html_url']})
        self.assertEqual(self.host.review('b').status(), {'pending': False, 'held': False, 'url': None})
        self.assertEqual(git('show', f'{first}:{self.data}/archive.zip'), b'\0a')
        self.assertFalse(git('ls-tree', '-r', first, '--', str(self.data / 'old.json')))
        message = git('show', '-s', '--format=%B', first).decode()
        self.assertIn('Revision: `a`', message)
        self.assertIn('Published through: 2026-11', message)
        self.assertIn('Changed area files: 1 (1 total in the updated release)', message)
        self.assertIn(f'Base commit: `{self.base}`', message)
        self.assertIn('Published through: 2026-11', self.out.getvalue())
        self.assertIn('Published through: 2026-11', self.summary.read_text())

        Path('README.md').write_text('advanced base\n')
        git('commit', '-am', 'Advance main')
        self.base = self.host.base = sha(git('rev-parse', 'HEAD'))
        self.publish('b', self.patch('b'))
        refreshed = self.host.tip(review.ref)
        self.assertEqual(git('show', '-s', '--format=%P', refreshed).decode().split(), [first, self.base])
        self.assertNotIn(b'README.md', git('diff', '--name-only', f'{self.base}...{refreshed}'))
        self.assertEqual(git('show', f'{refreshed}:README.md'), b'advanced base\n')
        self.assertEqual(self.host.pr['body'], 'Review notes')
        self.assertEqual(self.host.pr['number'], 1)
        self.assertTrue(self.host.review('b').status()['pending'])
        self.assertFalse(review.status()['pending'])
        self.publish('b', self.root / 'missing.patch')
        self.assertEqual(self.host.pushes, 2)

    def test_merge_markers_bind_both_parents_and_preserve_legacy_holds(self):
        self.publish('a', self.patch('a'))
        review = self.host.review('b')
        first = self.host.tip(review.ref)
        self.advance_main('README.md', 'advanced base\n')
        self.publish('b', self.patch('b'))
        refreshed = self.host.tip(review.ref)
        info = review.api(f'git/commits/{refreshed}')
        author = info['author']['email']
        message = info['message']
        self.assertTrue(message.endswith(f' {self.base} {first}'))
        expected = (review.digest, self.base)
        self.assertEqual(review.marker(message, [first, self.base], author), expected)
        for parents in ([self.base, first], [first], ['0' * 40, self.base],
                        [first, '0' * 40], [first, self.base, first]):
            with self.subTest(parents=parents):
                self.assertIsNone(review.marker(message, parents, author))
        self.assertIsNone(review.marker(message, [first, self.base], 'other@example.org'))
        legacy = message.removesuffix(f' {first}')
        self.assertEqual(review.marker(legacy, [self.base, first], author), expected)
        self.assertIsNone(review.marker(legacy, [first, self.base], author))
        self.host.closed.append(review.open_pr())
        self.host.pr = None
        self.assertTrue(review.status()['held'])
        with patch.object(review, 'remote_marker', return_value=review.marker(legacy, [self.base, first], author)):
            self.assertTrue(review.status()['held'])

    def test_orphan_is_reused_and_closed_revision_is_not_reopened(self):
        candidate = self.patch('a')
        self.host.fail_creation = True
        with self.assertRaisesRegex(UpdateError, 'creation failed'):
            self.publish('a', candidate)
        self.host.fail_creation = False
        self.publish('a', candidate)
        self.assertEqual(self.host.pushes, 1)
        self.host.closed.append(self.host.pr)
        self.host.pr = None
        self.advance_main('scripts/publish_retail_rent.py', '# Changed builder\n')
        self.assertEqual(self.host.review('a').status(),
                         {'pending': False, 'held': True, 'url': self.host.closed[-1]['html_url']})
        self.assertEqual(self.host.review('b').status(), {'pending': False, 'held': False, 'url': None})
        self.publish('a', self.root / 'missing.patch')
        self.assertIsNone(self.host.pr)
        self.assertEqual(self.host.pushes, 1)

    def test_same_revision_refreshes_with_accepted_station_inputs(self):
        review = self.host.review('a', 'land-prices')
        path = 'data/published/land-station-context/current.json'
        review.publish(self.base, self.data_patch(path, '{"station": "old"}\n'))
        first = self.host.tip(review.ref)
        stale = self.host.review("different", "land-prices").status()
        self.assertTrue(stale["held"] and stale["changedDuringReview"])
        self.assertEqual(stale["url"], self.host.pr["html_url"])
        self.advance_main('data/raw/station-passengers/source-observation.json', '{}\n')
        self.assertTrue(review.status()['pending'])
        station_input = 'data/raw/station-passengers/manifest.json'
        self.advance_main(station_input, '{"station": "new"}\n')
        self.assertFalse(review.status()['pending'])
        review.publish(self.base, self.data_patch(path, '{"station": "new"}\n'))
        refreshed = self.host.tip(review.ref)
        self.assertEqual(git('show', '-s', '--format=%P', refreshed).decode().split(), [first, self.base])
        self.assertEqual(git('show', f'{refreshed}:{station_input}'), b'{"station": "new"}\n')
        self.assertEqual(git('show', f'{refreshed}:{path}'), b'{"station": "new"}\n')
        self.assertEqual(self.host.pr['body'], 'Review notes')
        self.assertEqual(self.host.pr['number'], 1)
        self.assertTrue(review.status()['pending'])

    def test_pending_detection_uses_trees_beyond_sparse_shallow_checkout(self):
        source = 'station-passengers'
        review = self.host.review('a', source)
        path = 'data/published/station-land-areas/current.json'
        # This isolated Git test submits only a derived index. The real storage
        # boundary (including observation-only patches) is tested separately.
        def derived_only(dataset, tree, paths, *_):
            self.assertEqual(dataset, source)
            self.assertEqual(list(paths), [path])
            return tree

        with patch("table_updates.finalize", side_effect=derived_only) as finalize:
            review.publish(self.base, self.data_patch(path, '{}\n'))
        finalize.assert_called_once()
        self.advance_main('README.md', 'unrelated\n')
        self.advance_main('scripts/extract_retail_rent.py', '# Unrelated builder\n')
        self.assertTrue(review.status()['pending'])
        self.advance_main('data/published/land-points/areas/27127.json', '{}\n')
        self.assertFalse(review.status()['pending'])

        checkout = self.root / 'sparse'
        remote_url = Path(self.host.remote).as_uri()
        git('--git-dir', self.host.remote, 'config', 'uploadpack.allowFilter', 'true')
        git('clone', '--depth=1', '--filter=blob:none', '--no-checkout', remote_url, str(checkout))
        previous = Path.cwd()
        os.chdir(checkout)
        try:
            git('sparse-checkout', 'set', 'scripts')
            git('checkout', 'main')
            self.assertEqual(git('rev-parse', '--is-shallow-repository'), b'true\n')
            self.assertFalse(Path('data').exists())
            self.assertFalse(review.status()['pending'])
            self.assertEqual(self.host.fetches, 1)
            self.assertFalse(review.status()['pending'])
            self.assertEqual(self.host.fetches, 1)
            self.assertFalse(Path('data').exists())
        finally:
            os.chdir(previous)

    def test_same_revision_refreshes_after_publisher_change(self):
        self.publish('a', self.patch('a'))
        review = self.host.review('a')
        self.advance_main('README.md', 'unrelated\n')
        self.assertTrue(review.status()['pending'])
        review.publish(self.base, self.root / 'missing.patch')
        self.assertEqual(self.host.pushes, 1)
        self.advance_main('scripts/publish_retail_rent.py', '# Changed builder\n')
        self.assertFalse(review.status()['pending'])
        self.publish('a', self.patch('regenerated'))
        refreshed = self.host.tip(review.ref)
        self.assertEqual(self.host.pushes, 2)
        self.assertEqual(git('show', f'{refreshed}:{self.data}/archive.zip'), b'\0regenerated')

    def test_same_revision_does_not_reuse_review_from_outdated_checkout(self):
        self.publish('a', self.patch('a'))
        review = self.host.review('a')
        self.host.base = '1' * 40
        with self.assertRaisesRegex(RetryableUpdateError, 'default branch advanced'):
            review.status()
        with self.assertRaisesRegex(RetryableUpdateError, 'default branch advanced'):
            self.publish('a', self.root / 'missing.patch')
        self.assertEqual(self.host.pushes, 1)

    def test_lost_creation_response_recovers_existing_review(self):
        self.host.lose_creation_response = True
        self.publish('a', self.patch('a'))
        self.assertEqual(self.host.pushes, 1)
        self.assertIn('Opened a pull request for review', self.out.getvalue())

    def test_reconciliation_failure_does_not_mask_creation_permission_error(self):
        self.host.fail_creation = True
        self.host.fail_open_pr = True
        with self.assertRaises(UpdateError) as outcome:
            self.host.review('a').create_pr(self.base)
        self.assertIs(type(outcome.exception), UpdateError)

    def test_merged_revision_can_be_proposed_again_if_it_becomes_due(self):
        candidate = self.patch('a')
        self.publish('a', candidate)
        self.host.closed.append({**self.host.pr, 'merged_at': '2026-12-09T00:00:00Z'})
        self.host.pr = None
        review = self.host.review('a')
        git('--git-dir', self.host.remote, 'update-ref', '-d', review.ref)
        self.assertEqual(review.status(), {'pending': False, 'held': False, 'url': None})
        self.publish('a', candidate)
        self.assertEqual(self.host.pr['number'], 2)

    def test_cross_source_changes_and_advanced_base_are_refused(self):
        with self.assertRaisesRegex(UpdateError, 'Unexpected path.*README'):
            self.publish('a', self.patch('a', unrelated=True))
        self.host.base = '1' * 40
        with self.assertRaisesRegex(RetryableUpdateError, 'default branch advanced'):
            self.publish('b', self.patch('b'))
        self.assertEqual(self.host.pushes, 0)

    def test_remote_git_distinguishes_transport_failures_and_branch_safeguards(self):
        review = Review('retail-rent', 'a')
        cases = [
            ("fatal: unable to access 'https://github.com/own/data.git/': The requested URL returned error: 503",
             RetryableUpdateError),
            ("fatal: unable to access 'https://github.com/own/data.git/': Could not resolve host: github.com",
             RetryableUpdateError),
            ("fatal: unable to access 'https://github.com/own/data.git/': The requested URL returned error: 403",
             UpdateError),
            (' ! [rejected] HEAD -> automation/retail-rent-review (stale info)', UpdateError),
            ('remote: error: GH013: Repository rule violations found', UpdateError),
        ]
        for detail, error_type in cases:
            with self.subTest(detail=detail), patch('source_update_pr.subprocess.run',
                    return_value=CompletedProcess([], 1, b'', detail.encode())):
                with self.assertRaises(UpdateError) as outcome:
                    review.remote_git('push', 'https://github.com/own/data.git')
                self.assertIs(type(outcome.exception), error_type)

    def test_cli_exit_codes_for_github_errors(self):
        cases = [
            ('gh: Service Unavailable (HTTP 503)', 75),
            ('gh: API rate limit exceeded for this installation. (HTTP 403)', 75),
            ('Get "https://api.github.com": context deadline exceeded (Client.Timeout exceeded while awaiting headers)',
             75),
            ('gh: Resource not accessible by integration (HTTP 403)', 1),
            ('gh: Validation Failed (HTTP 422)', 1),
            ('unexpected output', 1),
        ]
        args = ['source_update_pr.py', 'check', '--source', 'retail-rent', '--revision', 'a']
        for detail, code in cases:
            with self.subTest(detail=detail), patch.object(sys, 'argv', args), redirect_stderr(io.StringIO()):
                git_result = CompletedProcess([], 0, b'', b'')
                gh_result = CompletedProcess([], 1, b'', detail.encode())
                with patch('source_update_pr.subprocess.run', side_effect=[git_result, gh_result]):
                    with self.assertRaises(SystemExit) as outcome:
                        main()
                self.assertEqual(outcome.exception.code, code)

    def test_reviewer_commit_and_branch_race_are_preserved(self):
        self.publish('a', self.patch('a'))
        review = self.host.review('b')
        candidate = self.patch('b')
        reviewer = sha(git('commit-tree', 'HEAD^{tree}', '-p', self.host.tip(review.ref), '-m', 'Review edits'))

        def writer():
            git('push', self.host.remote, f'{reviewer}:{review.ref}')

        self.host.before_push = writer
        with self.assertRaisesRegex(UpdateError, 'stale info'):
            self.publish('b', candidate)
        self.assertEqual(self.host.tip(review.ref), reviewer)
        with self.assertRaisesRegex(UpdateError, 'edits outside the automation'):
            review.status()
        with self.assertRaisesRegex(UpdateError, 'edits outside the automation'):
            self.publish('b', candidate)
        self.assertEqual(self.host.pushes, 1)

    def test_legacy_pr_is_untouched(self):
        self.host.legacy = [{'html_url': 'https://example.invalid/legacy',
                             'head': {'ref': 'automation/retail-rent-123-1',
                                      'repo': {'full_name': 'own/data'}}}]
        with self.assertRaisesRegex(UpdateError, 'legacy retail-rent review'):
            self.host.review('a').status()
        with self.assertRaisesRegex(UpdateError, 'legacy retail-rent review'):
            self.publish('a', self.patch('a'))
        self.assertEqual(self.host.pushes, 0)


if __name__ == '__main__':
    unittest.main()
