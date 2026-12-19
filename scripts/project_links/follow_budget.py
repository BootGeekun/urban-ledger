"""Inspect interrupted project votes offline and acknowledge a corrected credential."""
import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from draft_regional_insight import compact, state_path
from insights import budget
from insights.inputs import digest
from insights.projects import ROOT, private_location, write_private
from insights.project_candidates import _strict_json

from .checkpoint import read_private, workspace
from .provider import Voter
from .state import single_writer


class RefreshVoter(Voter):
    @property
    def resume(self):
        # stop_sending() revokes the key even if the bad reply used the last
        # request slot. Only a healthy batch that hit its limit should resume.
        return self._key is not None and 0 < self.sent == self.limit


def _receipts(db):
    # A restored old copy of the same SQLite file retains its UUID. Retain a
    # second, private record of issued IDs outside the database as well.
    return {digest(list(r)) for r in db.execute("""
        SELECT r.fingerprint, r.client_request_id FROM request_refs r JOIN drafts USING(fingerprint)
        UNION SELECT fingerprint, client_request_id FROM auth_failures""")}


def bind(db, path, uid):
    receipts = _receipts(db)
    if path.exists() or path.is_symlink():
        last = _strict_json(read_private(path))
        if last["id"] != uid or set(last["reservations"]) - receipts:
            raise ValueError("Missing previous budget reservations")
        if set(last["reservations"]) == receipts:
            return
    write_private(path, compact({"id": uid, "reservations": sorted(receipts)}) + "\n")


def open_ledger(stack, work, old, path):
    private_location(path, ROOT)
    binding = work / "ledger.json"
    bound = (_strict_json(read_private(binding))["id"] if binding.exists() or binding.is_symlink() else None)
    if (old and old["ledger"] and bound != old["ledger"]) or (bound and not path.is_file()):
        raise ValueError("Restore the original private budget database and binding")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stack.enter_context(single_writer(path))
    db = stack.enter_context(budget.connect(path, create=True))
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS project_link_identity (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        row = db.execute("SELECT name FROM project_link_identity WHERE id=1").fetchone()
        if not row and not bound:
            uid = uuid4().hex
            db.execute("INSERT INTO project_link_identity VALUES(1, ?)", (uid,))
        elif not row or bound and row[0] != bound:
            raise ValueError("Private budget database changed")
        else:
            uid = row[0]
    bind(db, binding, uid)
    # Both paid project entry points hold this file lock from before reserve
    # until after finish. Only an interrupted project call can still be pending.
    # Its receipt and full reservation stay in place until manual reconciliation.
    interrupted = db.execute("SELECT fingerprint FROM drafts WHERE area_code='project-link' AND status='pending'")
    for (fingerprint,) in interrupted.fetchall():
        budget.finish(db, fingerprint, "unknown")
    return db, uid


def holds(db):
    acknowledged = set()
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_link_auth_ack'").fetchone():
        acknowledged = {row[0] for row in db.execute("SELECT client_request_id FROM project_link_auth_ack")}
    rows = db.execute("""
        SELECT fingerprint, status, client_request_id FROM drafts LEFT JOIN request_refs USING(fingerprint)
        LEFT JOIN reconciliations USING(fingerprint)
        WHERE area_code='project-link' AND status IN ('pending','unknown','overrun','auth_rejected')
              AND reconciled_at IS NULL ORDER BY fingerprint""")
    return [{"fingerprint": key, "status": status, "clientRequestId": ref} for key, status, ref in rows
            if status != "auth_rejected" or ref not in acknowledged]


def version(db):
    if db is None:
        return None
    votes = [list(row) for row in db.execute("""
        SELECT fingerprint,status,draft,reconciled_at FROM drafts LEFT JOIN reconciliations USING(fingerprint)
        WHERE area_code='project-link' ORDER BY fingerprint""")]
    return digest([votes, holds(db)])


def suspended(db):
    # Don't burn through the next question on each poll during an outage.
    return db is not None and bool(holds(db))


def acknowledge_auth(db, reference):
    # Acknowledge this particular 401 only. Leave the rejected vote in drafts:
    # the automatic voter cannot retry it. A manual retry reserves a new ID.
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS project_link_auth_ack (
            client_request_id TEXT PRIMARY KEY, acknowledged_at TEXT NOT NULL)""")
        result = db.execute("""
            INSERT OR IGNORE INTO project_link_auth_ack
            SELECT r.client_request_id, CURRENT_TIMESTAMP FROM drafts d JOIN request_refs r USING(fingerprint)
            JOIN auth_failures a ON a.fingerprint=d.fingerprint AND a.client_request_id=r.client_request_id
            WHERE d.area_code='project-link' AND d.status='auth_rejected' AND d.spent=0 AND r.client_request_id=?
            """, (reference,))
        if result.rowcount != 1:
            raise ValueError("Expected a current, unacknowledged project authentication rejection")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=lambda p: Path(p).expanduser().absolute())
    parser.add_argument("--ack-auth", metavar="CLIENT_REQUEST_ID",
                        help="After correcting the API key, release other questions without resending this vote")
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if not (args.work / "ledger.json").is_file():
            raise ValueError("No bound private ledger")
        with workspace(args.work) as old, ExitStack() as stack:
            db, _ = open_ledger(stack, args.work, old, state_path())
            if args.ack_auth is not None:
                acknowledge_auth(db, args.ack_auth)
            print(compact({"holds": holds(db)}))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error):
        parser.error("Check the private workspace, bound database and current authentication rejection")


if __name__ == "__main__":
    main()
