"""Prepare private, source-pinned project reports. Assembly never publishes content."""

import argparse
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from .project_context import ProjectLedger, compact
from .project_geography import verify_location
from .project_local_context import add_context_tables
from .project_prose import GOALS, changes, plain, reading, relate
from .project_tables import JST, PROFILES, check_table, public_url, selected_tables
from .projects import ROOT, assemble, evidence_bytes, instant, pointer, private_location, write_private


KEY = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)*")


def fingerprint(value):
    data = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"), ensure_ascii=False)
    return sha256(data.encode("utf-8")).hexdigest()


def key(value):
    if not KEY.fullmatch(value):
        raise ValueError(f"Invalid reference {value!r}")
    return value


def _region(project, code, registry):
    areas = [a for a in project["regions"] if a["code"] == code]
    if (len(areas) != 1 or compact(areas[0]["name"]) not in
            {compact(registry["areaName"]), compact(registry["prefectureName"] + registry["areaName"])}):
        raise ValueError(f"Unconfirmed project area {code}")
    return areas[0]


def _identity(project, profile, registry, ledger_root, primary, as_of):
    """Pin a public record and a separately verified location, not an announcement date."""
    identity = profile["identity"]
    anchor = project["evidence"][identity["anchor"]]
    selector = anchor.get("record")
    if (anchor["kind"] != "observation" or not selector or not anchor["expect"]
            or anchor["collector"] != identity["collector"] or selector["value"] != identity["record"]
            or selector["key"] not in ("id", "noticeId", "storeName", "projectId", "caseId")
            or not identity["record"] or urlsplit(anchor["url"]).hostname != identity["host"]):
        raise ValueError("Use an exact observation, issuer host and project key")
    data = json.loads(evidence_bytes(anchor, ledger_root, primary, as_of))
    records = [r for r in pointer(data, selector["at"]) if r.get(selector["key"]) == selector["value"]]
    if len(records) != 1 or not any(
        records[0].get(field) == plain(identity["name"]) for field in ("title", "planName", "storeName", "name")
    ):
        raise ValueError("Official record and project name disagree")
    row = records[0]
    if "publisher" in data and data["publisher"] != identity["issuer"]:
        raise ValueError("Confirm the issuing body for this record")
    verify_location(project, profile, registry, data, row, ledger_root, primary, as_of)
    return {
        "issuer": plain(identity["issuer"]), "name": identity["name"],
        "anchor": key(identity["anchor"]), "record": str(identity["record"]),
        "collector": key(anchor["collector"]), "site": plain(identity["site"]),
    }


def verify_district(ledger, code, source, expected):
    """Reject namesakes and neighbours even when decision dates and districts overlap."""
    record = source.get("record", {})
    if (source["kind"] != "area" or source.get("dataset") != "urban-redevelopment" or source["area"] != code
            or record != {"at": "/rows", "key": "name", "value": plain(expected["name"])}):
        raise ValueError("District evidence must select the exact named district")
    area = ledger.area("urban-redevelopment", code)
    city = ledger.cities[code]
    hits = [r for r in area["rows"] if r["name"] == expected["name"]]
    if (len(hits) != 1 or code not in hits[0]["areaCodes"] or hits[0]["sourcePrefecture"] != city["prefectureName"]
            or compact(hits[0]["sourceCity"]) != compact(city["areaName"])
            or any(hits[0][field] != expected[field] for field in ("type", "initialDecision"))):
        raise ValueError("The exact district, municipality and survey identity must agree")
    return hits[0]


