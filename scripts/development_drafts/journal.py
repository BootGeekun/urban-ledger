"""Durable claims before paid POSTs. Each entry owns every step of one article."""
import calendar
from contextlib import contextmanager, closing
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
import stat

from insights.projects import ROOT, private_location

from .costs import (DraftError, OTHER_MINIMUM, RATE_VERSION, TARGET, TRACKS, PRIORITY_RESERVE,
                    amount, budget_room, ceiling, dollars, reserve)
from .provider import digest, packed, parse_json

UTC = timezone.utc
VERSION = "urban-ledger-development-drafts/1"


def utc(now):
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise DraftError("A timezone is required")
    return now.astimezone(UTC)


def stamp(value):
    try:
        at = datetime.fromisoformat(value)
        if at.tzinfo is None or at.utcoffset() is None:
            raise ValueError
        return at.astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        raise DraftError("Use a timezone-aware timestamp") from None


def month_end(now):
    now = utc(now)
    return now.replace(day=calendar.monthrange(now.year, now.month)[1],
                       hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)


def fresh():
    return {"version": VERSION, "rates": RATE_VERSION, "jobs": {}, "groups": {},
            "last": None, "statement": None, "suspended": False}


def key(case, track):
    category = track if track in ("decision", "audit") else "article"
    return digest([category, case["id"], case["evidence_id"]])


def held(state, now):
    now = utc(now)
    current = now.strftime("%Y-%m")
    paid = pending = 0
    delayed = False
    for entry in state["jobs"].values():
        for part in entry["parts"].values():
            if "debit" in part:
                if stamp(part["billed"]).strftime("%Y-%m") == current:
                    paid += part["debit"]
            else:
                pending += part["reserve"]
                if part["state"] != "ready":
                    sent = state.get("groups", {}).get(part.get("group"), {}).get("sent")
                    delayed |= now - stamp(part.get("sent") or sent or entry["start"]) >= timedelta(days=4)
    return paid, pending, delayed


def budget(state, statement, now):
    """A trusted, timestamped snapshot. Outstanding jobs always carry into a new month."""
    now = utc(now)
    if state["rates"] != RATE_VERSION or state["suspended"]:
        raise DraftError("Review rates or overrun before any further submission")
    if state["last"] and stamp(state["last"]) > now:
        raise DraftError("Clock moved backwards")
    required = {"as_of", "project_usd", "other_usd", "other_pending_usd", "other_planned_usd",
                "priority_planned_usd"}
    if type(statement) is not dict or not required <= statement.keys() <= required | {"renewal_at", "credit_room_usd"}:
        raise DraftError("Provide a complete budget statement")
    observed = stamp(statement["as_of"])
    if (observed.strftime("%Y-%m") != now.strftime("%Y-%m")
            or not timedelta(0) <= now - observed <= timedelta(hours=24)):
        raise DraftError("Refresh the budget statement")
    previous = state["statement"]
    if previous and (observed < stamp(previous["as_of"]) or (
            observed == stamp(previous["as_of"]) and digest(statement) != previous["digest"])):
        raise DraftError("Stale or conflicting budget statement")
    other_pending = amount(statement["other_pending_usd"])
    planned = amount(statement["other_planned_usd"])
    other = amount(statement["other_usd"]) + other_pending + planned
    total = amount(statement["project_usd"])
    if amount(statement["other_usd"]) > total:
        raise DraftError("Other posted expenses exceed project total")
    paid, pending, delayed = held(state, now)
    # A newer dashboard snapshot doesn't prove the service has posted every
    # local request. Keep a high-water mark excluding locally metered debits.
    later = sum(p["debit"] for job in state["jobs"].values() for p in job["parts"].values()
                if "debit" in p and stamp(p["billed"]) >= observed)
    baseline = max(0, total - (paid - later))
    if previous and stamp(previous["as_of"]).strftime("%Y-%m") == observed.strftime("%Y-%m"):
        if total < previous["project"] or amount(statement["other_usd"]) < previous["other"]:
            raise DraftError("Review decreasing cumulative charges")
        baseline = max(baseline, previous["baseline"])
    project = baseline + paid + other_pending + planned
    room = budget_room(other=other, local=paid, pending=pending,
                       project_total=project)
    over = max(project, max(OTHER_MINIMUM, other) + paid) + pending > TARGET
    credit = None
    end = month_end(now)
    if previous and previous.get("renewal_at"):
        prior = stamp(previous["renewal_at"])
        if "renewal_at" not in statement or (prior > observed and stamp(statement["renewal_at"]) != prior):
            raise DraftError("Must keep tracking the original credit period")
    if "credit_room_usd" in statement or "renewal_at" in statement:
        if not {"credit_room_usd", "renewal_at"} <= statement.keys():
            raise DraftError("Supply both renewal time and credit room")
        end = min(end, stamp(statement["renewal_at"]))
        credit = amount(statement["credit_room_usd"]) - later
        if previous and previous["renewal_at"] and stamp(previous["renewal_at"]) > observed:
            change = sum(p["debit"] for job in state["jobs"].values() for p in job["parts"].values()
                         if "debit" in p and stamp(p["billed"]) >= stamp(previous["as_of"]))
            credit = min(credit, previous["credit"] - change)
        over |= credit < pending
        room = min(room, max(0, credit - pending))
    upcoming = statement["priority_planned_usd"]
    return {
        "available": room, "billed": paid, "pending": pending,
        "priority": None if upcoming is None else max(PRIORITY_RESERVE, amount(upcoming)),
        "defer": delayed or bool(other_pending), "end": end, "over": over,
        "baseline": baseline, "credit": None if credit is None else credit + later,
    }


