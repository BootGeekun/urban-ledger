"""Shared private draft and project link ledger. USD amounts are integer nanodollars."""
from contextlib import closing, contextmanager
from decimal import Decimal
from functools import partial
import json
import os
from pathlib import Path
import sqlite3
import stat
from uuid import uuid4


NANODOLLARS = 10**9
MONTHLY_LIMIT = 5 * NANODOLLARS
INPUT_TOKEN = 2_000
CACHED_TOKEN = 100
OUTPUT_TOKEN = 10_000
CACHE_WRITE_30M = 2_500
CACHE_WRITE_12H = 5_000
SOL = "gpt-6.2-sol"
ASTRA = "gpt-6.3-astra"
# Standard short-context prices, including both cache-write durations.
RATE = {SOL: 1, ASTRA: 4}


def dollars(nanodollars):
    return f"{Decimal(nanodollars) / NANODOLLARS:.9f}"


def token_cost(input_tokens, output_tokens, cached=0, write_30m=0, write_12h=0, *, model=SOL):
    return RATE[model] * (
        (input_tokens - cached - write_30m - write_12h) * INPUT_TOKEN
        + cached * CACHED_TOKEN
        + write_30m * CACHE_WRITE_30M
        + write_12h * CACHE_WRITE_12H
        + output_tokens * OUTPUT_TOKEN
    )


def reservation(input_tokens, output_tokens, *, model):
    # Cover the most expensive standard short-context cache write in the reservation.
    return token_cost(input_tokens, output_tokens, write_12h=input_tokens, model=model)


# Preserve the existing two-argument estimate for regional drafts.
reserve_cost = partial(reservation, model=SOL)


class BudgetError(ValueError):
    pass


SCHEMA = """
CREATE TABLE IF NOT EXISTS drafts (
    fingerprint TEXT PRIMARY KEY,
    month TEXT NOT NULL,
    started_at TEXT NOT NULL,
    model TEXT NOT NULL,
    area_code TEXT NOT NULL,
    purpose TEXT NOT NULL,
    input_estimate INTEGER NOT NULL,
    output_limit INTEGER NOT NULL,
    reserved INTEGER NOT NULL,
    spent INTEGER,
    status TEXT NOT NULL,
    usage TEXT,
    draft TEXT
);
CREATE INDEX IF NOT EXISTS drafts_month ON drafts(month);
CREATE TABLE IF NOT EXISTS request_refs (
    fingerprint TEXT PRIMARY KEY,
    client_request_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_failures (
    client_request_id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    month TEXT NOT NULL,
    started_at TEXT NOT NULL,
    purpose TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reconciliations (
    fingerprint TEXT PRIMARY KEY,
    verified_spent INTEGER NOT NULL,
    reconciled_at TEXT NOT NULL
);
"""


