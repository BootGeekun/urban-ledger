"""Bounded public downloads. Only the GitHub metadata API receives the optional token."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

from land_archive import LAND
from land_sources import check
from release_assets import GitHub, Release, TruncatedAsset, _NoRedirect


class Snapshot:
    """All groups share one archive repository. Cache only its identity for ONE pass."""

    def __init__(self, github):
        self.github = github
        self.repo = None

    def get(self, path):
        if path != f"/repos/{LAND.repository}":
            return self.github.get(path)
        if self.repo is None:
            self.repo = self.github.get(path)
        return self.repo


def download(target, data, path):
    """Do not consume a REST API request for each public file or log a signed URL."""
    check(target.repository == LAND.repository and target.visibility == "public" and not target.draft,
          "expected a public urban-ledger archive")
    url = f"https://github.com/{target.repository}/releases/download/{target.tag}/{data.name}"
    opener = build_opener(_NoRedirect)
    for attempt in range(3):
        try:
            try:
                response = opener.open(Request(url), timeout=90)
            except HTTPError as error:
                error.close()
                if error.code != 302:
                    raise
                location = error.headers.get("Location", "")
                parsed = urlsplit(location)
                check(parsed.scheme == "https" and parsed.netloc in {
                    "release-assets.githubusercontent.com", "objects.githubusercontent.com"
                } and not parsed.fragment, "unexpected public download redirect")
                response = opener.open(Request(location), timeout=90)
            with response, path.open("wb") as output:
                check(response.status == 200, "unexpected public download status")
                data.copy(response, output)
            return
        except HTTPError as error:
            error.close()
            if error.code not in (408, 429, 500, 502, 503, 504) or attempt == 2:
                raise OSError(f"download HTTP {error.code}") from None
        except (OSError, HTTPException, TruncatedAsset):
            if attempt == 2:
                raise OSError("interrupted public download") from None
        time.sleep(2 ** (attempt + 1))


def confirm(requests, client):
    lookup = Snapshot(client)
    by_release = {}
    for target, data, row in requests:
        by_release.setdefault(target, []).append((data, row["assetId"]))
    for target, selected in by_release.items():
        release = Release(target, lookup, read_names={data.name for data, _ in selected})
        for data, number in selected:
            release.checked_asset(data, number)


def fetch(batch, requests, *, client=None):
    """Verify the attachment identity before and after each public batch; verify every byte in transit."""
    if not requests:
        return

    def get_file(request):
        target, data, row = request
        try:
            download(target, data, batch / row["path"])
        except (ValueError, OSError) as exc:
            raise ValueError(f"Release asset {row['assetId']} ({row['path']}): {exc}") from exc

    client = client or GitHub()
    confirm(requests, client)
    # Revised snapshots can refer to the same immutable bytes in several directories.
    unique, copies = {}, []
    for request in requests:
        target, data, row = request
        first = unique.setdefault((target, data, row["assetId"]), request)
        if first is not request:
            copies.append((data, first[2]["path"], row["path"]))
    with ThreadPoolExecutor(max_workers=4) as pool:
        for _ in pool.map(get_file, unique.values()):
            pass
    for data, original, duplicate in copies:
        with (batch / original).open("rb") as stream, (batch / duplicate).open("xb") as out:
            data.copy(stream, out)
    confirm(requests, client)
