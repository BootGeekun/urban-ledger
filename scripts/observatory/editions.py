"""Make a reviewable, immutable observation history, separate from checks that found no change."""

from datetime import date, datetime, timezone
from importlib import import_module
import json
from pathlib import Path
import re

from .catalog import ARCHIVED_SCOPES, FEEDS
from .views import parts
from .contracts import check_fact, check_coverage
from .government import workbook_listing
from .inputs import Reader, allowed, digest, download, raw_json, require


HASH = re.compile("[a-f0-9]{64}")
MAX_FACTS = 4 * 1024**2


def roots(code):
    require(code in FEEDS, "Unknown observation feed")
    return Path("data/raw", code), Path("data/published", code)


def manifest(root, code):
    raw, public = roots(code)
    path = root / raw / "manifest.json"
    if not path.is_file():
        require(not (root / public / "current.json").exists(), "Orphan published observations")
        return None
    return json.loads(path.read_bytes())


def period(value):
    require(
        isinstance(value, str) and re.fullmatch(r"20\d\d(?:-\d\d(?:-\d\d)?)?", value), "Unexpected period"
    )
    return date.fromisoformat((value + "-01-01")[:10])


def validate(code, payload, *, archived_revision=None):
    feed = FEEDS[code]
    require(
        set(payload)
        == {"source", "schema", "title", "scope", "license", "kind", "through", "rows", "index"}
        and payload["source"] == code
        and payload["schema"] == 1
        and payload["title"] == feed.title
        and payload["index"] == feed.index
        and payload["scope"] == ARCHIVED_SCOPES.get((code, archived_revision), feed.scope)
        and payload["license"] == feed.license
        and payload["kind"] == feed.kind,
        "Wrong observation source, meaning or terms",
    )
    through = period(payload["through"])
    rows = payload["rows"]
    require(
        isinstance(rows, list) and 0 < len(rows) <= 30000 and len(raw_json(rows)) <= MAX_FACTS,
        "Missing or oversized facts",
    )
    keys = []
    for row in rows:
        require(
            isinstance(row, dict)
            and period(row["period"]) <= through
            and isinstance(row["key"], str)
            and 0 < len(row["key"]) <= 220
            and re.fullmatch(r"\d{5}|publisher|corridor", row["area"]),
            "Invalid observation identity",
        )
        if "url" in row:
            require(allowed(row["url"], feed.roots), "Unapproved external link")
        check_fact(code, feed.kind, row)
        keys.append((row["area"], row["period"], row["key"]))
    require(
        max(period(r["period"]) for r in rows) == through,
        "Reference period is not a recorded observation",
    )
    check_coverage(code, rows)
    require(keys == sorted(set(keys)), "Duplicated or unsorted facts")


def revision_id(code, base, identity, listing):
    if FEEDS[code].uses_legacy_xls:
        require(listing and HASH.fullmatch(listing), "Missing workbook catalogue proof")
        return digest([base, code, listing])
    return digest([base, identity, listing])


