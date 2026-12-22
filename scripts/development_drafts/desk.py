"""One short invocation. GETs reconcile old work. POSTs require a current statement."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from . import batches, editorial, journal, planner
from .costs import DraftError, STEPS
from .provider import digest

UTC = timezone.utc


def clock():
    return datetime.now(UTC)


def _ready(job, step):
    parts = job["parts"]
    return (not job.get("stop") and parts[step]["state"] == "ready"
            and all(parts[p]["state"] == "complete" for p in editorial.prerequisites(job["track"], step)))


def _current(job, cases):
    case = cases.get(job["case"])
    return bool(case and case["evidence_id"] == job["evidence"] and job["edition"] in editorial.EDITIONS)


def _time_left(job, step, end, at):
    # Independent initial tasks can overlap, but later waves depend on their outputs.
    waves = 1 if step in editorial.REVIEW else (2 if step == "write" or job["track"] == "audit" else 3)
    required = timedelta(minutes=1) if step == "decide" else timedelta(hours=waves * 28)
    return min(journal.stamp(job["expires"]), end) - at >= required


class Desk:
    def __init__(self, state, save, client, cases, *, now=clock):
        self.state, self.save, self.client, self.now = state, save, client, now
        self.cases = {c["id"]: c for c in cases}
        if len(self.cases) != len(cases):
            raise DraftError("Duplicate projects")

    def _observe(self, statement):
        journal.require_settled_districts(self.state)
        if self.state.get("handoff"):
            raise DraftError("Reconcile the earlier remote operation first")
        window = journal.observe(self.state, statement, self.now())
        self.save()
        if window["over"]:
            raise DraftError("Outstanding work no longer fits the statement")
        return window

    def reserve(self, statement, mode, **options):
        self._observe(statement)
        pairs = planner.select(self.state, list(self.cases.values()), mode=mode, **options)
        deferred = planner.book(self.state, pairs, statement, self.now(), pilot=mode == "pilot",
                                seats=options.get("seats", 2))
        self.save()
        return deferred

    def recover(self, batch_id):
        """Attach a confirmed remote ID after a lost POST response. Never resend."""
        remote = self.client.retrieve(batch_id)
        metadata = remote.get("metadata")
        trace = metadata.get("ledger") if type(metadata) is dict else None
        group = self.state["groups"].get(trace) if type(trace) is str else None
        if (not group or group.get("channel") == "actions-batch"
                or group["state"] != "sending" or remote.get("id") != batch_id):
            raise DraftError("No matching unconfirmed submission")
        batches.bind(group, remote)
        group["state"] = "sent"
        self.save()

    def poll(self):
        if self.state.get("handoff"):
            raise DraftError("Reconcile the earlier remote operation first")
        problems = []
        for group in self.state["groups"].values():
            if group["state"] == "sent" and group.get("channel") != "actions-batch":
                try:
                    batches.reconcile(self.state, group, self.cases, self.client, self.now())
                    self.save()
                except DraftError as exc:
                    problems.append(exc)
        if problems:
            raise problems[0]

    def expire(self):
        """Release unsent work across a withdrawal or a time boundary, even with no spending room."""
        if self.state.get("handoff"):
            raise DraftError("Reconcile the earlier remote operation first")
        at = self.now()
        for job in self.state["jobs"].values():
            if not any(part["state"] == "ready" for part in job["parts"].values()):
                continue
            if not _current(job, self.cases):
                journal.stop(job, "withdrawn", at)
            elif at >= journal.stamp(job["expires"]):
                journal.stop(job, "period", at)
            else:
                continue
            self.save()

    def _decide(self, job, statement):
        window = self._observe(statement)
        at = self.now()
        if not _time_left(job, "decide", window["end"], at):
            journal.stop(job, "period", at)
            self.save()
            return
        case = self.cases[job["case"]]
        payload = editorial.decision(case)
        part = job["parts"]["decide"]
        trace = digest([job["evidence"], payload])
        part.update(state="sending", trace=trace, sent=at.isoformat())
        self.save()
        response = self.client.decide(payload, trace)
        end = self.now()
        part["elapsedMs"] = max(0, round((end - at).total_seconds() * 1000))
        batches.settle(self.state, job, "decide", response, case, end)
        self.save()
        if part["state"] != "complete":
            raise DraftError("Decisions requires reconciliation")

    def send_ready(self, statement):
        """Only continue accepted assignments, not the next group of new candidates."""
        window = self._observe(statement)
        jobs = self.state["jobs"]
        if any(g["state"] == "sending" for g in self.state["groups"].values()) or any(
            p["state"] in {"sending", "unknown"} for j in jobs.values() for p in j["parts"].values()
        ):
            raise DraftError("An earlier request must be reconciled before spending")
        grouped = defaultdict(list)
        for k, job in jobs.items():
            if job["edition"] in {editorial.CONDITIONAL, editorial.MONTHLY}:
                continue  # Do not move owner-supervised work to an API sender.
            if not any(p["state"] == "ready" for p in job["parts"].values()):
                continue
            if not _current(job, self.cases):
                journal.stop(job, "withdrawn", self.now())
                self.save()
                continue
            if job["track"] == "decision":
                self._decide(job, statement)
                continue
            for step in job["parts"]:
                if not _ready(job, step):
                    continue
                if not _time_left(job, step, window["end"], self.now()):
                    journal.stop(job, "period", self.now())
                    self.save()
                    break
                prior = {p: job["parts"][p]["result"] for p in editorial.prerequisites(job["track"], step)}
                row = editorial.request(self.cases[job["case"]], job["track"], step, prior)
                grouped[STEPS[step].model].append((k, step, row))
        for entries in grouped.values():
            for offset in range(0, len(entries), 32):
                window = self._observe(statement)
                chunk = [(k, step, r) for k, step, r in entries[offset:offset + 32]
                         if _ready(jobs[k], step)]
                if not chunk:
                    continue
                at = self.now()
                if any(not _time_left(jobs[k], step, window["end"], at) for k, step, _ in chunk):
                    raise DraftError("Budget period closing")
                batches.post(self.state, self.save, self.client, chunk, at)
