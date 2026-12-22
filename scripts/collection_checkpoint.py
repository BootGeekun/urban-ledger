"""Compact scheduler state. Cache eviction must not turn a monthly job into a weekly one.

Only a first-attempt reservation handoff on the default branch writes the archive.
The archive contains sanitized marker metadata, never fetched files or workflow logs.
"""

from datetime import datetime, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED, ZIP_STORED
from zlib import error as CompressionError

from collection_retry import Retry, SECONDS
from source_registry import SOURCES, timing_source


NAME = "source-clocks-v1"
FILE = "clocks.json"
# Allow 1,000 live targets including their pending stages. Keep the smaller
# transfer cap and enforce a separate bound before expanding the single member.
ZIP_LIMIT = 128 * 1024
JSON_LIMIT = 512 * 1024
MAX_PROBES = 3
READ_ERRORS = (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError,
               OverflowError, EOFError, RuntimeError, CompressionError)
STAT = re.compile(r"source-check-v1-([a-z0-9-]+?)-[0-9]+-[0-9]+-(initial|complete)-(.+)")
CLOCKS = {timing_source(key): key for key in SOURCES}
CLOCK_ID = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")


def clock_key(key, now, *, include_retired=False):
    from project_collection_schedule import BOOTSTRAP_PHASES, MARKER

    if not isinstance(key, str) or len(key) > 512:
        return None
    if m := STAT.fullmatch(key):
        source, stage, value = m.groups()
        if source not in CLOCKS and not (include_retired and CLOCK_ID.fullmatch(source)):
            return None
        if SECONDS.fullmatch(value) and int(value) <= now.timestamp():
            return "stat/" + source
        if stage == "initial" and (
            value == "retry" or Retry.decode(value, now.timestamp(), source=CLOCKS.get(source))
        ):
            return "stat/" + source
    elif m := MARKER.fullmatch(key):
        kind, source, value = m.groups()
        if (source in BOOTSTRAP_PHASES or (include_retired and CLOCK_ID.fullmatch(source))) and (
            (kind == "success" and value is None)
            or (
                kind == "retry" and (value == "reset" or (value and Retry.decode(value, now.timestamp())))
            )
        ):
            return "project/" + source
    return None


def compact(entries, ref, now, *, include_retired=False):
    from project_collection_schedule import timestamp

    selected = {}
    for row in entries:
        if row["ref"] != ref:
            continue
        created = timestamp(row["created_at"])
        ident = row["id"]
        name = clock_key(row["key"], now, include_retired=include_retired)
        if not name or created > now or type(ident) is not int or ident < 1:
            continue
        rank = created, ident
        if name not in selected or selected[name][0] < rank:
            selected[name] = rank, {k: row[k] for k in ("ref", "key", "created_at", "id")}
    return [selected[k][1] for k in sorted(selected)]


def api(endpoint):
    # At most one listing and three producer/archive pairs. Keep time for
    # the separate cache reads and reservation dispatch during an outage.
    return subprocess.check_output(
        ["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/{endpoint}"], timeout=6
    )


def possible_producer(artifact, ref):
    info = artifact.get("workflow_run") or {}
    if (
        artifact.get("name") != NAME
        or artifact.get("expired") is not False
        or "refs/heads/" + str(info.get("head_branch")) != ref
        or info.get("head_repository_id") != int(os.environ["GITHUB_REPOSITORY_ID"])
        or type(info.get("id")) is not int
        or type(artifact.get("id")) is not int
    ):
        return False
    return True


def trusted(artifact, ref):
    if not possible_producer(artifact, ref):
        return False
    info = artifact["workflow_run"]
    run = json.loads(api(f"runs/{info['id']}"))
    return (
        run.get("id") == info["id"]
        and run.get("head_sha") == info.get("head_sha")
        and run.get("head_branch") == info["head_branch"]
        and run.get("run_attempt") == 1
        and run.get("event") == "workflow_dispatch"
        and run.get("path") == ".github/workflows/check-data-updates.yml"
        and (run.get("actor") or {}).get("login") == "github-actions[bot]"
        and re.fullmatch(r"Scheduler [1-9][0-9]*/0m", run.get("display_title", "")) is not None
    )


def unpack(raw, digest, ref, now):
    if len(raw) > ZIP_LIMIT or digest != "sha256:" + sha256(raw).hexdigest():
        raise ValueError("Unexpected checkpoint size or digest")
    try:
        with ZipFile(BytesIO(raw)) as archive:
            if archive.namelist() != [FILE]:
                raise ValueError("Unexpected checkpoint archive")
            info = archive.getinfo(FILE)
            if (info.file_size > JSON_LIMIT or info.flag_bits & 1
                    or info.compress_type not in (ZIP_DEFLATED, ZIP_STORED)):
                raise ValueError("Unexpected checkpoint archive")
            payload = json.loads(archive.read(FILE))
    except BadZipFile as error:
        raise ValueError("Invalid checkpoint archive") from error
    if payload["version"] != 1 or payload["ref"] != ref or not isinstance(payload["clocks"], list):
        raise ValueError("Unexpected checkpoint format")
    # A retired collector must not invalidate every archive still mentioning it.
    # Validate the complete history before discarding well-formed retired IDs.
    rows = compact(payload["clocks"], ref, now, include_retired=True)
    if not rows or len(rows) != sum(row["ref"] == ref for row in payload["clocks"]):
        raise ValueError("Incomplete or ambiguous checkpoint clocks")
    return [row for row in rows if clock_key(row["key"], now)]


