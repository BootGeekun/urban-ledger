"""Check one LIFULL monthly source, retain relative indicators and submit a data patch."""

import argparse
from datetime import date
from hashlib import sha256
from html.parser import HTMLParser
from http.client import IncompleteRead
import json
from pathlib import Path
import re
from subprocess import CalledProcessError
from unicodedata import normalize
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from check_urban_redevelopment_sources import NoRedirect
from lifull_workbook import MAX_WORKBOOK_BYTES, PendingMonth, extract
from prepare_housing_starts_update import make_patch
from publish_lifull_condo_response import (
    ALIAS, ARTICLE, DATASET, ETAG, NEWS, PUBLISHED, RAW, ROOT, STORAGE, check_dates, digest, observation_path,
    read_json, rebuild, release, validate, write,
)
from publish_retail_rent import json_bytes
from source_update_errors import (
    LocalUpdateError, RetrySource, TRANSPORT_ERRORS, fail, source_transport, validate_source,
)


REPORT = re.compile(r"LIFULLHOME['’]Sマーケットレポート(20[0-9]{2})年(1[0-2]|0?[1-9])月")
BANNER = "【中古価格動向】"
DEFINITIONS = (
    "ユーザーが不動産会社に問合せた物件（反響物件）データを月次で集計",
    "Excelデータは下記から無料でダウンロードできます",
)
TARGET = "LIFULLHOME'Sで登録・公開された居住用中古区分マンション、居住用中古一戸建て"
LAYOUTS = (
    "ファミリータイプ：2DK、2LDK、3K、3DK、3LDK～",
    "シングルタイプ：ワンルーム、1K、1DK、1LDK、2K",
)
RESTRICTIONS = re.compile(
    r"禁止|転載|許諾|利用制限|許可|無断|掲載停止|取り?下げ|公開終了|閲覧に限|不可(?!欠)|個人利用|再利用|複製|"
    r"申請|営利|商用|営業目的|自動(?:的な)?(?:取得|収集|アクセス)|スクレイピング|利用規約|personaluseonly",
    re.IGNORECASE,
)
# Reviewed 2026-11 download explanation and the optional correction note
# following its URL. A new condition must be checked before fetching the file.
NOTICE_START = "LIFULLHOME'Sマーケットレポートとは"
NOTICE_END = "[ファミリータイプ]中古マンション価格動向"
NOTICE_HASH = "a89569fdd7c67164afc185f8554ef12c359a5d2d31632cd636d64310b6ed81d5"
ERRATA_HASH = "e60d699be1efc653c6162f08b7d128a0d9388f2988fe563a8c24bd8840c6776b"


