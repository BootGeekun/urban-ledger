"""Carry a verified routine update onto a newer, independently changed base."""

import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from project_history_review import ORIGINALS, PDF_NAME, PUBLISHED, SNAPSHOT
from project_history_index import INDEXES
from project_sources import COLLECTOR_DOMAINS
from annual_property_paths import permitted as annual_path
from source_registry import ANNUAL_PROPERTY
from source_update_pr import SHA, SOURCE_INPUTS, SOURCE_PATHS, TABLE_UPDATES, UpdateError, git, review_commit, sha
from table_archive import ledger
from table_sources import table_path


TABLE_OWNERS = {ledger(source).as_posix(): source for source in TABLE_UPDATES}


class UnsafeRefresh(ValueError):
    """The original data change cannot safely be carried forward."""


def _git(*args, index=None, input=None):
    env = {**os.environ, "GIT_NO_LAZY_FETCH": "1"}
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    try:
        return git("--no-replace-objects", *args, input=input, env=env)
    except UpdateError:
        raise UnsafeRefresh("Could not read or build the refresh from local Git objects") from None


def _commits(*revisions):
    if not all(isinstance(revision, str) and SHA.fullmatch(revision) for revision in revisions):
        raise UnsafeRefresh("Invalid refresh revision")
    objects = _git("cat-file", "--batch-check=%(objecttype)",
                   input=("\n".join(revisions) + "\n").encode())
    if objects != b"commit\n" * len(revisions):
        raise UnsafeRefresh("Refresh revisions must be local Git commits")


def _delta(before, after, paths=()):
    return _git("diff-tree", "--raw", "--no-abbrev", "--no-commit-id", "--no-renames", "--no-relative",
                "--ignore-submodules=none", "-r", "-z", before, after, "--", *paths)


def _entries(raw):
    fields = iter(raw.removesuffix(b"\0").split(b"\0")) if raw else iter(())
    for meta, path in zip(fields, fields, strict=True):
        old_mode, new_mode, _, blob, status = meta[1:].split()
        yield old_mode, new_mode, blob, status, path


def _owners(path, status=b"M"):
    # Only an existing receipt can be extended. Never carry raw tables out
    # of the temporary collection patch, even under a registered raw prefix.
    if path in TABLE_OWNERS:
        return {TABLE_OWNERS[path]} if status == b"M" else set()
    if table_path(path) or any(part.startswith(".") for part in path.split("/")):
        return set()
    directory, _, name = path.rpartition("/")
    parent, _, collector = directory.rpartition("/")
    if collector in COLLECTOR_DOMAINS and (
        (parent == PUBLISHED and SNAPSHOT.fullmatch(name)) or
        (parent == INDEXES and name == "current.json") or
        (parent == ORIGINALS and PDF_NAME.fullmatch(name))
    ):
        return {collector}
    # New immutable gzipped extracts and ward PDFs belong only to their exact collector.
    if name.endswith((".json.gz", ".pdf")):
        return {source for source in ANNUAL_PROPERTY if annual_path(source, path, added=True)}
    if name.endswith((".csv", ".json", ".xls", ".xlsx", ".xls.xz", ".zip")):
        return {source for source, prefixes in SOURCE_PATHS.items() if path.startswith(prefixes)}
    return set()


