"""Calendar checks shared by CI, admission and the incident reporter."""

from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import json


# The automatic repair probe is specific to this parser. Collection checks are not.
SOURCE = "aichi-eia"
DETAIL_SOURCES = {SOURCE, "nagoya-eia", "nagoya-planning-notices"}
REGISTER_FIELDS = {
    "nagoya-planning-notices": ("startDate", "endDate"),
    "osaka-city-planning-inspections": ("startsOn", "endsOn"),
    "yokohama-planning-inspections": ("inspectionStartsOn", "inspectionEndsOn"),
}
RETAIL = "osaka-city-retail-inspections"
PERIOD_SOURCES = DETAIL_SOURCES | REGISTER_FIELDS.keys() | {RETAIL}
NAGOYA_PERIODS = {"縦覧期間", "縦覧・閲覧期間", "閲覧期間", "提出期間", "意見書提出期間", "公表期間"}
RULE = "project-period-reversed"
REASON = "Project inspection period ends before it starts"


def endpoint(value):
    if type(value) is not str or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Invalid inspection date")
    return value


@dataclass(frozen=True)
class ReversedPeriod:
    start: str
    end: str

    def __post_init__(self):
        if endpoint(self.start) <= endpoint(self.end):
            raise ValueError("Expected a reversed period")


def paired_dates(obj, first, last, *, open_end=False):
    if first not in obj and last not in obj and open_end:
        return
    if first not in obj or (last not in obj and not open_end):
        raise ValueError("Missing inspection endpoint")
    start = endpoint(obj[first])
    if last in obj:
        yield start, endpoint(obj[last])


def field_id(source, key):
    """Stable identity of a field, independent of the order of projects and events."""
    return sha256(json.dumps([source, *key], ensure_ascii=False).encode()).hexdigest()


def detail_items(source, project_id, facts):
    """Expose the actual field and its full key to both validation and reconciliation."""
    if source == SOURCE:
        for stage in facts.get("procedures", []):
            for event in stage["events"]:
                if event["event"] in ("縦覧期間", "公表期間"):
                    yield (project_id, stage.get("title"), event["event"]), event
    elif source == "nagoya-eia":
        for event in facts.get("events", []):
            if event["event"] in NAGOYA_PERIODS:
                yield (project_id, event.get("stage"), event.get("document"), event["event"]), event
    elif source == "nagoya-planning-notices" and ("startDate" in facts or "endDate" in facts):
        yield (project_id, "detail", "viewingPeriod"), facts


def detail_periods(source, project_id, facts):
    for key, field in detail_items(source, project_id, facts):
        if source == SOURCE:
            dates = field["dates"]
            if type(dates) is not list or len(dates) != 2:
                raise ValueError("Expected two inspection endpoints")
            yield key, endpoint(dates[0]), endpoint(dates[1])
        else:
            start_key = "date" if source == "nagoya-eia" else "startDate"
            for start, end in paired_dates(field, start_key, "endDate", open_end=True):
                yield key, start, end


def periods(data):
    """Only compare endpoints of the same range, never different milestones or pages."""
    source = data.get("source")
    if source == RETAIL:
        for row in data["facts"]["notices"]:
            for start, end in paired_dates(row, "inspectionStartsOn", "inspectionEndsOn"):
                yield (row["noticeId"], "notice", "inspection"), start, end
        return
    if source not in PERIOD_SOURCES:
        return
    for project in data["projects"]:
        key = project.get("id")
        if source in REGISTER_FIELDS:
            for start, end in paired_dates(project, *REGISTER_FIELDS[source],
                                            open_end=source == "nagoya-planning-notices"):
                yield (key, "register", "inspection"), start, end
        if source in DETAIL_SOURCES:
            yield from detail_periods(source, key, project.get("detail", {}).get("facts", {}))


def reversed_periods(data):
    return [ReversedPeriod(start, end) for _, start, end in periods(data) if start > end]


def reference_end(prior, current):
    """A prior accepted endpoint can corroborate a probe. Never use it to rewrite a record."""
    old = list(periods(prior))
    matches = set()
    for key, start, end in periods(current):
        if start <= end or not all(key):
            continue
        matches.update(last for known, first, last in old if known == key and start == first)
    if len(matches) == 1:
        return matches.pop()
    return None