def compute(code, before, fetch=download, *, pace=False, planning=False):
    feed = FEEDS[code]
    read = Reader(feed.roots, fetch)
    read.previous_listing = before.get("listing") if before else None
    read.pace = pace
    read.feed_code = code
    read.planning = planning
    module, function = feed.adapter.split(".")
    through, rows = getattr(import_module("observatory." + module), function)(read, feed.index)
    previous = before["current"] if before else None
    if rows is None:
        if planning and feed.uses_legacy_xls and read.previous_listing != read.listing:
            require(
                not before or period(through) >= period(before["through"]), "Regressed planning inventory"
            )
            return {
                "source": code,
                "revision": revision_id(code, previous, None, read.listing),
                "changed": True,
                "base": previous,
            }, None
        require(
            previous and read.previous_listing == read.listing and before["through"] == through,
            "Missing reference evidence",
        )
        return {"source": code, "revision": previous, "changed": False}, None
    rows.sort(key=lambda row: (row["area"], row["period"], row["key"]))
    if feed.kind == "discovery" and rows:
        # Ignore unrelated announcements. Count a revised notice even when the URL stays put.
        through = max(r["period"] for r in rows)
    payload = {
        "source": code,
        "schema": 1,
        "title": feed.title,
        "scope": feed.scope,
        "index": feed.index,
        "kind": feed.kind,
        "license": feed.license,
        "through": through,
        "rows": rows,
    }
    validate(code, payload)
    identity = digest(payload)
    listing = workbook_listing(code, read.sources.values())
    prior_listing = read.previous_listing
    if listing is not None:
        # Earlier editions recorded the same input identities without a listing digest.
        # Derive it in memory so an identical source does not create a migration-only PR.
        if before:
            prior_listing = workbook_listing(code, before["history"][previous]["inputs"])
            require(read.previous_listing in (None, prior_listing), "Prior workbook evidence changed")
    else:
        listing = getattr(read, "listing", None)
    different = not before or before["factsSha256"] != identity or prior_listing != listing
    if not different:
        return {"source": code, "revision": previous, "changed": False}, None
    if before:
        require(period(through) >= period(before["through"]), "Regressed reference date. Hold for review")
        if (
            feed.kind != "discovery"
            and code not in ("osaka-retail-filings", "sakai-store-filings")
            and not (code == "kobe-arrivals" and through[:4] > before["through"][:4])
        ):
            require(
                len(rows) * 4 >= before["count"] * 3, "A quarter of the previous coverage disappeared"
            )
    proof = {
        "facts": payload,
        "inputs": list(read.sources.values()),
        "listing": listing,
    }
    # Volatile HTML (menus, banners, page timestamps) must not churn the PR digest.
    revision = revision_id(code, previous, identity, proof["listing"])
    return {"source": code, "revision": revision, "changed": True, "base": previous}, proof


def files(code, before, plan, proof, stamp):
    raw, public = roots(code)
    require(
        plan["changed"]
        and plan["source"] == code
        and plan["base"] == (before["current"] if before else None),
        "Observation base changed",
    )
    facts = proof["facts"]
    validate(code, facts)
    fingerprint = digest(facts)
    books = workbook_listing(code, proof["inputs"])
    require(books is None or books == proof["listing"], "Workbook evidence changed after review")
    revision = revision_id(code, plan["base"], fingerprint, proof["listing"])
    require(plan["revision"] == revision, "Reviewed observation revision changed")
    entry = {
        "revision": revision,
        "previous": plan["base"],
        "capturedAt": stamp,
        "factsSha256": fingerprint,
        "through": facts["through"],
        "count": len(facts["rows"]),
        "listing": proof["listing"],
        "inputs": proof["inputs"],
    }
    state = {
        "source": code,
        "schema": 1,
        "current": revision,
        "through": facts["through"],
        "count": entry["count"],
        "factsSha256": fingerprint,
        "listing": proof["listing"],
    }
    records = dict(before["history"]) if before and FEEDS[code].archive else {}
    records[revision] = entry
    state["history"] = records
    encoded = raw_json(facts)
    result = {raw / "manifest.json": raw_json(state), public / "current.json": encoded}
    result.update({public / name: blob for name, blob in parts(facts).items()})
    if FEEDS[code].archive:
        result[raw / "objects" / (revision + ".json")] = encoded
    return result


