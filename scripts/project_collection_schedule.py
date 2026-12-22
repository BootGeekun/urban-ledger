"""Select project collectors by elapsed time since their last successful check."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess

from collection_checkpoint import incomplete, supplement
from collection_incident_issues import access_holds
from collection_domains import pending
from collection_retry import Retry
from project_sources import COLLECTOR_DOMAINS, PROJECT_SOURCES


PENDING_PROJECTS = pending(COLLECTOR_DOMAINS)
TICK = timedelta(hours=3)
EPOCH = datetime(1970, 1, 1, 0, 13, tzinfo=timezone.utc)
CHECK_INTERVAL = timedelta(days=6, hours=13)
# The persisted marker and matrix keys are collector IDs, including for shared domains.
COLLECTORS = tuple(target for source in PROJECT_SOURCES.values() for target in source.targets)
HISTORY_SOURCES = frozenset(target.id for target in COLLECTORS if target.history)
BOOTSTRAP_PHASES = {target.id: target.phase for target in COLLECTORS}
BOOTSTRAP_TICKS = max(BOOTSTRAP_PHASES.values()) + 1
DISCOVERY_SOURCES = BOOTSTRAP_PHASES.keys() - HISTORY_SOURCES
FAMILIES = {"all": BOOTSTRAP_PHASES.keys(), "discovery": DISCOVERY_SOURCES, "history": HISTORY_SOURCES}
MARKER_PREFIX = "project-collection-"
MARKER = re.compile(rf"{MARKER_PREFIX}(success|retry)-v1-([a-z0-9-]+?)-[0-9]+-[0-9]+(?:-(r2-.+|reset))?")
CACHE_PAGE_SIZE = 100
MATRIX_LIMIT = 256


def check_matrix_size(parser, sources):
    if len(sources) > MATRIX_LIMIT:
        parser.error(
            f"選択した{len(sources)}件が GitHub Actions のジョブマトリックスの上限{MATRIX_LIMIT}件を超えました。"
            "source に収集対象IDを1つ指定してください。定期収集の復旧には "
            "Check public data sources で source=all と recover=true を指定してください。"
        )


def selected_sources(family, source):
    selected = FAMILIES[family]
    if source is None:
        return sorted(selected)
    if source not in selected:
        raise ValueError(f"Unknown {family} source: {source!r}")
    return [source]


def plan_summary(collectors, mode):
    """Group the human-readable plan only. The job matrix stays flat."""
    selected = set(collectors)
    domains = {COLLECTOR_DOMAINS[collector] for collector in selected}
    lines = [
        f"## 開発計画の収集予定（{mode}）",
        "",
        f"今回 **{len(domains)}出典・{len(selected)}収集対象**"
        f"　登録全体 {len(PROJECT_SOURCES)}出典・{len(COLLECTOR_DOMAINS)}収集対象",
        "",
    ]
    if selected:
        lines.extend(["| 出典 | ドメイン | 今回の収集対象ID |", "|---|---|---|"])
        for domain in sorted(domains):
            source = PROJECT_SOURCES[domain]
            ids = "、".join(f"`{key}`" for key in source.collectors if key in selected)
            lines.append(f"| {source.name} | `{domain}` | {ids} |")
    return "\n".join(lines) + "\n"


def timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("Timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def cache_history(pages, expected_ref, now):
    """A retry deadline supersedes the previous success without becoming one."""
    if not isinstance(pages, list):
        raise ValueError("Expected an array of GitHub Actions cache pages")
    successes = {}
    updated = {}
    attempted = set()
    start = EPOCH + ((now - EPOCH) // TICK) * TICK
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("actions_caches"), list):
            raise ValueError("Invalid GitHub Actions cache page")
        for entry in page["actions_caches"]:
            match = MARKER.fullmatch(entry["key"])
            if entry["ref"] != expected_ref or not match:
                continue
            outcome, source, state = match.groups()
            if source not in BOOTSTRAP_PHASES:
                continue
            created = timestamp(entry["created_at"])
            if created > now:
                continue
            if created >= start:
                attempted.add(source)
            successes.setdefault(source, None)
            retry = Retry.decode(state, now.timestamp()) if state else None
            if outcome == "retry" and not retry and state != "reset":
                # Legacy retry markers never cancelled a recent manual success.
                continue
            order = created, entry.get("id", 0)
            if source not in updated or updated[source] < order:
                updated[source] = order
                successes[source] = (retry if outcome == "retry" else created)
    return successes, attempted


def bootstrap_phase(successes, now, attempted, blocked):
    """Reuse an otherwise empty window for the nearest missed group of new sources."""
    tick = (now - EPOCH) // TICK
    start = EPOCH + tick * TICK
    # Consider the whole roster even when rechecking one source under its lock.
    # Do not start another group in the fallback run even if all first attempts failed.
    pending = {
        phase for source, phase in BOOTSTRAP_PHASES.items()
        if source not in blocked and (source not in successes or source in attempted
                                     or (isinstance(successes[source], datetime) and successes[source] >= start))
    }
    return min(pending, key=lambda phase: (tick - phase) % BOOTSTRAP_TICKS, default=None)


def deadlines(sources, successes, now, attempted=(), *, blocked=()):
    """Only include the eligible bootstrap group. Other groups wait for a new window."""
    phase = bootstrap_phase(successes, now, attempted, blocked)
    result = {}
    for source in sources:
        if source in blocked or (source not in successes and BOOTSTRAP_PHASES[source] != phase):
            continue
        last = successes.get(source)
        if isinstance(last, Retry):
            result[source] = last.deadline
        else:
            result[source] = last + CHECK_INTERVAL if last else now
    return result


def due_sources(sources, successes, now, attempted=(), *, blocked=()):
    return [key for key, due in deadlines(sources, successes, now, attempted, blocked=blocked).items() if due <= now]


def read_cache_pages(expected_ref, *, prefix=MARKER_PREFIX, timeout=30):
    repo = os.environ["GITHUB_REPOSITORY"]
    response = subprocess.check_output([
        "gh", "api", "--method", "GET", "--paginate", f"/repos/{repo}/actions/caches",
        "--jq", "{total_count, actions_caches} | @json",
        "-f", f"ref={expected_ref}", "-f", f"key={prefix}",
        "-f", "sort=created_at", "-f", "direction=desc", "-F", f"per_page={CACHE_PAGE_SIZE}",
    ], timeout=timeout)
    pages = [json.loads(line) for line in response.splitlines()]
    if not pages:
        raise ValueError("Missing GitHub Actions cache pages")
    total = None
    seen = set()
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("actions_caches"), list):
            raise ValueError("Invalid GitHub Actions cache page")
        count = page.get("total_count")
        if type(count) is not int or count < 0 or (total is not None and count != total):
            raise ValueError("Inconsistent GitHub Actions cache count")
        total = count
        entries = page["actions_caches"]
        if len(entries) != min(CACHE_PAGE_SIZE, total - len(seen)) or (not entries and len(pages) != 1):
            raise ValueError("Incomplete GitHub Actions cache pages")
        for entry in entries:
            cache_id = entry.get("id") if isinstance(entry, dict) else None
            if type(cache_id) is not int or cache_id <= 0 or cache_id in seen:
                raise ValueError("Invalid or repeated GitHub Actions cache ID")
            seen.add(cache_id)
    if len(seen) != total:
        raise ValueError("Incomplete GitHub Actions cache pages")
    return supplement(pages, expected_ref, prefix)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=("due", "force"))
    parser.add_argument("--family", required=True, choices=FAMILIES)
    parser.add_argument("--source", help="Select a single collector ID")
    parser.add_argument("--matrix", action="store_true", help="Check the Actions matrix limit after selection")
    parser.add_argument("--candidates", help="Limit the due check to a frozen JSON list of collector IDs")
    parser.add_argument("--summary", type=Path, help="Append the plan grouped by source domain")
    parser.add_argument("--cache-pages", type=Path)
    parser.add_argument("--state-file", type=Path, help="Local prior state for one locked collector")
    parser.add_argument("--now", help="ISO 8601 time with timezone (defaults to current UTC)")
    parser.add_argument("--ref", default=os.environ.get("GITHUB_REF"),
                        help="Default branch ref whose cache markers count (defaults to GITHUB_REF)")
    args = parser.parse_args()
    try:
        sources = selected_sources(args.family, args.source)
        if args.candidates is not None:
            candidates = json.loads(args.candidates)
            if args.mode != "due" or not isinstance(candidates, list) or not set(candidates) <= set(sources):
                raise ValueError("Invalid scheduled collector selection")
            sources = [key for key in sources if key in candidates]
        if args.source in PENDING_PROJECTS:
            raise ValueError("Publisher awaits approval for Actions collection")
        sources = [key for key in sources if key not in PENDING_PROJECTS]
        if args.state_file and not args.source:
            raise ValueError("Only a single collector may restore retry state")
        if args.mode == "due" or args.state_file:
            if not (args.ref or "").startswith("refs/heads/"):
                raise ValueError("A default branch ref is required to read cache pages")
            now = timestamp(args.now) if args.now else datetime.now(timezone.utc)
            if args.cache_pages:
                pages = json.loads(args.cache_pages.read_text(encoding="utf-8"))
            else:
                pages = read_cache_pages(args.ref)
            successes, attempted = cache_history(pages, args.ref, now)
            if incomplete(pages):
                if args.state_file and args.source not in successes:
                    raise ValueError("Project clock missing and checkpoint unavailable")
                sources = [source for source in sources if source in successes]
            if args.state_file:
                last = successes.get(args.source)
                if isinstance(last, Retry):
                    args.state_file.write_text(last.encode(), encoding="ascii")
                elif last:
                    args.state_file.write_text(str(int(last.timestamp())), encoding="ascii")
                else:
                    args.state_file.unlink(missing_ok=True)
            if args.mode == "due" and sources:
                # Include holds outside the frozen set in the phase calculation,
                # but never schedule a replacement outside that set.
                blocked = PENDING_PROJECTS | access_holds()
                sources = due_sources(sources, successes, now, attempted, blocked=blocked)
        if args.matrix:
            check_matrix_size(parser, sources)
        if args.summary:
            with args.summary.open("a", encoding="utf-8") as summary:
                summary.write(plan_summary(sources, args.mode))
    except (KeyError, OSError, subprocess.SubprocessError, TypeError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(sources))


if __name__ == "__main__":
    main()
