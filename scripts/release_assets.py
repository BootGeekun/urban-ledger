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


class TruncatedAsset(ValueError):
    """A response ended before reaching its pinned size."""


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
            if not block:
                raise TruncatedAsset("truncated asset")
            require(len(block) <= remaining, "oversized asset")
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
        require(self._token and self._permit == (target, blob, label), "no upload permit")
        self._permit = None
        query = urlencode({"name": blob.name, "label": label})
        path = f"/repos/{target.repository}/releases/{target.releaseId}/assets?{query}"
        with self._request(path, data=stream, size=blob.size) as response:
            require(response.status == 201, "unexpected upload status")
            return json.load(response)


class Release:
    """A checked snapshot for one short operation. Re-list on each new operation."""

    def __init__(self, target, transport, *, read_names=()):
        self.target, self.http = target, transport
        self.repo = f"/repos/{target.repository}"
        self.endpoint = f"{self.repo}/releases/{target.releaseId}"
        self.refresh(read_names=read_names)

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
        return release

    def listed(self, detail, read_names):
        # GitHub embeds uploaded assets on the Release response. For reads only,
        # use that snapshot when all requested names occur. Writers always enumerate.
        embedded = detail.get("assets")
        if read_names and isinstance(embedded, list) and set(read_names) <= {r["name"] for r in embedded}:
            yield from embedded
            return
        for page in range(1, MAX_ASSETS // 100 + 2):
            rows = self.http.get(f"{self.endpoint}/assets?per_page=100&page={page}")
            require(isinstance(rows, list) and len(rows) <= 100, "invalid asset list")
            yield from rows
            if len(rows) < 100:
                return
        raise ValueError("incomplete asset inventory")

    def refresh(self, *, read_names=()):
        items, ids = {}, set()
        detail = self.identity()
        for row in self.listed(detail, read_names):
            name, asset_id = row["name"], row["id"]
            require(isinstance(name, str) and name and _id(asset_id) and asset_id not in ids
                    and name not in items, "ambiguous asset inventory")
            items[name] = row
            ids.add(asset_id)
            require(len(items) <= MAX_ASSETS, "too many assets")
        self.assets = items
        self.detail = detail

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
        """A single upload uses the same integrity checks as a batch."""
        return self.append_batch([(blob, label, path, pinned_id)])[blob.name]

    def append_batch(self, requests, *, authorize=None, credit=None, pause=None):
        """One permit per POST. Read back every file, with shared inventory checks on either side."""
        requests = list(requests)
        self.refresh()
        names, labels = set(), set()
        for data, title, _, expected in requests:
            require(isinstance(title, str) and title and title.isprintable(), "invalid label")
            require(data.name not in names and title not in labels, "ambiguous batch")
            names.add(data.name)
            labels.add(title)
            existing = self.assets.get(data.name)
            if expected is not None:
                require(_id(expected) and existing and existing["id"] == expected, "pinned asset lost or replaced")
            if existing:
                self.checked_asset(data, existing["id"])
                require(existing.get("label") == title, "unexpected stored label")
            require(not any(row["name"] != data.name and row.get("label") == title
                            for row in self.assets.values()), "another asset already has this label")
        require(len(names | self.assets.keys()) <= MAX_ASSETS, "release full")

        result = {}
        writes = 0
        for data, title, path, expected in requests:
            row = self.assets.get(data.name)
            if row:
                require(row.get("label") == title and (expected is None or row["id"] == expected),
                        "stored attachment changed")
                result[data.name] = self.checked_asset(data, row["id"])["id"], "reused"
                continue
            require(expected is None, "pinned asset lost or replaced")
            if writes and pause:
                pause()
            with TemporaryFile() as copy:
                with path.open("rb") as source:
                    data.copy(source, copy)
                copy.seek(0)
                detail = self.identity(writing=True)
                if credit is not None:
                    require(detail["body"].replace("\r\n", "\n").strip() == credit,
                            "release attribution changed")
                client = authorize(data, title) if authorize else self.http
                try:
                    row = client.post(self.target, data, title, copy)
                except (OSError, HTTPException, json.JSONDecodeError) as error:
                    # A timeout, 422 or 502 is not permission for a second POST.
                    self.refresh()
                    row = self.assets.get(data.name)
                    if not row:
                        raise ValueError("upload unconfirmed") from error
                    self.checked_asset(data, row["id"])
                    outcome = "reconciled"
                else:
                    outcome = "uploaded"
                require(_id(row["id"]) and row["name"] == data.name and row.get("label") == title
                        and row["state"] == "uploaded" and row["size"] == data.size
                        and row["digest"] == "sha256:" + data.sha256, "unexpected upload receipt")
                result[data.name] = row["id"], outcome
                writes += 1
        if writes:
            self.refresh()
        for data, _, _, _ in requests:
            with TemporaryFile() as sink:
                self.download(data, result[data.name][0], sink)
        self.refresh()
        for data, title, _, _ in requests:
            number = result[data.name][0]
            asset = self.checked_asset(data, number)
            require(asset.get("label") == title and not any(
                row["id"] != number and row.get("label") == title for row in self.assets.values()
            ), "review changed or concurrent labels")
        return result
