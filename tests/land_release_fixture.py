"""Offline GitHub REST fixtures. File content is private to the caller's temporary directory."""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import io
import json
from pathlib import Path
from threading import Lock
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from release_assets import GitHub, Target

TARGET = Target("BootGeekun/urban-ledger-local-fixture", 999, 101, "a"*40, "raw-land-price-surveys", "地価公示・都道府県地価調査", True, "private")


class Response(io.BytesIO):
    def __init__(self, data, status=200):
        super().__init__(json.dumps(data).encode())
        self.status = status


class Fixture:
    """Inject at the HTTP opener, not the storage layer. There is no network fallback."""

    def __init__(self, folder, target=TARGET):
        self.folder = Path(folder)
        self.folder.mkdir()
        self.target = target
        self.assets = []
        self.calls = []
        self.writes = []
        self.downloads = []
        self.lock = Lock()
        self.fault = None
        self.body = ""

    def client(self, blob=None, label=None):
        client = GitHub(token="fixture-only", permit=(self.target, blob, label) if blob else None)
        client._opener = self
        return client

    def seed(self, name, label, content):
        """A fixture response for a pre-existing file, not a permission decision."""
        number = len(self.assets) + 2001
        digest = sha256(content).hexdigest()
        item = dict(id=number, name=name, label=label, size=len(content), state="uploaded",
                    digest="sha256:" + digest)
        (self.folder / str(number)).write_bytes(content)
        self.assets.append(item)
        return item

    def open(self, request, *, timeout):
        url = urlsplit(request.full_url)
        method = request.get_method()
        t = self.target
        repo = f"/repos/{t.repository}"
        release = f"{repo}/releases/{t.releaseId}"
        self.calls.append((method, url.path, url.query))
        if url.netloc == "github.com":
            if method != "GET" or request.has_header("Authorization") or t.draft or t.visibility != "public":
                raise AssertionError("invalid public download")
            match, = [a for a in self.assets
                      if url.path == f"/{t.repository}/releases/download/{t.tag}/{a['name']}"]
            file = (self.folder / str(match["id"])).open("rb")
            file.status = 200
            return file
        if url.netloc == "release-assets.githubusercontent.com":
            if request.has_header("Authorization") or method != "GET":
                raise AssertionError("credential forwarded to redirect")
            file = (self.folder / url.path[1:]).open("rb")
            file.status = 200
            return file
        if request.get_header("Authorization") != "Bearer fixture-only":
            raise AssertionError("unexpected authorization")
        if method == "GET" and url.netloc == "api.github.com":
            if url.path == repo:
                return Response(dict(id=t.repositoryId, full_name=t.repository, visibility=t.visibility))
            if url.path == release:
                return Response(dict(id=t.releaseId, tag_name=t.tag, name=t.title, draft=t.draft,
                                     target_commitish=t.commit, prerelease=False, body=self.body, immutable=self.fault == "immutable"))
            if url.path == f"{repo}/git/ref/tags/{t.tag}":
                return Response(dict(ref="refs/tags/" + t.tag, object=dict(type="commit", sha=t.commit)))
            if url.path == release + "/assets":
                if self.fault == "list":
                    raise HTTPError(request.full_url, 503, "", {}, None)
                q = parse_qs(url.query)
                n = int(q.get("per_page", ["30"])[0])
                start = (int(q.get("page", ["1"])[0])-1) * n
                with self.lock:
                    return Response(self.assets[start:start+n])
            if url.path.startswith(repo + "/releases/assets/"):
                number = int(url.path.rsplit("/", 1)[-1])
                self.downloads.append(number)
                host = "other.invalid" if self.fault == "redirect" else "release-assets.githubusercontent.com"
                raise HTTPError(request.full_url, 302, "", {"Location": f"https://{host}/{number}?temporary"}, None)
        if (method == "POST" and url.path == release + "/assets" and url.netloc == "uploads.github.com"):
            query = parse_qs(url.query)
            name, label = query["name"][0], query["label"][0]
            data = request.data.read()
            if int(request.get_header("Content-length")) != len(data):
                raise AssertionError("incorrect streaming length")
            with self.lock:
                self.writes.append(name)
                if any(x["name"] == name for x in self.assets):
                    raise HTTPError(request.full_url, 422, "", {}, None)
                if self.fault == "not-sent":
                    raise TimeoutError("connection lost before upload")
                item = self.seed(name, label, data if self.fault != "starter" else b"")
                if self.fault == "timeout":
                    raise TimeoutError("reply lost")
                if self.fault == "starter":
                    item["state"] = "starter"
                    raise HTTPError(request.full_url, 502, "", {}, None)
                if self.fault == "race":
                    raise HTTPError(request.full_url, 422, "", {}, None)
                return Response(item, status=201)
        raise AssertionError(f"unexpected request {method} {url.path}")

    def published(self):
        self.target = replace(self.target, draft=False)
        return self.target
