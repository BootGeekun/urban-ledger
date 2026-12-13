"""Exact output allowlist shared by the unprivileged collector and the publisher."""

import re


AREA = re.compile(r"areas/[0-9]{5}\.json")
OSAKA_HISTORY = re.compile(r"history/[0-9]{4}/(?:current|areas/271[0-9]{2})\.json")
OSAKA_SNAPSHOT = re.compile(
    r"revisions/[0-9]{4}/[0-9a-f]{64}/(?:manifest\.json|(?:R[1-9][0-9]*|[0-9]{2})\.pdf)"
)
RAW_ADDITIONS = {
    "property-assessments": re.compile(r"[0-9]{4}-table-(?:2|22(?:-national)?)\.xlsx"),
    "property-tax-receipts": re.compile(r"[0-9]{4}-(?:table-(?:06-[12]|52-1)\.(?:xlsx|csv\.gz)|form-(?:06|52)\.xlsx)"),
    "appraisal-roads": re.compile(r"[0-9]{4}/(?:manifest\.json|(?:0[1-9]|[1-3][0-9]|4[0-7])\.json\.gz)"),
    "osaka-standard-roads": OSAKA_SNAPSHOT,
}


def permitted(source, path, *, added):
    """Never replace an archive or an earlier Osaka valuation cycle, even with a valid file name."""
    if source not in RAW_ADDITIONS and source != "nta-road-maps":
        return False
    published = f"data/published/{source}/"
    raw = f"data/raw/{source}/"
    if path.startswith(published):
        name = path.removeprefix(published)
        if name == "current.json":
            return True
        if source == "osaka-standard-roads":
            return bool(re.fullmatch(r"areas/271[0-9]{2}\.json", name) or (added and OSAKA_HISTORY.fullmatch(name)))
        return source != "nta-road-maps" and bool(AREA.fullmatch(name))
    if not path.startswith(raw):
        return False
    name = path.removeprefix(raw)
    if source in ("property-assessments", "property-tax-receipts", "nta-road-maps") and name == "manifest.json":
        return True
    if source == "osaka-standard-roads" and name == "current.json":
        return True
    return added and source in RAW_ADDITIONS and bool(RAW_ADDITIONS[source].fullmatch(name))