def private_file(path, permissions):
    info = path.lstat()
    if not permissions(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise BudgetError("Local draft state must be owned by you and private")


@contextmanager
def connect(path: Path, *, create=False):
    if create:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    private_file(path.parent, stat.S_ISDIR)
    if create:
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(descriptor)
    private_file(path, stat.S_ISREG)
    mode = "rw" if create else "ro"
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode={mode}", uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        if create:
            db.executescript(SCHEMA)
        yield db


def availability(db, month):
    overrun = db.execute(
        "SELECT COALESCE(MAX(spent), 0) FROM drafts WHERE status = 'overrun'"
    ).fetchone()[0]
    blocked = db.execute(
        """SELECT 1 FROM drafts LEFT JOIN reconciliations USING (fingerprint)
           WHERE status = 'overrun' AND reconciled_at IS NULL LIMIT 1"""
        if _has_table(db, "reconciliations") else "SELECT 1 FROM drafts WHERE status = 'overrun' LIMIT 1"
    ).fetchone()
    committed = db.execute(
        "SELECT COALESCE(SUM(COALESCE(spent, reserved)), 0) FROM drafts WHERE month = ?", (month,)
    ).fetchone()[0]
    return max(0, MONTHLY_LIMIT - committed), overrun, bool(blocked)


def planning_snapshot(path, month):
    """Match the reservation rules without creating a ledger, booking funds or reading prose."""
    if not os.path.lexists(path):
        return MONTHLY_LIMIT, 0, False, {}
    with connect(path) as db:
        db.execute("BEGIN")
        records = dict(db.execute("SELECT fingerprint, status FROM drafts"))
        return (*availability(db, month), records)


def reserve(db, *, fingerprint, now, model, area_code, purpose, input_estimate, output_limit, retry_auth=False):
    """Commit the reservation before the request. Only confirmed authentication failures can be retried."""
    reserve_cost = partial(reservation, model=model)
    month = now.strftime("%Y-%m")
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT status FROM drafts WHERE fingerprint = ?", (fingerprint,)).fetchone()
        previous = row["status"] if row else None
        if previous and (previous != "auth_rejected" or not retry_auth):
            return previous
        if retry_auth and not previous:
            raise BudgetError("--retry-auth requires a recorded authentication rejection")
        remaining, overrun_floor, blocked = availability(db, month)
        if blocked:
            raise BudgetError("A response exceeded its token reserve. Reconcile it before sending another request")
        amount = max(reserve_cost(input_estimate, output_limit), overrun_floor)
        if amount > remaining:
            raise BudgetError(f"Monthly regional draft budget exhausted for {month} (UTC)")
        if previous:
            # The authentication failure has already been kept in the historical table.
            db.execute("DELETE FROM drafts WHERE fingerprint = ?", (fingerprint,))
        db.execute(
            """INSERT INTO drafts
               (fingerprint, month, started_at, model, area_code, purpose,
                input_estimate, output_limit, reserved, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')""",
            (fingerprint, month, now.isoformat(), model, area_code, purpose, input_estimate, output_limit, amount),
        )
        db.execute("REPLACE INTO request_refs VALUES (?, ?)", (fingerprint, uuid4().hex))
    return None


def client_request_id(db, fingerprint):
    return db.execute(
        "SELECT client_request_id FROM request_refs WHERE fingerprint = ?", (fingerprint,)
    ).fetchone()[0]


def auth_rejected(db, fingerprint):
    """Keep the rejected attempt in history and release its confirmed zero-cost reservation."""
    with db:
        result = db.execute(
            """UPDATE drafts SET status = 'auth_rejected', spent = 0
               WHERE fingerprint = ? AND status = 'pending'""",
            (fingerprint,),
        )
        if result.rowcount != 1:
            raise BudgetError("Local draft reservation was changed during the request")
        db.execute(
            """INSERT INTO auth_failures
               SELECT client_request_id, fingerprint, month, started_at, purpose
               FROM drafts JOIN request_refs USING (fingerprint) WHERE fingerprint = ?""",
            (fingerprint,),
        )


def finish(db, fingerprint, status, *, spent=None, usage=None, draft=None):
    with db:
        result = db.execute(
            """UPDATE drafts SET status = ?, spent = ?, usage = ?, draft = ?
               WHERE fingerprint = ? AND status = 'pending'""",
            (status, spent, usage, draft, fingerprint),
        )
        if result.rowcount != 1:
            raise BudgetError("Local draft reservation was changed during the request")


def _has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone()


def reconciliation_record(db, fingerprint):
    row = db.execute(
        """SELECT fingerprint, status, started_at, month, area_code, purpose, model, reserved, spent, usage
           FROM drafts WHERE fingerprint = ?""",
        (fingerprint,),
    ).fetchone()
    if row is None:
        raise BudgetError("No local draft request has this fingerprint")
    reference = db.execute(
        "SELECT client_request_id FROM request_refs WHERE fingerprint = ?", (fingerprint,)
    ).fetchone() if _has_table(db, "request_refs") else None
    review = db.execute(
        "SELECT verified_spent, reconciled_at FROM reconciliations WHERE fingerprint = ?", (fingerprint,)
    ).fetchone() if _has_table(db, "reconciliations") else None
    return {
        "fingerprint": fingerprint, "status": row["status"], "startedAt": row["started_at"],
        "month": row["month"], "areaCode": row["area_code"], "purpose": row["purpose"], "model": row["model"],
        "clientRequestId": reference[0] if reference else None,
        "reservedUsd": dollars(row["reserved"]),
        "accountedUsd": dollars(row["spent"]) if row["spent"] is not None else None,
        "verifiedUsd": dollars(review["verified_spent"]) if review else None,
        "reconciledAt": review["reconciled_at"] if review else None,
        "usage": json.loads(row["usage"]) if row["usage"] is not None else None,
    }


def reconcile(db, fingerprint, verified_amount, now):
    """Settle a provider-confirmed charge while keeping the request blocked against repeats."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        record = reconciliation_record(db, fingerprint)
        if record["status"] not in {"unknown", "overrun"} or record["reconciledAt"]:
            raise BudgetError("Only an unreconciled unknown or overrun request can be reconciled")
        db.execute(
            "UPDATE drafts SET spent = MAX(COALESCE(spent, 0), ?) WHERE fingerprint = ?",
            (verified_amount, fingerprint),
        )
        db.execute("INSERT INTO reconciliations VALUES (?, ?, ?)", (fingerprint, verified_amount, now.isoformat()))
    return reconciliation_record(db, fingerprint)


def _subtotal(records):
    outcomes = {}
    tokens = {}
    spent = reserved = 0
    for row in records:
        status = row["status"]
        outcomes[status] = outcomes.get(status, 0) + 1
        if row["spent"] is None:
            reserved += row["reserved"]
        else:
            spent += row["spent"]
        if row["usage"] is not None:
            for field, count in json.loads(row["usage"]).items():
                tokens[field] = tokens.get(field, 0) + count
    return {
        "requests": len(records),
        "outcomes": outcomes,
        "usage": tokens,
        "estimatedSpentUsd": dollars(spent),
        "pendingReserveUsd": dollars(reserved),
        "committedUsd": dollars(spent + reserved),
    }, spent + reserved


def report(path, month=None):
    """Read only recorded usage and reservations, grouped by UTC month and purpose."""
    by_month = {month: []} if month else {}
    if os.path.lexists(path):
        with connect(path) as db:
            query = "SELECT month, purpose, status, spent, reserved, usage FROM drafts"
            if _has_table(db, "auth_failures"):
                query += (
                    " WHERE status != 'auth_rejected' UNION ALL "
                    "SELECT month, purpose, 'auth_rejected', 0, 0, NULL FROM auth_failures"
                )
            rows = db.execute(f"SELECT * FROM ({query}) WHERE month = ?", (month,)) if month else db.execute(query)
            for row in rows:
                by_month.setdefault(row["month"], []).append(row)
    months = []
    for recorded_month, rows in sorted(by_month.items(), reverse=True):
        by_purpose = {}
        for row in rows:
            by_purpose.setdefault(row["purpose"], []).append(row)
        totals, committed = _subtotal(rows)
        months.append({
            "month": recorded_month, **totals, "remainingUsd": dollars(max(0, MONTHLY_LIMIT - committed)),
            "purposes": {purpose: _subtotal(records)[0] for purpose, records in sorted(by_purpose.items())},
        })
    return {"scope": "regional-drafts-local-ledger", "timezone": "UTC",
            "monthlyLimitUsd": dollars(MONTHLY_LIMIT), "months": months}


def recorded_fingerprints(path):
    if not os.path.lexists(path):
        return set()
    with connect(path) as db:
        return {row["fingerprint"] for row in db.execute("SELECT fingerprint FROM drafts WHERE status != 'auth_rejected'")}