def verify(root, code):
    raw, public = roots(code)
    state = manifest(root, code)
    require(
        state
        and state["source"] == code
        and state["schema"] == 1
        and set(state)
        == {"source", "schema", "current", "through", "count", "factsSha256", "listing", "history"}
        and (root / raw / "manifest.json").read_bytes() == raw_json(state),
        "Expected retained observations",
    )
    history = state["history"]
    current = state["current"]
    require(isinstance(history, dict) and current in history, "Missing observation lineage")
    seen, expected = set(), {"manifest.json"}
    active = (root / public / "current.json").read_bytes()
    expected_public = {"current.json"}
    require(
        not any(
            p.is_symlink() for folder in (root / raw, root / public) for p in [folder, *folder.rglob("*")]
        ),
        "Observation contents cannot be symlinks",
    )
    feed = FEEDS[code]
    child = None
    while current:
        require(HASH.fullmatch(current) and current not in seen and current in history, "Broken lineage")
        seen.add(current)
        entry = history[current]
        require(
            set(entry)
            == {
                "revision",
                "previous",
                "capturedAt",
                "factsSha256",
                "through",
                "count",
                "listing",
                "inputs",
            }
            and (entry["previous"] is None or HASH.fullmatch(entry["previous"]))
            and (entry["listing"] is None or HASH.fullmatch(entry["listing"]))
            and isinstance(entry["inputs"], list)
            and 0 < len(entry["inputs"]) <= 55
            and len({s["url"] for s in entry["inputs"]}) == len(entry["inputs"])
            and sum(s["bytes"] for s in entry["inputs"]) <= 128 * 1024**2,
            "Invalid observation history or evidence",
        )
        when = datetime.fromisoformat(entry["capturedAt"])
        require(when.utcoffset() is not None and (not child or child >= when), "Invalid observation date")
        child = when
        require(
            entry["revision"] == current
            and entry["inputs"]
            and all(
                set(s) == {"url", "bytes", "sha256"}
                and allowed(s["url"], feed.roots)
                and HASH.fullmatch(s["sha256"])
                and type(s["bytes"]) is int
                and 0
                < s["bytes"]
                <= (
                    86
                    if code == "police-injury-crashes"
                    and re.fullmatch(
                        re.escape(feed.index.removesuffix("index_opendata.html"))
                        + r"(20[0-9]{2})/honhyo_\1.csv",
                        s["url"],
                    )
                    else 32
                )
                * 1024**2
                for s in entry["inputs"]
            ),
            "Unexpected evidence",
        )
        require(
            revision_id(code, entry["previous"], entry["factsSha256"], entry["listing"]) == current,
            "Observation revision no longer matches facts",
        )
        books = workbook_listing(code, entry["inputs"])
        require(books is None or entry["listing"] in (None, books), "Inconsistent workbook evidence")
        if feed.archive:
            path = "objects/" + current + ".json"
            expected.add(path)
            content = (root / raw / path).read_bytes()
        else:
            content = active
        payload = json.loads(content)
        validate(code, payload, archived_revision=current if current != state["current"] else None)
        require(
            content == raw_json(payload)
            and digest(payload) == entry["factsSha256"]
            and entry["count"] == len(payload["rows"])
            and entry["through"] == payload["through"],
            "Observation content does not match its record",
        )
        if feed.kind == "archive-check":
            from .retained import validate_evidence

            validate_evidence(code, payload["rows"], entry["inputs"])
        if current == state["current"]:
            for file, value in parts(payload).items():
                expected_public.add(file)
                require((root / public / file).read_bytes() == value, "Unexpected area query payload")
            require(
                active == content
                and all(state[k] == entry[k] for k in ("through", "count", "listing", "factsSha256")),
                "Current view and recorded edition diverged",
            )
        current = entry["previous"] if feed.archive else None
    require(
        set(history) == seen
        and {p.relative_to(root / raw).as_posix() for p in (root / raw).rglob("*") if p.is_file()}
        == expected,
        "Orphan or missing observation edition",
    )
    require(
        {p.relative_to(root / public).as_posix() for p in (root / public).rglob("*") if p.is_file()}
        == expected_public,
        "Unexpected public observation path",
    )
    return state


def save(stage, updates):
    for path, content in updates.items():
        target = stage / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if "objects" in path.parts:
            require(not target.exists(), "Historical observation is immutable")
        target.write_bytes(content)
    return tuple(updates)


def now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()
