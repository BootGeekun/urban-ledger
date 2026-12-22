"""Build a private, source-traceable view. No inherited locations, completion or approval."""
from collections import Counter, defaultdict

from insights.inputs import digest
from .graph import PART, resolve_graph
from .matching import POLICY, make_cases
from .review import review
from .spatial import check_sections


KIND = "project_identity_review"


def _bundles(edges, groups):
    # Only documented overlaps enter the count. A single unrelated observation
    # is not proof that a project exists separately, or that it is active.
    nodes, owner = {}, {}
    for group in groups:
        nodes[group["id"]] = {**group, "parts": []}
        for key in group["members"]:
            owner[key] = group["id"]
    parents = {}
    for edge in edges:
        if edge["relation"] not in PART:
            continue
        child, parent = edge["left"], edge["right"]
        if edge["relation"] == "right_part_of_left":
            child, parent = parent, child
        for key in (child, parent):
            if key not in owner:
                ref = "record-" + digest(key)[:24]
                nodes[ref] = {"id": ref, "members": [key], "parts": []}
                owner[key] = ref
        parents[owner[child]] = owner[parent]
    for child, parent in sorted(parents.items()):
        nodes[parent]["parts"].append(child)
    roots = sorted(nodes.keys() - parents.keys())
    return nodes, roots, owner


def _area_index(records, roots, owner, locations):
    areas = defaultdict(lambda: defaultdict(set))
    for key, row in records.items():
        for link in locations[key]:
            for code in (link["areaCode"], link.get("townId")):
                if not code:
                    continue
                if link["relation"] == "endpoint":
                    areas[code]["endpointRecords"].add(key)
                else:
                    areas[code]["locationRecords"].add(key)
                    if owner.get(key) in roots:
                        areas[code]["rootsWithDirectLocation"].add(owner[key])
            if parent := link.get("parentTownId"):
                kind = "childEndpointRecords" if link["relation"] == "endpoint" else "childLocationRecords"
                areas[parent][kind].add(key)
                if kind == "childLocationRecords" and owner.get(key) in roots:
                    areas[parent]["rootsWithChildLocation"].add(owner[key])
        if row["kind"] == "route":
            for code in row["coverage"]:
                areas[code]["routeScopeRecords"].add(key)
    # Several roles may be true simultaneously. Give readers the union for
    # site counts, excluding terminals and coverage-only mentions.
    for matches in areas.values():
        sites = matches.get("locationRecords", set()) | matches.get("childLocationRecords", set())
        if sites:
            matches["locatedRoots"] = matches.get("rootsWithDirectLocation", set()) | matches.get("rootsWithChildLocation", set())
            matches["siteRecords"] = sites
    return {code: {k: sorted(v) for k, v in matches.items()} for code, matches in sorted(areas.items())}


def evidence(row, source):
    """Compatible with insights.projects.check_evidence for a private editorial case."""
    result = {"kind": "observation", "collector": row["source"], "observedAt": source["observedAt"],
              "sha256": source["sha256"], "url": source["url"], "locator": row["key"]}
    if row["pointer"].startswith("/projects/"):
        result["record"] = {"at": "/projects", "key": "id", "value": row["recordId"]}
        result["expect"] = {"/title": row["title"], "/listed": True}
        result["expect"].update({"/" + name.replace(".", "/"): value for name, value in row["fields"].items()})
    elif row["kind"] == "route":
        result["expect"] = {"/project": row["title"]}
    else:
        result["expect"] = {row["pointer"] + "/storeName": row["title"]}
    return result


def build_report(data, voter):
    records = data["records"]
    cases = make_cases(records, data.get("inactiveRegistrations"))
    decisions, groups = resolve_graph([review(case, records, voter) for case in cases])
    nodes, roots, owner = _bundles(decisions, groups)
    # A project match cannot introduce an address. A location reading cannot
    # introduce a project. Store one independently checkable decision per row.
    readings = [check_sections(records[key], voter) for key in sorted(records) if records[key].get("sections")]
    locations = {key: list(row["locations"]) for key, row in records.items()}
    proved = set(owner)
    for reading in readings:
        if reading["relation"] == "confirmed":
            proved.add(reading["record"])
            locations[reading["record"]].extend(reading["links"])
    linked = {key: evidence(records[key], data["sources"][records[key]["source"]]) for key in sorted(proved)}
    states = Counter()
    # Normalize cache hits so an offline rebuild is identical to the first run.
    for d in decisions + readings:
        for vote in d.get("votes", []):
            if vote["status"] in ("saved", "cached"):
                vote["status"] = "verified"
            states[vote["status"]] += 1
    pending = sum(d["reason"] == "not_requested" for d in decisions)
    def failures(rows):
        return sum(any(v["status"] not in ("not_requested", "verified") for v in row.get("votes", [])) for row in rows)

    failed = failures(decisions)
    pending_places = sum(r["reason"] == "not_requested" for r in readings)
    failed_places = failures(readings)
    summary = {
        "sourceCount": len({s["domain"] for s in data["sources"].values()}),
        "complete": not (pending or failed or pending_places or failed_places),
        "pendingPairs": pending, "failedPairs": failed,
        "compoundLocations": len(readings), "pendingLocations": pending_places, "failedLocations": failed_places,
        "confirmedLocations": sum(d["relation"] == "confirmed" for d in readings),
        "deferredPairs": sum(d["relation"] == "hold" for d in decisions) - pending - failed,
        "collectorCount": len(data["sources"]), "recordCount": len(records),
        "locatedRecords": sum(bool(v) for v in locations.values()),
        "townRecords": sum(any("townId" in loc for loc in v) for v in locations.values()),
        "candidatePairs": len(cases), "aiPairs": sum(c["mode"] == "ai" for c in cases),
        "relations": dict(sorted(Counter(d["relation"] for d in decisions).items())),
        "heldReasons": dict(sorted(Counter(d["reason"] for d in decisions if d["relation"] == "hold").items())),
        "voteStates": dict(sorted(states.items())), "linkedRootCount": len(roots),
        "linkedRecordCount": len(owner), "partCount": len(nodes) - len(roots),
    }
    return {"kind": KIND, "schemaVersion": 1, "visibility": "private_review", "policy": POLICY,
            **data, "summary": summary, "decisions": decisions, "linkedRoots": roots, "nodes": nodes,
            "locationDecisions": readings, "nodeByRecord": dict(sorted(owner.items())),
            "areas": _area_index(records, set(roots), owner, locations), "evidence": linked}