def _claims(project, as_of):
    claims = {}
    for raw in project["claims"]:
        cid = key(raw["id"])
        if cid in claims:
            raise ValueError(f"Duplicate claim {cid}")
        claim = {k: plain(raw[k]) for k in ("id", "kind", "role", "asOf", "text")}
        claim["evidence"] = list(dict.fromkeys(key(k) for k in raw["evidence"]))
        if "eventDate" in raw:
            day = date.fromisoformat(raw["eventDate"])
            if claim["kind"] in ("actual", "procedure") and day > as_of.astimezone(JST).date():
                raise ValueError("Use a plan or deadline for a future event, not a completed procedure")
            claim["eventDate"] = day.isoformat()
        if raw.get("publisher"):
            claim["publisher"] = plain(raw["publisher"])
        claim["state"] = "current"
        if "expiresAt" in raw:
            when = instant(raw["expiresAt"])
            claim["expiresAt"] = when.isoformat()
            if as_of >= when:
                claim["state"] = "expired"
        claims[cid] = claim
    return claims


def _sources(project):
    return {key(k): {"url": public_url(source["url"]), "locator": plain(source["locator"])}
            for k, source in project["evidence"].items()}


def project_facts(project, profile, ledger, root, primary, as_of):
    failed = [key for key, status in project["evidenceChecks"].items() if status["state"] != "pinned"]
    if failed:
        raise ValueError(f"Changed evidence in {project['id']}: {failed}")
    code, category = profile["areaCode"], profile["category"]
    registry = ledger.begin(code)
    region = _region(project, code, registry)
    identity = _identity(project, profile, registry, root, primary, as_of)
    if "district" in profile:
        district = profile["district"]
        verify_district(ledger, code, project["evidence"][district["source"]], district)
    claims = _claims(project, as_of)
    tables, gaps = selected_tables(ledger, code, category, profile["places"], primary, as_of)
    add_context_tables(ledger, code, profile.get("contextTables", []), tables, gaps, as_of,
                       economic_industries=profile.get("economicIndustries", ()))
    if "precedent" in profile:
        from .project_precedent import precedent_comparisons
        reference = profile["precedent"]
        opening = reference["opening"]
        event = claims[reference["claimId"]]
        if (event["role"] != "history" or event["kind"] != "actual"
                or opening["date"] != event["eventDate"] or opening["line"] not in event["text"]
                or any(station not in event["text"] for station in opening["stations"])):
            raise ValueError("Precedent must refer to a dated, completed event and identify its stations")
        additional = precedent_comparisons(ledger, opening)
        for table in additional:
            table.setdefault("credit", ledger.manifest("land-points")["credit"] + "。"
                             + ledger.manifest("station-directory")["credit"])
            check_table(table, as_of)
            table["claimId"] = event["id"]
            tables.append(table)
        if not additional:
            gaps.append("開業前後に同じ地点で比較できる過去事例の地価が不足しています。")
    item = {
        "id": key(project["id"]), "areaCode": code, "areaName": region["name"],
        "category": PROFILES[category][0], "title": plain(project["title"]),
        "scope": plain(profile["scope"]), "identity": identity,
        "sources": _sources(project), "timeline": list(claims.values()),
        "comparisons": tables, "limits": gaps,
        "unknown": [plain(x) for x in project["unknown"]], "watch": [plain(x) for x in project["watch"]],
    }
    # The file hash alone cannot distinguish two projects from the same list.
    # Bind the selectors and checked values in the private trace only.
    trace = {"evidence": {k: s["sha256"] for k, s in project["evidence"].items()},
             "citationDigest": fingerprint(project["evidence"]), "statistics": ledger.used}
    # The full release trace stays private. Distant edits to unused areas do not invalidate written copy.
    item["basis"] = fingerprint({"inputs": item, "evidence": trace["evidence"], "selection": profile})
    return item, trace


def prepare(spec, selection, root, primary, as_of):
    adopted = assemble(spec, root, primary, as_of)
    if set(selection) != {p["id"] for p in adopted["projects"]}:
        raise ValueError("Select a comparison profile for each project exactly once")
    ledger = ProjectLedger(root / "data/published")
    results, identifiers, trace = [], set(), {}
    for project in adopted["projects"]:
        pid = project["id"]
        report, audit = project_facts(project, selection[pid], ledger, root, primary, as_of)
        ident = report["identity"]
        pair = ident["collector"], ident["record"]
        if pair in identifiers:
            raise ValueError(f"Two reports share one official identity: {pid}")
        identifiers.add(pair)
        results.append(report)
        trace[pid] = audit
    return {"schemaVersion": 1, "visibility": "private_review", "asOf": as_of.isoformat(),
            "projects": results}, trace


