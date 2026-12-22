"""Only a completed, checked HTML edition may move the private 'latest' pointer."""
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from tempfile import mkdtemp

from draft_regional_insight import compact
from insights import budget
from insights.inputs import digest
from insights.project_candidates import _strict_json
from insights.projects import ROOT, private_location, write_private

from .adoption import child_env
from .state import single_writer

FILES = ("report.html", "tracking.json", "matches.json", "changes.json")
NAME = re.compile(r"edition-[A-Za-z0-9_-]{8,32}")


def read_private(path, *, limit=32 * 1024 * 1024):
    private_location(path, ROOT)
    budget.private_file(path, stat.S_ISREG)
    if not 0 < path.stat().st_size <= limit:
        raise ValueError("Private file exceeds size limits")
    return path.read_bytes()


def previous(work):
    path = work / "latest"
    if not path.is_symlink():
        if path.exists():
            raise ValueError("Private pointer not managed")
        # A process may have exited after moving its staged directory, before
        # the first pointer swap. A pending symlink identifies that orphan.
        for version in work.glob("edition-*"):
            pending = work / (".pending-" + version.name)
            if not pending.is_symlink() or os.readlink(pending) != version.name:
                raise ValueError("Restore the previous successful edition")
        return None
    name = os.readlink(path)
    if not NAME.fullmatch(name):
        raise ValueError("Unexpected private pointer")
    version = work / name
    budget.private_file(version, stat.S_ISDIR)
    entry = _strict_json(read_private(version / "checkpoint.json"))
    if (entry.get("kind") != "project_link_checkpoint" or entry.get("schemaVersion") != 1
            or entry["checksum"] != digest(entry["body"]) or entry["body"]["files"].keys() != set(FILES)):
        raise ValueError("Invalid refresh checkpoint")
    for file in FILES:
        if sha256(read_private(version / file)).hexdigest() != entry["body"]["files"][file]:
            raise ValueError("Previous private edition failed verification")
    return entry["body"]


@contextmanager
def workspace(work):
    private_location(work, ROOT)
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    budget.private_file(work, stat.S_ISDIR)
    with single_writer(work / "refresh"):
        yield previous(work)


@contextmanager
def build(work, app, edition, tracking, report, changes):
    version = Path(mkdtemp(dir=work, prefix=".building-"))
    try:
        for file, payload in zip(FILES[1:], (tracking, report, changes)):
            write_private(version / file, compact(payload) + "\n")
        html = version / "report.html"
        # Only the allowlisted projection and article copy reach the reader.
        # It validates their byte binding and embeds no votes or internal graph.
        subprocess.run(["node", str(app / "scripts/build-project-review.mjs"),
                        str(edition), str(html), str(version / "tracking.json")],
                       cwd=app, check=True, timeout=90, env=child_env(),
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        body = read_private(html)
        if (not body.lower().startswith(b"<!doctype html>") or b"project_link_tracking" not in body
                or tracking["editionSha256"].encode() not in body or tracking["revision"].encode() not in body):
            raise ValueError("Reader did not render the paired tracking edition")
        yield version
    finally:
        if version.exists():
            shutil.rmtree(version)


def publish(work, version, checkpoint):
    """Publish the whole artifact set as a unit. No partial-success watermark."""
    body = {**checkpoint, "files": {f: sha256(read_private(version / f)).hexdigest() for f in FILES}}
    record = {"kind": "project_link_checkpoint", "schemaVersion": 1, "body": body, "checksum": digest(body)}
    write_private(version / "checkpoint.json", compact(record) + "\n")
    target = work / version.name.replace(".building-", "edition-")
    if target.exists() or target.is_symlink():
        raise ValueError("Private edition path already occupied")
    # Create the temporary pointer inside the same private filesystem.
    link = work / (".pending-" + target.name)
    link.symlink_to(target.name, target_is_directory=True)
    try:
        version.rename(target)
        try:
            link.replace(work / "latest")
        except OSError:
            target.rename(version)
            raise
    finally:
        if not target.exists():
            link.unlink(missing_ok=True)
