"""Append changes to a private journal. Never treat a previous result as current evidence."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
import subprocess

from draft_regional_insight import compact
from insights.inputs import digest
from project_history_index import accepted_observations, index_path


def adopted_tip(root):
    """Paid runs use the fetched main checkout. Never run a PR with a provider key."""
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.DEVNULL).strip()

    commit = git("rev-parse", "--verify", "HEAD")
    if (commit != git("rev-parse", "--verify", "refs/remotes/origin/main")
            or git("status", "--porcelain", "--untracked-files=all", "--", "data", "scripts")):
        raise ValueError("Refresh the clean adopted main checkout before using the provider")
    return commit.decode("ascii")


def last_entry(db):
    if db is None or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_link_runs'").fetchone():
        return None
    row = db.execute("SELECT digest, body FROM project_link_runs ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        return None
    body = json.loads(row["body"])
    if row["digest"] != digest(body):
        raise ValueError("Invalid project linkage journal")
    return body


@contextmanager
def single_writer(path):
    # Keep the private report and journal in lockstep. Never hold a SQLite
    # transaction (or block unrelated regional drafts) while waiting on a model.
    import fcntl

    fd = os.open(path.with_name(path.name + ".links.lock"), os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("Project matching already in progress") from error
        yield
    finally:
        os.close(fd)


def require_continuity(root, previous, *, current=False):
    if previous is None:
        return
    for source, entry in previous["sources"].items():
        records = accepted_observations(source, (root / index_path(source)).read_bytes())
        n = entry["observationCount"]
        if (type(n) is not int or n < 1 or n > len(records) or (current and n != len(records))
                or digest(records[:n]) != entry["historyDigest"]):
            raise ValueError("Previously matched observations were removed, replaced or reordered")


def journal(db, root, report, commit):
    """Persist the adopted inputs and rationale, including holds and withdrawals."""
    entry = {field: report[field] for field in ("sources", "catalogs", "policy", "decisions", "locationDecisions", "nodes")}
    entry["reportDigest"] = digest(report)
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS project_link_runs (
                    id INTEGER PRIMARY KEY, recorded_at TEXT NOT NULL, revision TEXT NOT NULL,
                    digest TEXT NOT NULL, body TEXT NOT NULL)""")
        previous = last_entry(db)
        require_continuity(root, previous)
        require_continuity(root, entry, current=True)
        if previous and previous["sources"].keys() - entry["sources"].keys():
            raise ValueError("Missing previously matched source")
        if previous != entry:
            db.execute("INSERT INTO project_link_runs(recorded_at, revision, digest, body) VALUES (?, ?, ?, ?)",
                       (datetime.now(timezone.utc).isoformat(), commit, digest(entry), compact(entry)))