def require_settled_districts(state):
    """A pending district charge must also stop the older multi-stage senders."""
    for job in state["jobs"].values():
        if job.get("track") in {"district", "revision"} and any(
                "debit" not in p for p in job["parts"].values()):
            raise DraftError("Reconcile outstanding district costs before further spending")


def admission(state, statement, now, track):
    now = utc(now)
    window = budget(state, statement, now)
    if track not in TRACKS:
        raise DraftError("Unknown task")
    if window["available"] < ceiling(track):
        return "budget"
    delta = window["end"] - now
    if track == "decision":
        return "period" if delta < timedelta(minutes=5) else None
    if track != "audit":
        return "period" if delta < timedelta(hours=84) else None
    if month_end(now) - now > timedelta(days=7) or delta < timedelta(hours=56):
        return "audit-window"
    if window["defer"] or window["priority"] is None:
        return "check-priority"
    if window["available"] - ceiling(track) < window["priority"]:
        return "priority-buffer"
    if any(j["track"] == "audit" and stamp(j["start"]).strftime("%Y-%m") == now.strftime("%Y-%m")
           for j in state["jobs"].values()):
        return "audit-used"
    return None


def observe(state, statement, now):
    """Remember even a snapshot that prevents spending."""
    result = budget(state, statement, now)
    state["statement"] = {"as_of": statement["as_of"], "digest": digest(statement),
                          "renewal_at": statement.get("renewal_at"), "credit": result["credit"],
                          "project": amount(statement["project_usd"]), "other": amount(statement["other_usd"]),
                          "baseline": result["baseline"]}
    state["last"] = utc(now).isoformat()
    return result


def claim(state, case, track, statement, now):
    now = utc(now)
    window = observe(state, statement, now)
    k = key(case, track)
    if k in state["jobs"]:
        return "known"
    problem = admission(state, statement, now, track)
    if problem:
        return problem
    state["jobs"][k] = {
        "case": case["id"], "evidence": case["evidence_id"], "track": track,
        "start": now.isoformat(), "expires": window["end"].isoformat(),
        "parts": {step: {"state": "ready", "reserve": reserve(step)} for step in TRACKS[track]},
    }
    return None


def stop(job, reason, now):
    # Never cancel a posted or ambiguously submitted step on a local timeout.
    # Independent first-wave results can arrive in either order. Preserve an
    # earlier technical failure even when another row is an editorial hold.
    if reason != "editorial-hold" or not job.get("stop"):
        job["stop"] = reason
    for p in job["parts"].values():
        if p["state"] == "ready":
            p.update(state="unused", debit=0, billed=utc(now).isoformat())


def snapshot(state, now):
    now = utc(now)
    paid, pending, overdue = held(state, now)
    return {"month": now.strftime("%Y-%m"), "estimatedUsd": dollars(paid), "heldUsd": dollars(pending),
            "delayed": overdue, "suspended": state["suspended"]}


def private_dir():
    return Path.home() / ".local/state/urban-ledger/development-drafts"


@contextmanager
def open_book(folder, *, create=False, write=False):
    """Compare-and-swap the whole small, private journal. A loser must start again.

    Commit the irreversible sending transition before using the network. A crash
    or race can leave a claim pending but cannot authorize the same POST twice.
    """
    folder = Path(folder)
    private_location(folder, ROOT)
    path = folder / "usage.sqlite3"
    if create:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    for f, test in ((folder, stat.S_ISDIR), (path, stat.S_ISREG)):
        info = f.lstat()
        if not test(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise DraftError("Use a private local journal outside repositories")
    mode = "rw" if write or create else "ro"
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode={mode}", uri=True, timeout=15)) as db:
        if create:
            with db:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
                names = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                if not names:
                    db.execute("CREATE TABLE desk (id INTEGER PRIMARY KEY, revision INTEGER, doc TEXT)")
                    db.execute("INSERT INTO desk VALUES(1, 0, ?)", (packed(fresh()),))
                elif names != [("desk",)]:
                    raise DraftError("Wrong journal")
        revision, doc = db.execute("SELECT revision,doc FROM desk WHERE id=1").fetchone()
        state = parse_json(doc)
        if state.get("version") != VERSION:
            raise DraftError("Unknown journal format")

        def save():
            nonlocal revision
            if mode == "ro":
                raise DraftError("Read-only journal")
            with db:
                row = db.execute("UPDATE desk SET revision = revision + 1, doc = ? WHERE id=1 AND revision=?",
                                 (packed(state), revision))
                if row.rowcount != 1:
                    raise DraftError("Concurrent activity detected. Reload this journal")
            revision += 1

        yield state, save