def _checked_delta(source, old_base, old_head, new_base):
    if not isinstance(source, str) or (source not in SOURCE_PATHS and source not in COLLECTOR_DOMAINS):
        raise UnsafeRefresh("Unknown refresh source")
    _commits(old_base, old_head, new_base)
    if old_base == new_base or _git("merge-base", old_base, new_base) != (old_base + "\n").encode():
        raise UnsafeRefresh("The verified base is not an ancestor of the new base")
    main_changes = _delta(old_base, new_base)
    if not main_changes:
        raise UnsafeRefresh("The new base has no data changes")
    domain = COLLECTOR_DOMAINS.get(source)
    for old_mode, new_mode, _, status, path in _entries(main_changes):
        owners = _owners(os.fsdecode(path), status)
        if (not owners or source in owners or
                (domain is not None and any(COLLECTOR_DOMAINS.get(owner) == domain for owner in owners)) or
                {old_mode, new_mode} - {b"000000", b"100644"}):
            raise UnsafeRefresh("The new base changed related or unrecognized files")
    inputs = SOURCE_INPUTS.get(source)
    if inputs and _delta(old_base, new_base, inputs):
        raise UnsafeRefresh("The new base changed inputs to the verified source")

    candidate = _delta(old_base, old_head)
    if not candidate:
        raise UnsafeRefresh("The verified commit has no data changes")
    for old_mode, new_mode, _, status, path in _entries(candidate):
        if (status not in (b"A", b"M") or old_mode not in (b"000000", b"100644") or new_mode != b"100644" or
                source not in _owners(os.fsdecode(path), status)):
            raise UnsafeRefresh("The verified commit contains unsupported paths or file changes")
    return candidate


def _commit_parts(commit):
    header, _, message = _git("cat-file", "commit", commit).partition(b"\n\n")
    parents = [line.removeprefix(b"parent ") for line in header.split(b"\n") if line.startswith(b"parent ")]
    return parents, message


def _message(source, old_base, old_head, new_base):
    _, message = _commit_parts(old_head)
    try:
        subject, _, body = message.decode().partition("\n")
    except UnicodeDecodeError:
        raise UnsafeRefresh("The verified commit message is unreadable") from None
    trailer = body.rstrip("\n").rpartition("\n")[2]
    if not subject.strip() or subject.startswith("Routine-Refresh:"):
        raise UnsafeRefresh("The verified commit has an invalid subject")
    if source in COLLECTOR_DOMAINS:
        if trailer != f"Project-Collection: {source} complete":
            raise UnsafeRefresh("The verified commit is missing its project collection trailer")
    else:
        match = re.fullmatch(rf"Source-Update: {source} ([0-9a-f]{{64}}) {old_base}(?: [0-9a-f]{{40}})?", trailer)
        if not match:
            raise UnsafeRefresh("The verified commit is missing its source revision trailer")
        trailer = f"Source-Update: {source} {match[1]} {new_base} {old_head}"
    return f"{subject}\n\nRoutine-Refresh: {old_head} {new_base}\n{trailer}\n"


def verify_step(source: str, old_base: str, old_head: str, new_base: str, new_head: str) -> None:
    """Raise UnsafeRefresh unless this commit exactly carries the verified change."""
    candidate = _checked_delta(source, old_base, old_head, new_base)
    _commits(new_head)
    parents, message = _commit_parts(new_head)
    if parents != [old_head.encode(), new_base.encode()]:
        raise UnsafeRefresh("The refresh commit has unexpected parents")
    if _delta(new_base, new_head) != candidate:
        raise UnsafeRefresh("The refresh commit changed the verified data delta")
    if message != _message(source, old_base, old_head, new_base).encode():
        raise UnsafeRefresh("The refresh commit has an unexpected message")


def prepare_commit(source: str, old_base: str, old_head: str, new_base: str) -> str:
    """Return a refresh commit SHA without changing the current checkout or refs."""
    candidate = _checked_delta(source, old_base, old_head, new_base)
    message = _message(source, old_base, old_head, new_base)
    entries = b"".join(mode + b" " + blob + b"\t" + path + b"\0"
                       for _, mode, blob, _, path in _entries(candidate))
    with TemporaryDirectory() as temp:
        index = Path(temp) / "index"
        _git("read-tree", "--no-sparse-checkout", new_base, index=index)
        _git("update-index", "-z", "--index-info", index=index, input=entries)
        tree = sha(_git("write-tree", "--missing-ok", index=index))
    if _delta(new_base, tree) != candidate:
        raise UnsafeRefresh("The refresh tree changed the verified data delta")
    try:
        return review_commit(new_base, tree, message, old_head)
    except UpdateError:
        raise UnsafeRefresh("Could not create the refresh commit") from None
