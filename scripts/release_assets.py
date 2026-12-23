"""Read a pinned GitHub Release. No tag management, publish, rename, replace or delete.

The only write operation is a single, explicitly enabled asset POST. A caller must
supply the approved target and content. Authentication is never read from a checkout.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from http.client import HTTPException
import json
import re
from tempfile import TemporaryFile
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


MAX_BYTES = 2**31  # GitHub requires each asset to be under 2 GiB.
MAX_ASSETS = 1000
BLOCK = 1024 * 1024


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _id(value):
    return type(value) is int and value > 0


@dataclass(frozen=True)
class Target:
    repository: str
    repositoryId: int
    releaseId: int
    commit: str
    tag: str
    title: str
    draft: bool
    visibility: str

    def __post_init__(self):
        require(re.fullmatch(r"BootGeekun/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", self.repository)
                and _id(self.repositoryId) and _id(self.releaseId)
                and re.fullmatch(r"[0-9a-f]{40}", self.commit)
                and re.fullmatch(r"raw-[a-z0-9-]+", self.tag)
                and self.title and type(self.draft) is bool
                and self.visibility in ("public", "private"), "invalid release pin")


@dataclass(frozen=True)
class Blob:
    sha256: str
    size: int
    extension: str

    def __post_init__(self):
        require(re.fullmatch(r"[0-9a-f]{64}", self.sha256) and _id(self.size)
                and self.size < MAX_BYTES and re.fullmatch(r"[.][a-z0-9]{1,8}", self.extension),
                "invalid asset digest, size or suffix")

    @property
    def name(self):
        return self.sha256 + self.extension

    def copy(self, source, destination):
        h = hashlib.sha256()
        remaining = self.size
        while remaining:
            block = source.read(min(BLOCK, remaining))
            require(block and len(block) <= remaining, "truncated or oversized asset")
            h.update(block)
            destination.write(block)
            remaining -= len(block)
        require(not source.read(1), "oversized asset")
        require(h.hexdigest() == self.sha256, "asset digest mismatch")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHub:
    """An optional live transport. Public GETs require no credential."""

    def __init__(self, *, token=None, permit=None):
        self._opener = build_opener(_NoRedirect)
        self._token = token
        self._permit = permit  # (Target, Blob, exact display label), one request only.

    def _request(self, path, *, binary=False, data=None, size=None):
        host = "api.github.com" if data is None else "uploads.github.com"
        headers = {"Accept": "application/octet-stream" if binary else "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "urban-ledger-land-archive"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if data is not None:
            headers.update({"Content-Type": "application/octet-stream", "Content-Length": str(size)})
        request = Request("https://" + host + path, data=data, headers=headers)
        try:
            return self._opener.open(request, timeout=90)
        except HTTPError as error:
            error.close()
            if not (binary and error.code == 302):
                raise OSError(f"GitHub HTTP {error.code}") from None
            location = error.headers.get("Location", "")
        # The octet-stream endpoint can redirect to a short-lived signed URL.
        # Signed parameters and Authorization must never travel together.
        target = urlsplit(location)
        require(target.scheme == "https" and target.netloc in {
            "release-assets.githubusercontent.com", "objects.githubusercontent.com",
        } and not target.fragment, "unexpected asset redirect")
        try:
            return self._opener.open(Request(location), timeout=90)
        except HTTPError as error:
            error.close()
            raise OSError(f"asset download HTTP {error.code}") from None

    def get(self, path):
        with self._request(path) as response:
            require(response.status == 200, "unexpected metadata status")
            return json.load(response)

    def open(self, target, asset_id):
        return self._request(f"/repos/{target.repository}/releases/assets/{asset_id}", binary=True)

    def post(self, target, blob, label, stream):
        require(target.draft and self._token and self._permit == (target, blob, label), "no draft upload permit")
        self._permit = None
        query = urlencode({"name": blob.name, "label": label})
        path = f"/repos/{target.repository}/releases/{target.releaseId}/assets?{query}"
        with self._request(path, data=stream, size=blob.size) as response:
            require(response.status == 201, "unexpected upload status")
            return json.load(response)


class Release:
    """A checked snapshot for one short operation. Re-list on each new operation."""

    def __init__(self, target, transport):
        self.target, self.http = target, transport
        self.repo = f"/repos/{target.repository}"
        self.endpoint = f"{self.repo}/releases/{target.releaseId}"
        self.refresh()

    def identity(self, *, writing=False):
        t = self.target
        repo = self.http.get(self.repo)
        require(_id(repo["id"]) and repo["id"] == t.repositoryId and repo["full_name"] == t.repository
                and repo["visibility"] == t.visibility, "repository changed")
        release = self.http.get(self.endpoint)
        require(_id(release["id"]) and release["id"] == t.releaseId and release["tag_name"] == t.tag
                and release["name"] == t.title and release["draft"] is t.draft
                and release["prerelease"] is False, "release changed")
        if writing:
            require(release.get("immutable") is False, "release not confirmed mutable")
        if t.draft:
            require(release["target_commitish"] == t.commit, "draft commit changed")
        else:
            # The archive uses a pinned lightweight tag. target_commitish is
            # not evidence of the target of an existing tag.
            ref = self.http.get(f"{self.repo}/git/ref/tags/{t.tag}")
            require(ref["ref"] == "refs/tags/" + t.tag and ref["object"]["type"] == "commit"
                    and ref["object"]["sha"] == t.commit, "tag changed")

    def refresh(self):
        self.identity()
        items, ids = {}, set()
        for page in range(1, MAX_ASSETS // 100 + 2):
            rows = self.http.get(f"{self.endpoint}/assets?per_page=100&page={page}")
            require(isinstance(rows, list) and len(rows) <= 100, "invalid asset list")
            for row in rows:
                name, asset_id = row["name"], row["id"]
                require(isinstance(name, str) and name and _id(asset_id) and asset_id not in ids
                        and name not in items, "ambiguous asset inventory")
                items[name] = row
                ids.add(asset_id)
            require(len(items) <= MAX_ASSETS, "too many assets")
            if len(rows) < 100:
                self.assets = items
                return
        raise ValueError("incomplete asset inventory")

    def checked_asset(self, blob, asset_id):
        row = self.assets.get(blob.name)
        require(row is not None and _id(asset_id) and row["id"] == asset_id
                and row["state"] == "uploaded" and _id(row["size"]) and row["size"] == blob.size
                and row["digest"] == "sha256:" + blob.sha256, "missing or inconsistent asset")
        return row

    def confirm(self, downloads):
        """Refresh the inventory once per batch, after streaming the last byte."""
        self.refresh()
        for blob, asset_id in downloads:
            self.checked_asset(blob, asset_id)

    def download(self, blob, asset_id, output):
        self.checked_asset(blob, asset_id)
        with self.http.open(self.target, asset_id) as response:
            require(response.status == 200, "unexpected download status")
            blob.copy(response, output)

    def append(self, blob, label, path, *, pinned_id=None):
        """No automatic retry. Even after a successful POST, independently read it back."""
        require(isinstance(label, str) and label and label.isprintable(), "invalid label")
        self.refresh()
        known = self.assets.get(blob.name)
        if pinned_id is not None:
            require(_id(pinned_id) and known and known["id"] == pinned_id, "pinned asset lost or replaced")
        outcome = "reused"
        if known is None:
            require(len(self.assets) < MAX_ASSETS, "release full")
            require(not any(row.get("label") == label for row in self.assets.values()),
                    "another asset already has this label")
            # Only upload from an exclusive temporary snapshot, never a mutable source path.
            with TemporaryFile() as copy:
                with path.open("rb") as source:
                    blob.copy(source, copy)
                copy.seek(0)
                self.identity(writing=True)
                failure = None
                try:
                    receipt = self.http.post(self.target, blob, label, copy)
                except (OSError, HTTPException, json.JSONDecodeError) as error:
                    failure = error
                    # 422/already_exists, 502/starter and a lost reply all require a new GET.
                    outcome = "reconciled"
                else:
                    require(_id(receipt["id"]) and receipt["name"] == blob.name, "unexpected upload receipt")
                    pinned_id = receipt["id"]
                    outcome = "uploaded"
            self.refresh()
            if failure and blob.name not in self.assets:
                raise ValueError("upload unconfirmed") from failure
        row = self.assets.get(blob.name)
        require(row is not None and (pinned_id is None or row["id"] == pinned_id), "upload unconfirmed")
        checked_id = row["id"]
        with TemporaryFile() as sink:
            self.download(blob, checked_id, sink)
        self.refresh()
        row = self.checked_asset(blob, checked_id)
        # Identity is the stored ID + bytes. Label inconsistencies block new
        # references for review, but do not prevent recovery of a proven version.
        require(row.get("label") == label and not any(
            r["id"] != row["id"] and r.get("label") == label for r in self.assets.values()
        ), "review changed or concurrent labels")
        return row["id"], outcome
