"""Follow the public ledger's main ref without running any code fetched from it."""
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
from tempfile import TemporaryDirectory

from insights.inputs import digest


DATA = ("data/raw/development-discovery", "data/published/project-history", "data/published/project-history-index",
        "data/published/resident-registry", "data/published/census-small-areas")
REMOTE = "https://github.com/BootGeekun/urban-ledger.git"
TIP = "refs/remotes/origin/main"
GIT = ("git", "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=")
LIMIT = 512 * 1024 * 1024


def child_env():
    # No OpenAI key, GitHub tokens, shell hooks or Node preload scripts.
    return {k: v for k, v in os.environ.items() if k in
            ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR", "GIT_SSL_CAINFO")} | {
        "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1",
    }


def git(root, *args):
    env = child_env()
    if args[0] == "fetch":
        env.update({k: v for k, v in os.environ.items() if k.lower() in ("https_proxy", "http_proxy", "all_proxy", "no_proxy")})
    return subprocess.check_output([*GIT, *args], cwd=root, env=env, timeout=180,
                                   stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL).strip()


def snapshot(root, *, trial=False, paid=False):
    if not trial:
        if git(root, "remote", "get-url", "origin").decode() not in (
                REMOTE, REMOTE.removesuffix(".git"), "git@github.com:BootGeekun/urban-ledger.git"):
            raise ValueError("Use a checkout of BootGeekun/urban-ledger")
        # No pull, merge, PR payload or runner-supplied checkout. Refresh even
        # when GitHub did not emit a push event after a bot merge.
        git(root, "fetch", "--no-write-fetch-head", "--no-tags", "--no-recurse-submodules",
            REMOTE, "refs/heads/main:" + TIP)
    revision = git(root, "rev-parse", "--verify", ("HEAD" if trial else TIP) + "^{commit}").decode()
    if not re.fullmatch("[a-f0-9]{40}", revision):
        raise ValueError("Missing adopted data")
    if paid:
        # A dedicated, reviewed installation can stay pinned across data-only
        # commits. Changes to any script require updating the installation.
        if (trial or git(root, "rev-parse", "HEAD:scripts") != git(root, "rev-parse", revision + ":scripts")
                or git(root, "status", "--porcelain", "--untracked-files=all", "--", "scripts")):
            raise ValueError("Check the new main programs before any further paid runs")
        git(root, "merge-base", "--is-ancestor", "HEAD", revision)
    folders = git(root, "ls-tree", revision, "--", *DATA).decode().splitlines()
    if (len(folders) != len(DATA) or any(not line.startswith("040000 tree ") for line in folders)
            or {line.split("\t")[-1] for line in folders} != set(DATA)):
        raise ValueError("Incomplete project history")
    return revision, digest(folders)


def unpack(stream, target):
    remaining = LIMIT
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for item in archive:
            path = PurePosixPath(item.name)
            if path.is_absolute() or ".." in path.parts or ".git" in path.parts:
                raise ValueError("Unexpected project history path")
            if item.isdir():
                continue
            if (not item.isreg() or not any(path.is_relative_to(d) for d in DATA)
                    or path.suffix not in (".json", ".pdf") or item.mode & 0o111
                    or item.size < 1 or item.size > remaining):
                raise ValueError("Unexpected project history entry")
            remaining -= item.size
            file = target / path
            file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with archive.extractfile(item) as source, file.open("xb") as destination:
                shutil.copyfileobj(source, destination)


@contextmanager
def materialize(root, revision, work):
    # A newly created directory contains only regular data files, never hooks,
    # checked-out scripts, environment files, symlinks or local modifications.
    with TemporaryDirectory(dir=work) as directory:
        target = Path(directory)
        with subprocess.Popen([*GIT, "archive", "--format=tar", revision, "--", *DATA], cwd=root, env=child_env(),
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL) as proc:
            try:
                unpack(proc.stdout, target)
                while proc.stdout.read(65536):
                    pass
                if proc.wait(timeout=60):
                    raise ValueError("Incomplete project data archive")
            finally:
                if proc.poll() is None:
                    proc.kill()
        yield target


def implementation(ledger, app):
    # Include the reader: fixing a display bug should not require a new data
    # observation or a new vote. Ignore Python and Vite caches.
    def version(root, folders, files):
        paths = [root / file for file in files]
        for folder in folders:
            paths.extend(p for p in (root / folder).rglob("*")
                         if p.suffix in (".py", ".tsx", ".ts", ".js", ".mjs", ".css", ".svg", ".png", ".json"))
        return digest([(str(p.relative_to(root)), sha256(p.read_bytes()).hexdigest()) for p in sorted(set(paths))])
    return digest([version(ledger, ["scripts"], []),
                   version(app, ["src"], ["scripts/build-project-review.mjs", "package-lock.json"])])
