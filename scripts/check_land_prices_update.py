"""Check for published MLIT L01 ZIPs and revisions without downloading them."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timezone
from email.utils import format_datetime, parsedate_to_datetime
from hashlib import sha256
from os import fsdecode
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

if __package__:
    from .source_update_errors import TRANSPORT_ERRORS, fail, source_transport, validate_source
else:
    from source_update_errors import TRANSPORT_ERRORS, fail, source_transport, validate_source


BASE = "https://nlftp.mlit.go.jp/"
NEWS = urljoin(BASE, "ksj_news.html")
CORRECTIONS = urljoin(BASE, "ksj_error.html")
RAW = Path(__file__).resolve().parents[1] / "data/raw/land-prices"
FIRST_YEAR = 2007
CURRENT_FIRST_YEAR = 2022
CATALOG_PATH = r"/ksj/gml/datalist/KsjTmplt-L01-(\d{4})\.html"
ARCHIVE_NAME = r"L01-\d{2}_GML\.zip"


class OfficialPage(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.rows = []
        self.row_links = []
        self.links = []
        self.row = None
        self.row_link_start = 0
        self.cell = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "tr":
            self.row, self.cell = [], None
            self.row_link_start = len(self.links)
        elif tag in {"td", "th"} and self.row is not None:
            self.cell = []
        elif tag == "br" and self.cell is not None:
            self.cell.append(" ")
        if attrs.get("href"):
            self.links.append(attrs["href"])
        onclick = attrs.get("onclick") or ""
        # The current catalog puts the download URL in a JavaScript button.
        if match := re.search(r"DownLd\(\s*'[^']+'\s*,\s*'[^']+'\s*,\s*'([^']+)'", onclick):
            self.links.append(match[1])

    def handle_endtag(self, tag):
        if tag in {"td", "th"} and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if self.row:
                self.rows.append(self.row)
                self.row_links.append(self.links[self.row_link_start:])
            self.row, self.cell = None, None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


def official_url(ref, base=BASE):
    url = urlsplit(urljoin(base, ref))
    if url.scheme != "https" or url.netloc != "nlftp.mlit.go.jp" or url.query or url.fragment:
        return None
    return BASE.rstrip("/") + re.sub(r"/+", "/", url.path)


def catalog_url(year):
    return urljoin(BASE, f"ksj/gml/datalist/KsjTmplt-L01-{year}.html")


def archive_url(filename):
    return urljoin(BASE, f"ksj/gml/data/L01/{filename[:6]}/{filename}")


def read_page(url):
    with urlopen(Request(url, headers={"Cache-Control": "no-cache"}), timeout=45) as response:
        if response.status != 200 or response.headers.get_content_type() != "text/html":
            raise ValueError(f"Expected a KSJ HTML page at {url}")
        with validate_source(LookupError):
            return OfficialPage(response.read().decode(response.headers.get_content_charset("utf-8")))


def official_date(value, separator):
    parts = value.split(separator)
    if len(parts) == 3 and all(part.isascii() and part.isdecimal() for part in parts):
        return date(*(int(part) for part in parts)).isoformat()
    return None


def releases(page):
    result = {}
    for row in page.rows:
        if len(row) != 2:
            continue
        published, description = row
        if ("地価公示データ" not in description or "JPGIS2.1" not in description
                or "の提供を開始しました" not in description or "都道府県地価調査" in description):
            continue
        published_on = official_date(published, "/")
        if published_on is None:
            raise ValueError(f"Could not read the date of the L01 release: {row}")
        if match := re.search(r"(20\d{2})年", description):
            year = int(match[1])
        else:
            year = date.fromisoformat(published_on).year
        result[year] = min(published_on, result.get(year, published_on))
    if not result:
        raise ValueError("No L01 publication announcements found on the official KSJ news page")
    return result


def corrections(page):
    if not any(len(row) == 4 and re.fullmatch(r"\d{4}\.\d{2}\.\d{2}", row[0]) for row in page.rows):
        raise ValueError("Could not read the official KSJ corrections table")
    dated = {}
    for row in page.rows:
        if len(row) != 4:
            continue
        published, dataset, files, description = row
        # A November 2026 L02 notice incorrectly uses L01 filenames.
        if "地価公示" not in dataset or "都道府県地価調査" in dataset:
            continue
        names = re.findall(r"(?<![\w-])" + ARCHIVE_NAME + r"(?![\w.])", files)
        if names:
            published_on = official_date(published, ".")
            if published_on is None or not description:
                raise ValueError(f"Could not read the L01 correction notice: {row}")
            for name in names:
                dated.setdefault(name, {}).setdefault(published_on, set()).add(description)
    return {
        name: {"published_on": latest, "description": " / ".join(sorted(history[latest]))}
        for name, history in dated.items()
        for latest in [max(history)]
    }


def probe_archive(url):
    with urlopen(Request(url, method="HEAD", headers={"Cache-Control": "no-cache",
                                                     "Accept-Encoding": "identity"}), timeout=45) as response:
        if response.status != 200 or response.headers.get_content_type() not in {
            "application/zip", "application/x-zip-compressed", "application/octet-stream",
        }:
            raise ValueError(f"Expected an official ZIP available at {url}")
        size = response.headers.get("Content-Length", "")
        if not size.isascii() or not size.isdecimal() or int(size) < 1:
            raise ValueError(f"Missing or invalid ZIP size at {url}")
        etag = response.headers.get("ETag")
        modified = response.headers.get("Last-Modified")
        if modified:
            timestamp = parsedate_to_datetime(modified)
            if timestamp.tzinfo is None:
                raise ValueError(f"ZIP modification time has no time zone at {url}")
            modified = format_datetime(timestamp.astimezone(timezone.utc), usegmt=True)
        if not (etag or modified):
            raise ValueError(f"Missing ZIP change validators at {url}")
        return {"size_bytes": int(size), "etag": etag, "last_modified": modified}


def new_archive(year, page, url):
    filename = f"L01-{year % 100:02d}_GML.zip"
    source = archive_url(filename)
    if source not in {official_url(link, url) for link in page.links}:
        raise ValueError(f"Official L01 catalog {url} does not list the nationwide ZIP {filename}")
    return {"year": year, "source_url": source, "file": filename}


def catalog_terms(page):
    terms = {row[1] for row in page.rows if len(row) == 2 and row[0] == "このデータの使用許諾条件"}
    return next(iter(terms)) if len(terms) == 1 else ""


def cc_by_license(year, terms, url):
    match = re.match(
        r"(?:(20\d{2})年(?:（[^）]*）)?\s*以降[：:]\s*)?"
        r"オープンデータ\s*[（(]CC[ _-]+BY[ _-]+4\.0[）)]",
        terms,
        flags=re.IGNORECASE,
    )
    if match and (match[1] is None or int(match[1]) <= year):
        return {
            "name": "Creative Commons Attribution 4.0 International (CC BY 4.0)",
            "url": "https://creativecommons.org/licenses/by/4.0/",
            "dataset_terms_url": url,
            "source_terms": terms,
        }
    return None


def catalog_specification(page, catalog):
    specifications = {
        url for link in page.links
        if (url := official_url(link, catalog))
        and re.fullmatch(r"/ksj/gml/product_spec/KS-PS-L01-v\d+_\d+\.pdf", urlsplit(url).path)
    }
    return next(iter(specifications)) if len(specifications) == 1 else None


def kept_catalog(year):
    # These catalog pages cover multiple historical periods.
    if year <= 2013:
        return catalog_url(2013)
    if 2015 <= year <= 2017:
        return catalog_url(2017)
    return catalog_url(year)


def has_new_notice(entry, notice):
    if not notice:
        return False
    previous = entry.get("official_revision")
    if not previous:
        return notice["published_on"] > entry["retrieved_on"]
    if notice["published_on"] != previous["published_on"]:
        return notice["published_on"] > previous["published_on"]
    # Legacy entries summarize the accepted notices in their own words.
    return bool(entry.get("source_http")) and notice["description"] != previous["description"]


def inspect_archive(entry, notice):
    candidate = {
        key: value for key, value in entry.items()
        if key not in {"retrieved_on", "source_http", "official_revision"}
    }
    candidate.update(probe_archive(entry["source_url"]))
    if notice:
        candidate["official_revision"] = notice
    return candidate


def skipped_archives(raw):
    try:
        worktree = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=raw, capture_output=True, text=True,
        )
    except FileNotFoundError:
        return set()
    if worktree.returncode or worktree.stdout.strip() != "true":
        return set()
    # Git tags index entries excluded by sparse checkout with S.
    files = subprocess.check_output(["git", "ls-files", "-t", "-z", "--", "."], cwd=raw)
    return {fsdecode(record[2:]) for record in files.split(b"\0")
            if record.startswith(b"S ") and record.endswith(b"_GML.zip")}


def check(raw=RAW):
    root = raw.parent.parent.parent
    external = set()
    if (root / "data/archive/L01.json").is_file():
        if __package__:
            from . import land_archive, land_sources
        else:
            import land_archive, land_sources
        book = land_archive.index(root)
    else:
        book = None
    groups = {"historical": raw / "historical/manifest.json", "current": raw / "manifest.json"}
    kept = {}
    for group, path in groups.items():
        for entry in json.loads(path.read_text(encoding="utf-8"))["archives"]:
            filename = entry["file"]
            year = entry["year"]
            if group == "historical" and year < FIRST_YEAR:
                continue
            if (year in kept or not re.fullmatch(ARCHIVE_NAME, filename)
                    or int(filename[4:6]) != year % 100 or entry["source_url"] != archive_url(filename)):
                raise ValueError(f"Unexpected L01 archive at {path}: {entry}")
            fields = {"year", "file", "source_url", "size_bytes", "retrieved_on", "source_http", "official_revision"}
            if book:
                item = land_sources.entry("L01", entry, path.parent.relative_to(root))
                land_archive.adopted(book, item)
                external.add(year)
            kept[year] = {key: entry[key] for key in fields if key in entry}
            kept[year].update(archive_group=group, catalog_url=kept_catalog(year))

    with validate_source(), ThreadPoolExecutor(max_workers=8) as pool:
        news_job = pool.submit(read_page, NEWS)
        corrections_job = pool.submit(read_page, CORRECTIONS)
        published = releases(news_job.result())
        revised = corrections(corrections_job.result())
        latest_year = max(published)
        if latest_year < max(kept):
            raise ValueError("The official KSJ news page is older than the archived L01 data")

        missing_years = [year for year in range(FIRST_YEAR, latest_year + 1) if year not in kept]
        if missing_years:
            latest_url = catalog_url(latest_year)
            latest_page = read_page(latest_url)
            linked = {
                url
                for link in latest_page.links
                if (url := official_url(link, latest_url))
                and re.fullmatch(CATALOG_PATH, urlsplit(url).path)
            }
            if any(year not in published and kept_catalog(year) not in linked for year in missing_years):
                raise ValueError(f"Cannot verify publication for every missing L01 year: {missing_years}")
            catalogs = {latest_url: latest_page}
            for year in missing_years:
                url = kept_catalog(year)
                if url not in catalogs:
                    catalogs[url] = read_page(url)
                page = catalogs[url]
                entry = kept[year] = new_archive(year, page, url)
                group = "historical" if year < CURRENT_FIRST_YEAR else "current"
                entry.update(archive_group=group, catalog_url=url)
                if group == "current":
                    terms = catalog_terms(page)
                    license_info = cc_by_license(year, terms, url)
                    if (license_info is None and year < latest_year
                            and "適用する利用規約に基づく（オープンデータ）" in terms):
                        license_info = cc_by_license(year, catalog_terms(latest_page), latest_url)
                    if license_info is None:
                        raise ValueError(f"Cannot verify CC BY 4.0 for the {year} L01 catalog at {url}")
                    entry["catalog_license"] = license_info
                    if specification := catalog_specification(page, url):
                        entry["catalog_specification_url"] = specification
                if year in published:
                    kept[year]["published_on"] = published[year]

        pending = []
        skipped = None
        for year, entry in sorted(kept.items()):
            notice = revised.get(entry["file"])
            if year in missing_years or has_new_notice(entry, notice):
                pending.append((entry, notice))
                continue
            archive = groups[entry["archive_group"]].parent / entry["file"]
            if year not in external and not archive.is_file():
                if skipped is None:
                    skipped = skipped_archives(raw)
                if archive.relative_to(raw).as_posix() not in skipped:
                    pending.append((entry, notice))
        candidates = list(pool.map(lambda item: inspect_archive(*item), pending))
    revision = sha256(json.dumps(candidates, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {"changed": bool(candidates), "revision": revision, "latest_year": latest_year, "candidates": candidates}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="also write the candidate plan to this file")
    args = parser.parse_args()
    try:
        with source_transport():
            checked = check()
        result = json.dumps(checked, ensure_ascii=False, sort_keys=True)
        if args.output:
            args.output.write_text(result + "\n", encoding="utf-8")
        print(result)
    except (OSError, KeyError, TypeError, ValueError, *TRANSPORT_ERRORS) as error:
        fail(parser, error)


if __name__ == "__main__":
    main()
