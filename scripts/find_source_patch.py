"""Find a reusable source patch uploaded by a trusted workflow run."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import subprocess

from source_registry import ANNUAL_PROPERTY, FAMILY_SOURCES, LIFULL, REGIONAL_REINS, REINS_REPORTS, SALE_OFFERS


PRODUCERS = {
    **{source: {'.github/workflows/check-data-updates.yml'}
       for source in (*ANNUAL_PROPERTY, *FAMILY_SOURCES, LIFULL, *REGIONAL_REINS, *REINS_REPORTS, *SALE_OFFERS)},
    'reins-monthly': {'.github/workflows/check-data-updates.yml'},
    'reins-activity': {'.github/workflows/check-data-updates.yml'},
    'existing-home-sales-volume': {'.github/workflows/check-data-updates.yml'},
    'condo-transactions': {'.github/workflows/check-data-updates.yml'},
    'land-transaction-counts': {'.github/workflows/check-data-updates.yml'},
    'housing-starts': {'.github/workflows/check-data-updates.yml'},
    'land-prices': {'.github/workflows/check-data-updates.yml'},
    'prefecture-land-price-survey': {'.github/workflows/check-data-updates.yml'},
    'station-passengers': {'.github/workflows/check-data-updates.yml'},
    'resident-registry': {'.github/workflows/check-data-updates.yml'},
    'residential-condo-price-index': {'.github/workflows/check-data-updates.yml'},
    'resident-ages': {'.github/workflows/check-data-updates.yml'},
    'census-small-areas': {'.github/workflows/check-census-small-areas.yml'},
    'retail-rent': {
        '.github/workflows/check-data-updates.yml',
        '.github/workflows/update-retail-rent.yml',
    },
}


class LookupError(Exception):
    pass


def artifact_name(source, revision, base):
    if source not in PRODUCERS:
        raise LookupError('Invalid source')
    if not re.fullmatch(r'[a-zA-Z0-9._:+-]{1,160}', revision):
        raise LookupError('Invalid source revision')
    if not re.fullmatch(r'[0-9a-f]{40}', base):
        raise LookupError('Invalid base commit')
    digest = hashlib.sha256(revision.encode()).hexdigest()
    return f'source-patch-v1-{source}-{base}-{digest}'


def github_api(endpoint, *fields, paginate=False):
    command = ['gh', 'api', '--method', 'GET']
    if paginate:
        command.append('--paginate')
    command.append(endpoint)
    for field in fields:
        command.extend(('-f', field))
    try:
        response = subprocess.run(
            command, check=True, capture_output=True, stdin=subprocess.DEVNULL,
            text=True,
        )
        if not paginate:
            return json.loads(response.stdout)
        # gh writes each REST page as a separate JSON value.
        pages = []
        decoder = json.JSONDecoder()
        remaining = response.stdout.lstrip()
        while remaining:
            page, end = decoder.raw_decode(remaining)
            pages.append(page)
            remaining = remaining[end:].lstrip()
        if not pages:
            raise ValueError('Missing paginated response')
        return pages
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise LookupError('GitHub API request failed during source patch lookup') from error


def valid_id(value):
    return type(value) is int and value > 0


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except (AttributeError, TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else None


def unexpired(artifact, now):
    expires = timestamp(artifact.get('expires_at'))
    return artifact.get('expired') is False and expires is not None and expires > now


def producing_run_matches(run, run_id, repo_id, branch, base, paths):
    return (
        run.get('id') == run_id
        and (run.get('repository') or {}).get('id') == repo_id
        and (run.get('head_repository') or {}).get('id') == repo_id
        and run.get('head_branch') == branch
        and run.get('head_sha') == base
        and run.get('event') in {'schedule', 'workflow_dispatch'}
        and run.get('path') in paths
    )


def find_source_patch(source, revision, base, repository):
    name = artifact_name(source, revision, base)
    result = {'name': name, 'run_id': None, 'artifact_id': None}
    if not re.fullmatch(r'[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+', repository):
        raise LookupError('Invalid GITHUB_REPOSITORY')
    endpoint = f'repos/{repository}'
    repo = github_api(endpoint)
    repo_id, branch = repo.get('id'), repo.get('default_branch')
    if not valid_id(repo_id) or not isinstance(branch, str) or not branch:
        raise LookupError('GitHub API did not return repository identity and default branch')

    pages = github_api(f'{endpoint}/actions/artifacts', f'name={name}', 'per_page=100',
                       paginate=True)
    if not isinstance(pages, list) or any(
        not isinstance(page, dict) or not isinstance(page.get('artifacts'), list)
        for page in pages
    ):
        raise LookupError('GitHub API did not return artifact listings')

    candidates = []
    now = datetime.now(timezone.utc)
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    for page in pages:
        for artifact in page['artifacts']:
            run = artifact.get('workflow_run') or {}
            artifact_id, run_id = artifact.get('id'), run.get('id')
            if (
                artifact.get('name') == name
                and valid_id(artifact_id)
                and valid_id(run_id)
                and unexpired(artifact, now)
                and run.get('repository_id') == repo_id
                and run.get('head_repository_id') == repo_id
                and run.get('head_sha') == base
                and run.get('head_branch') == branch
            ):
                created = timestamp(artifact.get('created_at')) or oldest
                candidates.append((created, artifact_id, run_id))

    checked_runs = set()
    for _, artifact_id, run_id in sorted(candidates, reverse=True):
        if run_id in checked_runs:
            continue
        checked_runs.add(run_id)
        run = github_api(f'{endpoint}/actions/runs/{run_id}')
        if producing_run_matches(run, run_id, repo_id, branch, base, PRODUCERS[source]):
            return {'name': name, 'run_id': run_id, 'artifact_id': artifact_id}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, choices=PRODUCERS)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--base', required=True)
    args = parser.parse_args()
    try:
        result = find_source_patch(args.source, args.revision, args.base,
                                   os.environ.get('GITHUB_REPOSITORY', ''))
    except LookupError as error:
        parser.exit(1, f'{error}\n')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
