"""Discover and follow projects from official registers. Store changes as immutable observations."""
import argparse
from datetime import datetime, timedelta, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from discovery_fetch import official_fetch

import discovery_aichi
import discovery_mlit
import discovery_nagoya
import discovery_osaka
import discovery_tokyo

MODULES = (discovery_aichi, discovery_mlit, discovery_nagoya, discovery_osaka, discovery_tokyo)
PARSER = {source: module for module in MODULES for source in module.SOURCES}
SOURCES = {source: module.SOURCES[source] for source, module in PARSER.items()}
DAILY = {"nagoya-planning-notices", "osaka-city-planning-inspections", "tokyo-planning-council"}
ROOT = Path(__file__).resolve().parents[1]
HISTORY = ROOT / "data/published/project-history"
ORIGINALS = ROOT / "data/raw/development-discovery"
DETAIL_LIMIT = 12
DOCUMENT_LIMIT = 6
JST = timezone(timedelta(hours=9))
OSAKA_LICENSE = "https://www.city.osaka.lg.jp/main/site_policy/0000000160.html"


def immutable_write(dest, data):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
        name = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            try:
                os.link(name, dest)
            except FileExistsError:
                if dest.read_bytes() != data:
                    raise ValueError(f"conflicting contents at {dest}")
        finally:
            name.unlink(missing_ok=True)


def natural_id(value):
    return tuple((1, int(part)) if part.isdecimal() else (0, part) for part in re.split(r"(\d+)", value))