def incomplete(pages):
    """Only cache entries are authoritative when no backup could be verified."""
    return bool(isinstance(pages, list) and pages and isinstance(pages[-1], dict)
                and pages[-1].get("checkpoint_unavailable") is True)


@lru_cache(maxsize=2)
def previous(ref):
    from project_collection_schedule import timestamp

    now = datetime.now(timezone.utc)
    if os.getenv("COLLECTION_CLOCKS") != "v1":
        return [], None
    if ref != "refs/heads/" + os.environ["BASE_BRANCH"]:
        raise ValueError("Checkpoint reads are limited to the default branch")
    try:
        result = json.loads(api(f"artifacts?name={NAME}&per_page=20"))
        items = result["artifacts"]
        total = result["total_count"]
        if not isinstance(items, list) or type(total) is not int or total < len(items):
            raise ValueError("Invalid checkpoint listing")
        candidates = sorted((row for row in items if possible_producer(row, ref)),
                            key=lambda item: item["id"], reverse=True)
        failed = False
        for candidate in candidates[:MAX_PROBES]:
            if not trusted(candidate, ref):
                continue
            try:
                if not 0 < candidate["size_in_bytes"] <= ZIP_LIMIT:
                    raise ValueError("Unexpected checkpoint size")
                written = timestamp(candidate["created_at"])
                raw = api(f"artifacts/{candidate['id']}/zip")
                rows = unpack(raw, candidate["digest"], ref, now)
            except (OSError, subprocess.SubprocessError):
                # A temporary outage cannot justify publishing an older state
                # over an inaccessible, possibly longer Retry-After.
                raise
            except READ_ERRORS:
                failed = True
                continue
            if failed:
                # The first healthy handoff must replace the unreadable archive,
                # even when the recovered clocks themselves have not changed.
                print("::warning::Recovered an earlier verified source checkpoint.", file=sys.stderr)
                written = None
            return rows, written
        if not failed and total == len(items) and len(candidates) <= MAX_PROBES:
            return [], None
    except READ_ERRORS:
        pass
    # Cache this failure too. One invocation reads both source families.
    print("::warning::Cannot verify the source checkpoint. Deferring missing clocks.", file=sys.stderr)
    return None, None


def supplement(pages, ref, prefix):
    # Original timestamps win. A backup cannot refresh an old success or erase a newer retry.
    if os.getenv("COLLECTION_CLOCKS") != "v1":
        return pages
    snapshot, _ = previous(ref)
    if snapshot is None:
        live = compact((r for p in pages for r in p["actions_caches"]), ref, datetime.now(timezone.utc))
        return [{"actions_caches": live, "checkpoint_unavailable": True}]
    rows = [row for row in snapshot if row["key"].startswith(prefix)]
    return [*pages, {"actions_caches": rows}] if rows else pages


def restore(source, ref, path, *, recheck_cache=False):
    from project_collection_schedule import read_cache_pages, timestamp

    if os.getenv("COLLECTION_CLOCKS") != "v1" or (path.is_file() and not recheck_cache):
        return
    if recheck_cache:
        # A restore may have missed the newest key or returned an older one
        # after eviction. Reconcile both histories while holding the lock.
        pages = read_cache_pages(ref, prefix=f"source-check-v1-{timing_source(source)}-")
        rows = compact((r for p in pages for r in p["actions_caches"]), ref, datetime.now(timezone.utc))
        if not rows and incomplete(pages):
            raise ValueError("Source clock missing and checkpoint unavailable")
    else:
        rows, _ = previous(ref)
        if rows is None:
            raise ValueError("Source clock missing and checkpoint unavailable")
    for row in rows:
        if (m := STAT.fullmatch(row["key"])) and m[1] == timing_source(source):
            if path.is_file():
                # Actions may also have restored a key not yet visible in the
                # API. Do not roll an independently newer attempt backwards.
                value = path.read_bytes().rstrip(b"\n").decode("ascii", errors="replace")
                now = datetime.now(timezone.utc).timestamp()
                local = Retry.decode(value, now, source=source)
                last = max(item.last for item in local.stages()) if local else (
                    int(value) if SECONDS.fullmatch(value) else 0
                )
                if timestamp(row["created_at"]).timestamp() < last <= now:
                    return
            path.write_text(m[3] + "\n", encoding="ascii")
            return


def save():
    from project_collection_schedule import read_cache_pages

    ref = os.environ["GITHUB_REF"]
    old, written = previous(ref)
    if old is None:
        # Publishing a cache-only snapshot would erase evicted retry deadlines.
        return
    pages = read_cache_pages(ref, prefix="source-check-v1-") + read_cache_pages(ref)
    now = datetime.now(timezone.utc)
    clocks = compact((r for p in pages for r in p["actions_caches"]), ref, now)
    if not clocks or (clocks == old and written and now - written < timedelta(days=4)):
        return
    payload = json.dumps({"version": 1, "ref": ref, "clocks": clocks}, separators=(",", ":"))
    if len(payload) > JSON_LIMIT:
        raise ValueError("Checkpoint exceeds the archive budget")
    (Path(os.environ["RUNNER_TEMP"]) / FILE).write_text(payload, encoding="ascii")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="ascii") as out:
        print("save=true", file=out)


if __name__ == "__main__":
    if sys.argv[1:] == ["restore"]:
        restore(os.environ["SOURCE"], os.environ["GITHUB_REF"],
                Path(os.environ["RUNNER_TEMP"]) / "source-check-time", recheck_cache=True)
    elif len(sys.argv) == 1:
        save()
    else:
        sys.exit("Unknown checkpoint command")
