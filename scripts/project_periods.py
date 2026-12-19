"""Calendar checks shared by CI, admission and the incident reporter."""

from dataclasses import dataclass
from datetime import date


SOURCE = "aichi-eia"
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


def periods(data):
    """Only registered start/end pairs. Separate dated milestones need not be ordered."""
    if data.get("source") != SOURCE:
        return
    for project in data["projects"]:
        facts = project.get("detail", {}).get("facts", {})
        for stage in facts.get("procedures", []):
            for event in stage["events"]:
                if event["event"] not in ("縦覧期間", "公表期間"):
                    continue
                dates = event["dates"]
                if type(dates) is not list or len(dates) != 2:
                    raise ValueError("Expected two inspection endpoints")
                key = (project.get("id"), stage.get("title"), event["event"])
                yield key, endpoint(dates[0]), endpoint(dates[1])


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