def compose(facts, stories):
    """Freeze only rechecked editorial input. Never copy an unsolicited field into the reader."""
    reports = {p["id"]: p for p in facts["projects"]}
    if stories.keys() != reports.keys() or facts["visibility"] != "private_review":
        raise ValueError("A separate interpretation is required for every report")
    ready = []
    for pid, report in reports.items():
        story = stories[pid]
        try:
            if story["basis"] != report["basis"]:
                raise ValueError("Measurements or sources changed, recheck the interpretation")
            if set(story["decisions"]) != set(GOALS) or story["focus"] not in GOALS:
                raise ValueError("Supply four decision paths and a default")
            by_id = {c["id"]: c for c in report["timeline"]}
            stats = {t["id"]: t for t in report["comparisons"]}
            if len(stats) != len(report["comparisons"]):
                raise ValueError("Duplicate table id")
            lead = reading(story["lead"], by_id, stats, lead=True)
            decisions = {g: reading(story["decisions"][g], by_id, stats) for g in GOALS}
            if len({d["reading"] for d in decisions.values()}) != len(GOALS):
                raise ValueError("Distinct decisions need distinct readings")
            links = []
            for link in story.get("related", []):
                if link["basis"] != reports[link["id"]]["basis"] or any(x["id"] == link["id"] for x in links):
                    raise ValueError("Link must identify the exact, distinct other version")
                links.append(relate(report, link, reports))
            deadline = instant(story["reviewBy"])
            expired = deadline <= instant(facts["asOf"])
            ready.append({**report, "reviewBy": deadline.isoformat(),
                          "state": "needs_recheck" if expired else "review_only",
                          "focus": story["focus"], "lead": lead, "decisions": decisions,
                          "changes": changes(story["changes"], by_id), "related": links})
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"{pid}: {error}") from error
    return {**facts, "projects": ready}


def signatures(bundle):
    return {item["id"]: fingerprint({"asOf": bundle["asOf"], "project": item}) for item in bundle["projects"]}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, obj):
    write_private(path, json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def save_edition(out, facts, trace, stories=None):
    """Never mix a previous review with the sources of a failed regeneration."""
    if out.exists() or out.is_symlink():
        raise ValueError("Choose a new private edition directory")
    draft = compose(facts, stories) if stories is not None else None
    out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as temp:
        folder = Path(temp) / "edition"
        folder.mkdir(mode=0o700)
        save(folder / "facts.json", facts)
        save(folder / "trace.json", trace)
        if draft is not None:
            save(folder / "review.json", draft)
            save(folder / "fingerprints.json", {"asOf": draft["asOf"], "reports": signatures(draft)})
        folder.rename(out)
    if draft is not None:
        print("Private review SHA-256", fingerprint(draft))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, default=ROOT)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--stories", type=Path)
    parser.add_argument("--primary-root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--as-of", type=instant)
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    try:
        for p in (args.input, args.selection, args.stories, args.out):
            if p:
                private_location(p, args.ledger)
        if args.as_of and args.as_of > now:
            raise ValueError("A review date cannot be in the future")
        facts, trace = prepare(read(args.input), read(args.selection), args.ledger, args.primary_root, args.as_of or now)
        save_edition(args.out, facts, trace, read(args.stories) if args.stories else None)
    except (OSError, KeyError, AttributeError, IndexError, TypeError, ValueError) as error:
        parser.error(str(error))
    print("Prepared private comparisons for", len(facts["projects"]), "projects")


if __name__ == "__main__":
    main()
