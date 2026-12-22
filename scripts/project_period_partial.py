"""Project independent changes onto a detail without overwriting unresolved dates."""

from copy import deepcopy

from project_periods import DETAIL_SOURCES, SOURCE, detail_periods, field_id

VIEWING = ("viewingPeriod", "startDate", "endDate")
DEADLINE = "住民意見提出期限"


def _events(current, previous, protected):
    """Keep the entire group for a repeated label. Never align events by list index."""
    retained = [e for e in previous if protected(e)]
    results = []
    for event in current:
        if not protected(event):
            results.append(event)
        elif retained:
            results.append(retained.pop(0))
    return results + retained


def _merge(source, pid, previous, fresh, fields, citations):
    """Return a new set of facts with the held fields projected from the prior snapshot."""
    result = deepcopy(fresh)

    def held(*path):
        return field_id(source, (pid, *path)) in fields

    if source == "nagoya-planning-notices":
        for key in VIEWING:
            result.pop(key, None)
            if key in previous:
                result[key] = previous[key]
    elif source == "nagoya-eia":
        def protected(event):
            return held(event.get("stage"), event.get("document"), event["event"])

        events = _events(result.get("events", []), previous.get("events", []), protected)
        if events:
            result["events"] = events
        else:
            result.pop("events", None)
        if not (result.keys() - {"stages"}):
            return previous
    elif source == SOURCE:
        old = {stage["title"]: stage for stage in previous.get("procedures", [])}
        stages = result.get("procedures", [])
        names = {stage["title"] for stage in stages}
        if (len(old) != len(previous.get("procedures", [])) or len(names) != len(stages)
                or not old.keys() <= names):
            return previous
        confirmed = {proof["field"] for proof in citations if "deadline" in proof} - fields
        for stage in stages:
            title = stage["title"]
            periods = {field_id(source, (pid, title, label)) for label in ("縦覧期間", "公表期間")}
            if not periods & fields:
                continue
            # Keep a short deadline back unless a separate publication explicitly confirms it.
            protect_deadline = not periods & confirmed
            stage["events"] = _events(stage["events"], old.get(title, {}).get("events", []),
                                      lambda e: held(title, e["event"]) or (protect_deadline and e["event"] == DEADLINE))
        if not (result.get("overview") or result.get("documents") or
                any(s["events"] or s.get("documents") for s in stages)):
            return previous
    else:
        raise ValueError("Unknown partial period adapter")
    return result


def matches_detail(source, row, facts, body):
    """A reused URL must not mix another project's facts with an earlier held period."""
    if source == SOURCE:
        # Some listings abbreviate the title. Use the previously observed h1 when available.
        previous = row.get("detail", {}).get("facts", {})
        return facts.get("officialTitle") == previous.get("officialTitle", row["title"])
    if source in DETAIL_SOURCES:
        from discovery_nagoya import matches_project

        return matches_project(source, body, row["id"], row["title"])
    return False


def partial_detail(source, row, facts, body, url, observed, citations):
    """Do not advance the last full confirmation time when a date is carried over."""
    old = row.get("detail", {})
    if old and old["url"] != url:
        return None
    fields = {r["field"] for r in row["periodHold"]["ranges"]}
    # If an unresolved procedure disappears or is renamed, its replacement is ambiguous.
    present = {field_id(source, key) for key, _, _ in detail_periods(source, row["id"], facts)}
    if not fields <= present:
        return None
    before = old.get("facts", {})
    if source == SOURCE:
        from discovery_aichi import period_context

        for key, _, events in period_context(body):
            # An unmodelled third event within a suspect clause may borrow the bad year.
            if (field_id(source, (row["id"], *key)) in fields
                    and any(e["event"] not in (key[-1], DEADLINE) for e in events)):
                return None
    merged = _merge(source, row["id"], before, facts, fields, citations)
    if not merged or merged == before:
        return None
    return {"url": url, "facts": merged, "factsObservedAt": old.get("factsObservedAt", observed),
            "partialObservedAt": observed}


def check_partial(source, row, previous, observed):
    """Replay the protected projection. A new value or a removed carried date must fail."""
    current = row.get("detail", {})
    old = previous.get("detail", {})
    before, after = old.get("facts", {}), current.get("facts", {})
    fields = {r["field"] for r in row["periodHold"]["ranges"]}
    if (set(current) != {"url", "facts", "factsObservedAt", "partialObservedAt"}
            or current["partialObservedAt"] != observed
            or current["factsObservedAt"] != old.get("factsObservedAt", observed)
            or current["url"] != (row.get("trackUrl") or row.get("finalDetailUrl"))
            or current["url"] != old.get("url", current["url"]) or before == after
            or _merge(source, row["id"], before, after, fields, row.get("periodEvidence", [])) != after):
        raise ValueError("Changed held inspection field or invalid partial observation")
