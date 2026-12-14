"""Shared retry policy for public-source requests, independent of publication cadence."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import re

from source_update_errors import transient_http


ISSUE_THRESHOLD = 4
# Minimum waits after counted failures. A refused public request needs longer
# spacing, then an operator's successful check before polling can resume.
WAITS = {"transient": (73, 373, 793, 1453), "denied": (373, 793, 1453, None)}
HOLD = datetime.max.replace(tzinfo=timezone.utc)


def is_retry_status(status):
    # Zero represents a transport failure or a temporarily unavailable revision.
    return type(status) is int and (status in (0, 403) or transient_http(status))


def retry_kind(label):
    return "denied" if label == "http-403" else "transient"


def retry_delay(kind, failures):
    if failures < 1:
        raise ValueError("A retry needs a counted failure")
    minutes = WAITS[kind][min(failures, ISSUE_THRESHOLD) - 1]
    return None if minutes is None else timedelta(minutes=minutes)


# Only bounded numeric facts and a known phase cross Actions jobs. No URLs,
# exception messages, or response bodies in cache keys, job outputs or issues.
MARKER = re.compile(r"r2-(check|prepare|review|collect)-([0-9]{1,3})-([1-9])"
                    r"-([0-9]{1,10})-([0-9]{1,10})-([0-9]{1,10})-([0-9]{1,10})(-early)?")
LEGACY = re.compile(r"denied-([1-9][0-9]{0,9})")
SECONDS = re.compile(r"[1-9][0-9]{0,9}")


@dataclass(frozen=True)
class Retry:
    stage: str
    status: int
    failures: int
    first: int
    last: int
    due: int  # zero is an access hold
    last_success: int = 0
    early: bool = False
    # A check failure may interrupt a still-pending prepare or review retry.
    pending: tuple["Retry", ...] = ()

    @property
    def deadline(self):
        own = datetime.fromtimestamp(self.due, timezone.utc) if self.due else HOLD
        return max([own, *(item.deadline for item in self.pending)])

    @property
    def reportable(self):
        return self.failures >= ISSUE_THRESHOLD and not self.early

    def stages(self):
        return (replace(self, pending=()), *self.pending)

    def without(self, stage):
        others = [item for item in self.stages() if item.stage != stage]
        return replace(others[0], pending=tuple(others[1:])) if others else None

    def encode(self):
        return "_".join(f"r2-{r.stage}-{r.status}-{r.failures}-{r.first}-{r.last}"
                        f"-{r.due}-{r.last_success}" + ("-early" if r.early else "") for r in self.stages())

    @classmethod
    def decode(cls, value, now, *, source=None):
        """Treat the pre-migration NTA refusal as one failed check, never a success."""
        if source == "nta-road-maps" and (legacy := LEGACY.fullmatch(value)):
            last = int(legacy[1])
            if last <= now:
                return failure("check", 403, last)
        entries = value.split("_", 3)
        if len(entries) > 3:
            return None
        records = [cls._decode_one(entry, now) for entry in entries]
        if None in records or len({item.stage for item in records}) < len(records):
            return None
        if len(records) > 1 and any(item.stage == "collect" for item in records):
            return None
        return replace(records[0], pending=tuple(records[1:]))

    @classmethod
    def _decode_one(cls, value, now):
        if not (m := MARKER.fullmatch(value)):
            return None
        state = cls(m[1], *map(int, m.groups()[1:7]), early=bool(m[8]))
        if not (0 < state.first <= state.last <= now and state.last_success <= state.first
                and state.failures <= ISSUE_THRESHOLD and is_retry_status(state.status)):
            return None
        delay = retry_delay(retry_kind(f"http-{state.status}"), state.failures)
        if delay is None:
            return state if state.due == 0 else None
        return state if state.due >= state.last + delay.total_seconds() else None


def failure(stage, status, now, *, previous=None, last_success=0, not_before=0, started_at=None):
    """Count attempts only when eligible. A manual probe can still prove recovery."""
    if not is_retry_status(status):
        raise ValueError("Invalid retry status")
    if previous is not None and not previous.due:
        # A failed re-run of a different job cannot clear an access hold.
        return replace(previous, early=True)
    records = previous.stages() if previous else ()
    prior = next((item for item in records if item.stage == stage), None)
    pending = tuple(item for item in records if item.stage != stage)
    if prior is not None:
        if (started_at if started_at is not None else now) < prior.due:
            return replace(prior, early=True, due=max(prior.due, not_before), pending=pending)
        count = min(prior.failures + 1, ISSUE_THRESHOLD)
        first = prior.first
    else:
        count, first = 1, now
    delay = retry_delay(retry_kind(f"http-{status}"), count)
    due = max(not_before, now + int(delay.total_seconds())) if delay else 0
    return Retry(stage, status, count, first, now, due, previous.last_success if previous else last_success,
                 pending=pending)
