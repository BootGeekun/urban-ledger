"""Report accepted collection data and open source review PRs as JSON."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit

from project_collection_schedule import timestamp
from project_history_review import PUBLISHED, SNAPSHOT
from project_sources import COLLECTOR_DOMAINS, PROJECT_SOURCES
from source_registry import FAMILY_SOURCES
from source_update_pr import SHA, SOURCE_PATHS


MAIN_REF = "refs/remotes/origin/main"
PROJECT_BRANCH = "automation/project-history-"
STATISTICS_BRANCHES = {f"automation/{source}-review": source for source in SOURCE_PATHS}
PERIOD = re.compile(r"[0-9]{4}(?:-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12][0-9]|3[01]))?)?")
GIT_ENV = {**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1"}


def git(*args, required=False):
    result = subprocess.run(["git", *args], env=GIT_ENV, capture_output=True, text=True)
    if not result.returncode:
        return result.stdout
    if required:
        raise ValueError(result.stderr.strip() or f"git {args[0]} failed")
    return None


def origin_repository():
    remote = git("remote", "get-url", "origin", required=True).strip()
    if "://" not in remote:
        remote = "ssh://" + remote.replace(":", "/", 1)
    url = urlsplit(remote)
    repository = url.path.strip("/").removesuffix(".git")
    if not url.hostname or not re.fullmatch(r"[\w.-]+/[\w.-]+", repository, re.ASCII):
        raise ValueError("Expected origin to identify a GitHub repository")
    return url.hostname, repository


def read_pulls(host, repository):
    response = subprocess.check_output([
        "gh", "api", "--hostname", host, "--method", "GET", "--paginate",
        f"repos/{repository}/pulls", "-f", "state=open", "-f", "base=main", "-F", "per_page=100",
        "--jq", ".[] | {number, state, created_at, head: (.head | {ref, sha, repo: (.repo | {full_name})}),"
        " base: (.base | {ref, repo: (.repo | {full_name})})} | @json",
    ], text=True, timeout=30)
    return [json.loads(line) for line in response.splitlines()]


def pull_source(branch):
    if branch in STATISTICS_BRANCHES:
        return STATISTICS_BRANCHES[branch]
    if re.fullmatch(r"automation/retail-rent-[0-9]+-[0-9]+", branch):
        return "retail-rent"
    source = branch.removeprefix(PROJECT_BRANCH)
    if source != branch and source in COLLECTOR_DOMAINS:
        return source
    return None


def read_json(commit, path):
    raw = git("show", f"{commit}:{path}")
    try:
        data = json.loads(raw) if raw is not None else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def source_version(commit, source):
    if source in FAMILY_SOURCES:
        # Family services are published together. The four survey clocks, however,
        # each track the accepted input revision and actual years, never plan years.
        record = read_json(commit, f"data/raw/{source}/manifest.json") or {}
        discovery = record.get("discovery")
        years = discovery.get("years") if isinstance(discovery, dict) else None
        version = record.get("revision")
        if (record.get("source") == source and record.get("schemaVersion") == 1
                and isinstance(version, str) and re.fullmatch(r"[0-9a-f]{64}", version)
                and isinstance(years, list) and years
                and all(type(year) is int and 1000 <= year <= 9999 for year in years)):
            return {"through": max(years), "version": version}
        return None

    if source in COLLECTOR_DOMAINS:
        directory = f"{PUBLISHED}/{source}/"
        paths = git("ls-tree", "--full-tree", "-r", "-z", "--name-only", commit, "--", directory)
        names = (path.removeprefix(directory) for path in (paths or "").split("\0"))
        name = max((name for name in names if SNAPSHOT.fullmatch(name)), default=None)
        if name and (data := read_json(commit, directory + name)) and data.get("source") == source:
            observed = data.get("observedAt")
            if isinstance(observed, str) and observed.replace(":", "-") == name.removesuffix(".json"):
                return {"latest_observation": observed}
        return None

    data = read_json(commit, f"data/published/{source}/current.json")
    if not data:
        return None
    if data.get("source")==source and data.get("schema")==1:
        from observatory.catalog import FEEDS
        from observatory.inputs import digest
        if source in FEEDS and PERIOD.fullmatch(str(data.get("through"))):
            from observatory.quality import status
            from release_calendar import JST
            return {"through":data["through"],"version":digest(data),
                    "observation":status(source,data,datetime.now(JST).date())}
    # The retail rent catalog identifies its series by survey item instead of dataset.
    if data.get("dataset") != source and not (source == "retail-rent" and data.get("itemCode") == "3001"):
        return None
    version = data.get("version")
    result = {}
    if isinstance(version, str) and re.fullmatch(r"[0-9a-f]{64}", version):
        result["version"] = version
    years = data.get("years")
    through = data.get("through", years[-1] if isinstance(years, list) and years else None)
    for key, value in (("through", through), ("as_of", data.get("asOf")), ("year", data.get("year"))):
        if PERIOD.fullmatch(str(value)):
            result[key] = value
    return result or None


def collection_status(main_sha, pulls, repository, now):
    if not isinstance(pulls, list):
        raise ValueError("Expected an array of GitHub REST pull requests")
    sources = {
        source: {"accepted": source_version(main_sha, source), "pending": []}
        for source in sorted(SOURCE_PATHS.keys() | COLLECTOR_DOMAINS.keys())
    }
    for pr in pulls:
        if pr["state"] != "open" or pr["base"]["ref"] != "main":
            continue
        if any((pr[side]["repo"] or {}).get("full_name", "").casefold() != repository.casefold()
               for side in ("head", "base")):
            continue
        source = pull_source(pr["head"]["ref"])
        if source is None:
            continue
        head = pr["head"]["sha"]
        number = pr["number"]
        if not SHA.fullmatch(head) or type(number) is not int or number < 1:
            raise ValueError("Invalid review pull request number or head SHA")
        age = max(0, (now - timestamp(pr["created_at"])).days)
        proposed = source_version(head, source) if git("cat-file", "-t", head) == "commit\n" else None
        sources[source]["pending"].append({
            "number": number, "age_days": age, "head_sha": head, "proposed": proposed,
        })
    for status in sources.values():
        status["pending"].sort(key=lambda item: item["number"])
    return sources


def project_status(sources):
    return {
        "source_count": len(PROJECT_SOURCES),
        "collector_count": len(COLLECTOR_DOMAINS),
        "sources": {
            domain: {
                "name": project.name,
                "collectors": list(project.collectors),
                "pending_pr_count": sum(len(sources[collector]["pending"]) for collector in project.collectors),
            }
            for domain, project in sorted(PROJECT_SOURCES.items())
        },
    }


def main():
    from collection_domains import PENDING_STATS
    from project_collection_schedule import PENDING_PROJECTS

    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Accepted data is read from the local main ref. PR versions require the exact head commit "
        "and referenced objects locally. Observations record changes rather than successful checks. "
        "This report covers Git and PR state only."
    ))
    parser.add_argument("--main-ref", default=MAIN_REF, help=f"accepted local ref (default {MAIN_REF})")
    parser.add_argument("--pulls-json", type=Path, help="read GitHub REST pull request metadata from a JSON file")
    parser.add_argument("--now", help="ISO 8601 time with timezone (default current UTC)")
    args = parser.parse_args()
    try:
        now = timestamp(args.now) if args.now else datetime.now(timezone.utc)
        host, repository = origin_repository()
        main_sha = git("rev-parse", "--verify", "--end-of-options", f"{args.main_ref}^{{commit}}", required=True).strip()
        pulls = (json.loads(args.pulls_json.read_text(encoding="utf-8")) if args.pulls_json
                 else read_pulls(host, repository))
        sources = collection_status(main_sha, pulls, repository, now)
        projects = project_status(sources)
    except (KeyError, OSError, subprocess.SubprocessError, TypeError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps({
        "repository": repository, "as_of": now.isoformat(),
        "accepted_main_ref": args.main_ref, "accepted_main_sha": main_sha,
        "pending_recurring_approval": sorted(PENDING_STATS | PENDING_PROJECTS),
        "worker_deployment": "unknown", "sources": sources, "projects": projects,
    }, indent=2))


if __name__ == "__main__":
    main()