class NewsPage(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.links, self.titles, self.dates, self.content = [], [], [], []
        self.buffers = {}
        self.ignored = False
        self.article_start = self.article_end = None
        self.feed(body.decode("utf-8"))
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.ignored = True
        metadata = dict(attrs)
        classes = (metadata.get("class") or "").split()
        if self.article_start is None and (tag == "h1" or "newsArticle" in classes):
            self.article_start = len(self.content)
        if (self.article_start is not None and self.article_end is None
                and (tag == "footer" or "relatedNews" in classes)):
            self.article_end = len(self.content)
        if tag in ("a", "h1") or tag == "p" and "day" in classes:
            self.buffers[tag] = (metadata.get("href") or "", [])

    def handle_data(self, data):
        if not self.ignored:
            part = "".join(data.split())
            self.content.append(part)
            for _, text in self.buffers.values():
                text.append(part)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.ignored = False
        if tag not in self.buffers:
            return
        link, text = self.buffers.pop(tag)
        if tag == "a":
            self.links.append((link, "".join(text)))
        else:
            (self.titles if tag == "h1" else self.dates).append("".join(text))


def _month(title):
    matches = REPORT.findall(title)
    if len(matches) != 1:
        raise ValueError("Expected a single LIFULL month in the report title")
    year, month = matches[0]
    return f"{year}-{int(month):02}"


def latest(body):
    releases = {}
    for url, title in NewsPage(body).links:
        if BANNER not in title or not REPORT.search(title):
            continue
        month = _month(title)
        if not ARTICLE.fullmatch(url) or month in releases and releases[month] != url:
            raise ValueError("Unexpected or duplicate LIFULL report link")
        releases[month] = url
    if not releases:
        raise ValueError("No LIFULL monthly resale announcement in the official index")
    through = max(releases)
    return through, releases[through]


def announcement(body, through):
    page = NewsPage(body)
    content = page.content[page.article_start:page.article_end]
    text = "".join(content)
    intro, _, remaining = text.partition(NOTICE_START)
    section, end_marker, _ = remaining.partition(NOTICE_END)
    notice, link, note = section.partition(ALIAS)
    if (len(page.titles) != 1 or BANNER not in page.titles[0] or not REPORT.search(page.titles[0])
            or _month(page.titles[0]) != through or len(page.dates) != 1
            or any(f"{year}-{int(month):02}" != through for year, month in REPORT.findall(intro))
            or any(phrase not in text for phrase in DEFINITIONS)
            or any(content.count(line) != 1 for line in (TARGET, *LAYOUTS))
            or RESTRICTIONS.search(normalize("NFKC", text)) or text.count(NOTICE_START) != 1
            or not end_marker or not link or sha256(notice.encode()).hexdigest() != NOTICE_HASH
            or note and sha256(note.encode()).hexdigest() != ERRATA_HASH
            or [url for url, _ in page.links if "marketreport_monthly.xlsx" in url] != [ALIAS]):
        raise ValueError("LIFULL report title, definitions or public download changed")
    if not re.fullmatch(r"[0-9]{4}\.[0-9]{1,2}\.[0-9]{1,2}", page.dates[0]):
        raise ValueError("Unrecognized LIFULL announcement date")
    announced = date(*map(int, page.dates[0].split("."))).isoformat()
    check_dates(through, announced)
    return announced


def fetch(url, etag=None):
    """No ambient redirects. Only the pinned public workbook alias may issue a redirect."""
    storage = bool(STORAGE.fullmatch(url))
    if not (url in (NEWS, ALIAS) or ARTICLE.fullmatch(url) or storage):
        raise ValueError("Unexpected LIFULL source origin")
    headers = {"User-Agent": "urban-ledger-monthly-indicators/1.0", "Accept-Encoding": "identity",
               "Cache-Control": "no-cache"}
    if etag:
        if not storage or not ETAG.fullmatch(etag):
            raise ValueError("Unexpected LIFULL entity tag")
        headers["If-None-Match"] = etag
    try:
        response = build_opener(NoRedirect()).open(Request(url, headers=headers), timeout=45)
    except HTTPError as error:
        if error.code == 304 and etag:
            error.close()
            return None, etag
        if error.code == 302 and url == ALIAS:
            error.close()
            locations = error.headers.get_all("Location", [])
            if len(locations) != 1 or not STORAGE.fullmatch(locations[0]):
                raise ValueError("Unapproved LIFULL workbook target") from None
            return locations[0], None
        raise
    limit = MAX_WORKBOOK_BYTES if storage else 2 * 1024**2
    with response:
        length = response.headers.get("Content-Length")
        if (url == ALIAS or response.status != 200 or response.geturl() != url
                or response.headers.get("Content-Encoding", "identity").lower() != "identity"
                or length is not None and (not re.fullmatch("[0-9]{1,8}", length) or int(length) > limit)):
            raise ValueError("Unexpected LIFULL response")
        body = response.read(limit + 1)
        if length is not None and len(body) < int(length):
            raise IncompleteRead(body, int(length) - len(body))
        if not 0 < len(body) <= limit or length is not None and len(body) != int(length):
            raise ValueError("Unexpected LIFULL response size")
        header = response.headers.get("ETag", "")
        return body, header if ETAG.fullmatch(header) else None


def observe(prior, get=fetch, *, bootstrap=False):
    # The scheduled check has only the manifest. No paid APIs, no listing pages.
    if bootstrap:
        if prior is not None:
            raise LocalUpdateError("Never overwrite a retained LIFULL ledger")
        prior = {"schema": "1", "dataset": DATASET, "workbookUrl": ALIAS, "editions": [], "withdrawn": False}
        previous = None
    else:
        previous = validate(prior)
    unchanged = {"changed": False, "revision": digest(prior)}
    if prior["withdrawn"]:
        return {**unchanged, "withdrawn": True}, None
    with source_transport(), validate_source():
        through, url = latest(get(NEWS)[0])
        announced = announcement(get(url)[0], through)
        if previous and (previous["through"] > through or previous["announcedOn"] > announced):
            raise ValueError("The LIFULL report moved backwards")
        target = get(ALIAS)[0]
        same_report = (previous and previous["sourceUrl"] == url and previous["through"] == through
                       and previous["announcedOn"] == announced)
        same = same_report and previous["storageUrl"] == target
        body, tag = get(target, previous["etag"] if same else None)
        if body is None:
            if same and previous["etag"]:
                return unchanged, None
            raise ValueError("Missing LIFULL workbook")
        fingerprint = sha256(body).hexdigest()
        if previous and previous["sourceSha256"] == fingerprint:
            if not same_report:
                raise RetrySource("LIFULL announcement and download changed at different times")
            return unchanged, None
        try:
            indicators = extract(body, through)
        except PendingMonth as error:
            raise RetrySource(str(error)) from error
        observed = {"through": through, "sourceSha256": fingerprint, **indicators}
        entry = {"through": through, "sourceUrl": url, "announcedOn": announced, "sourceSha256": fingerprint,
                 "storageUrl": target, "etag": tag, "workbookBytes": len(body), "observationSha256": digest(observed)}
        manifest = {**prior, "editions": [*prior["editions"], entry]}
        validate(manifest)
        files = {PUBLISHED / name: body for name, body in release(manifest, observed).items()}
        files[RAW / "manifest.json"] = json_bytes(manifest)
        files[observation_path(entry)] = json_bytes(observed)
        return {"changed": True, "revision": digest(manifest)}, files


def verify(repo):
    files = rebuild(repo)
    folder = repo / PUBLISHED
    found = {str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file() or p.is_symlink()}
    if (found != files.keys() or any((folder / name).is_symlink() or (folder / name).read_bytes() != value
                                      for name, value in files.items())):
        raise LocalUpdateError("Existing LIFULL indicators differ from retained observations")


def prepare(repo, stage, plan, *, get=fetch):
    verify(repo)
    actual, files = observe(read_json(repo / RAW / "manifest.json"), get)
    if actual != plan or not actual["changed"]:
        raise RetrySource("The LIFULL release changed between check and preparation")
    write(stage, files)
    return list(files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--offline", action="store_true")
    mode.add_argument("--plan", type=Path)
    mode.add_argument("--initial-output", type=Path, help="Build the first snapshot in a new directory for review")
    parser.add_argument("--expected-revision")
    parser.add_argument("--patch", type=Path)
    args = parser.parse_args()
    try:
        if args.offline:
            verify(ROOT)
        elif args.initial_output:
            if args.initial_output.exists():
                raise LocalUpdateError("Use a new directory for the initial snapshot")
            plan, files = observe(None, bootstrap=True)
            write(args.initial_output, files)
            print(json.dumps(plan))
        elif args.check:
            plan, _ = observe(read_json(ROOT / RAW / "manifest.json"))
            print(json.dumps(plan))
        else:
            plan = json.loads(args.plan.read_bytes())
            if not args.patch or plan["changed"] is not True or args.expected_revision != plan["revision"]:
                raise LocalUpdateError("Missing patch or mismatched LIFULL revision")
            make_patch(ROOT, plan, args.patch, prepare_source=prepare)
    except (OSError, KeyError, TypeError, ValueError, CalledProcessError, *TRANSPORT_ERRORS) as error:
        fail(parser, error)


if __name__ == "__main__":
    main()