def selection(keys, urgent, slot, limit):
    """Reserve half the budget for a rotating slice even while new projects arrive."""
    if not keys:
        return []
    width = max(1, limit // 2)
    start = (slot * width) % len(keys)
    rotated = keys[start:] + keys[:start]
    return list(dict.fromkeys([*rotated[:width], *urgent, *rotated[width:]]))[:limit]


def linked_pdfs(row):
    sources = [row, row.get("detail", {}).get("facts", {})]
    for obj in sources:
        urls = [doc["url"] for doc in obj.get("documents", [])]
        if obj.get("documentUrl"):
            urls.append(obj["documentUrl"])
        for url in urls:
            p = urlsplit(url)
            if p.path.lower().endswith(".pdf") or (p.netloc == "www.toshiseibi.metro.tokyo.lg.jp"
                                                   and p.path.startswith("/documents/")):
                yield url


def pdf_bytes(get, url):
    body = get(url)
    if not body.startswith(b"%PDF-"):
        raise ValueError("official link no longer serves a PDF")
    return body


def osaka_originals(source, urls, get, folder):
    originals = []
    for url in sorted(urls):
        p = urlsplit(url)
        # These two city-authored tabular registers contain official notice names and dates.
        if (source != "osaka-city-planning-inspections" or p.netloc != "www.city.osaka.lg.jp"
                or not re.fullmatch(r"/toshikeikaku/cmsfiles/contents/0000444/444122/[\w.-]+\.pdf", p.path)):
            raise ValueError("unapproved original register URL")
        body = pdf_bytes(get, url)
        digest = sha256(body).hexdigest()
        immutable_write(folder / source / f"{digest}.pdf", body)
        originals.append({"url": url, "sha256": digest, "bytes": len(body), "publisher": "大阪市",
                          "reuseTerms": OSAKA_LICENSE,
                          "path": f"data/raw/development-discovery/{source}/{digest}.pdf"})
    return originals


def build(source, previous, observed, get, folder, warn):
    module = PARSER[source]
    rows = module.collect(source, get)
    prior = {row["id"]: row for row in previous.get("projects", [])}
    current = {}
    archive_urls = set()
    urgent_details = []
    for row in rows:
        key = row["id"]
        if not isinstance(key, str) or not key or not row["title"] or key in current:
            raise ValueError("invalid or duplicate source-local identifier")
        if url := row.pop("archiveIndexUrl", None):
            archive_urls.add(url)
        old = prior.get(key, {})
        row["firstObservedAt"] = old.get("firstObservedAt", observed)
        row["listed"] = True
        if "detail" in old:
            row["detail"] = old["detail"]
        if not row.get("trackUrl") and (last_url := old.get("trackUrl") or old.get("finalDetailUrl")):
            row["finalDetailUrl"] = last_url
            urgent_details.append(key)
        if row.get("trackUrl") and previous and (
                not old or old.get("trackUrl") != row["trackUrl"]
                or (old["firstObservedAt"] > previous["baselineObservedAt"] and
                    row.get("detail", {}).get("url") != row["trackUrl"])):
            urgent_details.append(key)
        current[key] = row
    for key, old in prior.items():
        if key not in current:
            current[key] = {**old, "listed": False}
            current[key].pop("finalDetailUrl", None)
    baseline = previous.get("baselineObservedAt", observed)
    today = datetime.fromisoformat(observed).astimezone(JST).date()
    first = datetime.fromisoformat(baseline).astimezone(JST).date()
    days = (today - first).days
    slot = days if source in DAILY else (today.toordinal() - today.weekday()
                                         - first.toordinal() + first.weekday()) // 7
    keys = sorted((k for k, row in current.items() if row["listed"] and (row.get("trackUrl") or row.get("finalDetailUrl"))),
                  key=natural_id, reverse=True)
    for k in selection(keys, sorted(urgent_details, key=natural_id, reverse=True), slot, DETAIL_LIMIT):
        row = current[k]
        url = row.get("trackUrl") or row["finalDetailUrl"]
        try:
            detail = module.extract_detail(source, url, get(url))
        except (OSError, ValueError) as error:
            warn(f"{source} {k} detail: {error}")
            continue
        last_detail = row.get("detail", {})
        if last_detail.get("url") != url or last_detail.get("facts") != detail:
            row["detail"] = {"url": url, "facts": detail, "factsObservedAt": observed}
        row.pop("finalDetailUrl", None)

    # Track the binary even when an issuing authority reuses the URL for a revised PDF.
    documents = dict(previous.get("pdfFingerprints", {}))
    links = sorted({url for row in current.values() if row["listed"] for url in linked_pdfs(row)})
    prior_links = {url for row in prior.values() if row["listed"] for url in linked_pdfs(row)}
    # Retry uncaptured links even if a prior snapshot already listed the document.
    new_links = [url for url in links if url not in prior_links]
    new_links.extend(url for url in links if url in prior_links and url not in documents)
    for url in selection(links, new_links, slot, DOCUMENT_LIMIT):
        try:
            if hasattr(get, "fingerprint"):
                fingerprint = get.fingerprint(url, documents.get(url))
            else:
                body = pdf_bytes(get, url)
                fingerprint = {"sha256": sha256(body).hexdigest(), "bytes": len(body)}
        except (OSError, ValueError) as error:
            warn(f"{source} attachment {url}: {error}")
            continue
        documents[url] = fingerprint

    return {"schemaVersion": 1, "source": source, **SOURCES[source], "baselineObservedAt": baseline,
            "projects": [current[k] for k in sorted(current, key=natural_id)],
            "pdfFingerprints": documents, "originals": osaka_originals(source, archive_urls, get, folder)}


def collect(source, history, originals, now, get):
    directory = history / source
    directory.mkdir(parents=True, exist_ok=True)
    lock = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        latest = max(directory.glob("*.json"), default=None)
        previous = json.loads(latest.read_bytes()) if latest else {}
        if latest and (previous.get("source") != source or latest.stem != previous["observedAt"].replace(":", "-")):
            raise ValueError("previous snapshot does not match the source or timestamp")
        observed = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        state = build(source, previous, observed, get, originals, lambda message: print("Warning:", message, file=sys.stderr))
        if latest:
            last_stamp = previous.pop("observedAt")
            if previous == state:
                return None
            if observed <= last_stamp:
                raise ValueError("new observation must follow the latest snapshot")
        state["observedAt"] = observed
        destination = directory / (observed.replace(":", "-") + ".json")
        immutable_write(destination, (json.dumps(state, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode())
        return destination
    finally:
        os.close(lock)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--source", choices=sorted(SOURCES))
    action.add_argument("--list-sources", choices=["all", "daily", "weekly"])
    parser.add_argument("--history-dir", type=Path, default=HISTORY)
    parser.add_argument("--originals-dir", type=Path, default=ORIGINALS)
    args = parser.parse_args()
    if args.list_sources:
        ids = set(SOURCES)
        if args.list_sources == "daily":
            ids &= DAILY
        elif args.list_sources == "weekly":
            ids -= DAILY
        print(json.dumps(sorted(ids)))
        return
    try:
        extra_hosts = ("www.kankyo.metro.tokyo.lg.jp",) if args.source == "tokyo-eia" else ()
        get = official_fetch(SOURCES[args.source]["url"], extra_hosts)
        path = collect(args.source, args.history_dir, args.originals_dir, datetime.now(timezone.utc), get)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{args.source}: {error}\n")
    print(path or f"{args.source}: no changed observations")


if __name__ == "__main__":
    main()
