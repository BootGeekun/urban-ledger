#!/usr/bin/env python3
"""Collect regional REINS prices outside Git. No source tables enter the public ledger."""

import argparse
from hashlib import sha256
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

import chubu_reins
import kinki_reins
from market_download import fetch_listing
from observe_listing_prices import external_path
from publish_retail_rent import json_bytes
from reins_listing import NoRedirect


ADAPTERS = {"kinki": kinki_reins, "chubu": chubu_reins}
CREDIT = {
    "kinki": kinki_reins.CREDIT,
    "chubu": chubu_reins.PUBLISHER + "「中部圏市場動向」成約・在庫価格推移",
}
LIMIT = 6 * 1024 ** 2
ETAG = re.compile(r'(?:W/)?"[!-~]{1,180}"')


def download(url, etag):
    # URLs come only from the two adapters, never from the local index or user input.
    headers = {"User-Agent": "urban-ledger-market-check/1.0", "Accept-Encoding": "identity"}
    if etag:
        headers["If-None-Match"] = etag
    try:
        response = build_opener(NoRedirect()).open(Request(url, headers=headers), timeout=30)
    except HTTPError as error:
        if error.code == 304 and etag:
            error.close()
            return None
        raise
    with response:
        length = response.headers.get("Content-Length")
        if (response.status != 200 or response.geturl() != url
                or response.headers.get("Content-Encoding", "identity").lower() != "identity"
                or (length is not None and (not length.isdecimal() or not 0 < int(length) <= LIMIT))):
            raise ValueError("Unexpected response for a regional market table")
        body = response.read(LIMIT + 1)
        if not 0 < len(body) <= LIMIT or (length is not None and int(length) != len(body)):
            raise ValueError("Incomplete or oversized market table")
        tag = response.headers.get("ETag", "")
        return body, tag if ETAG.fullmatch(tag) else ""


def private_dir(path):
    if path.is_symlink() or (path / ".git").exists():
        raise ValueError("Use a private directory outside any Git repository")
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    if not path.is_dir() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise ValueError(f"Use a directory accessible only to the owner: {path}")
    return path


def archive_file(root, source, digest):
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("Invalid source digest")
    path = root / "raw" / (digest + (".xlsx" if source == "kinki" else ".pdf"))
    if path.is_symlink():
        raise ValueError("Unexpected symbolic link in raw data")
    return path


def checked_file(root, source, entry):
    doc, url, tag = entry["id"], entry["url"], entry["etag"]
    if (set(entry) != {"id", "url", "etag", "sha256", "through"} or not isinstance(tag, str)
            or (tag and not ETAG.fullmatch(tag))
            or (source == "chubu" and chubu_reins.documents().get(doc) != url
                and chubu_reins.history_documents().get(doc) != url)
            or (source == "kinki" and not kinki_reins.valid_url(doc, url))):
        raise ValueError("Unexpected market edition metadata")
    path = archive_file(root, source, entry["sha256"])
    if (not path.is_file() or path.stat().st_size > LIMIT or path.stat().st_nlink != 1
            or path.stat().st_mode & 0o077):
        raise ValueError("Missing, linked or oversized archived document")
    body = path.read_bytes()
    if sha256(body).hexdigest() != entry["sha256"]:
        raise ValueError("Retained local original does not match its SHA-256")
    return body


def release(root, source, entries):
    latest, by_key = {}, {}
    rolling = chubu_reins.documents() if source == "chubu" else {}

    def edition_order(pair):
        # Prefer rolling tables over back issues, then the later month and correction.
        position, entry = pair
        return entry["id"] in rolling, entry["through"], position

    for idx, entry in sorted(enumerate(entries), key=edition_order):
        body = checked_file(root, source, entry)
        doc = entry["id"]
        rows = ADAPTERS[source].parse(doc, body)
        if not rows or max(row["month"] for row in rows) != entry["through"]:
            raise ValueError(f"{doc}: retained coverage mismatch")
        seen = set()
        for row in rows:
            key = (row["areaCode"], row["propertyType"], row["stage"], row["month"])
            if key in seen:
                raise ValueError(f"{doc}: repeated observation {key}")
            seen.add(key)
            by_key[key] = {**row, "edition": idx}
        latest[doc] = entry
    if not latest or rolling.keys() - latest.keys():
        raise ValueError("Incomplete set of regional REINS documents")
    if rolling:
        cutoffs = {latest[doc]["through"] for doc in rolling}
        if len(cutoffs) != 1 or max(item["through"] for item in latest.values()) not in cutoffs:
            raise ValueError("Chubu monthly tables are being updated. Recheck once all 15 are aligned")
    if source == "kinki" and monthly_gaps(by_key):
        raise ValueError("Missing monthly observations. Re-run with --history to backfill Kinki issues")
    return {
        "dataset": source + "-sale-market", "private": True, "attribution": CREDIT[source],
        "editions": entries, "rows": [by_key[key] for key in sorted(by_key)],
    }


def monthly_gaps(keys):
    previous, gaps = {}, set()
    for area, kind, stage, month in sorted(keys):
        series = area, kind, stage
        if series in previous and kinki_reins.shift(previous[series], 1) != month:
            gaps.add((kinki_reins.shift(previous[series], 1), kinki_reins.shift(month, -1)))
        previous[series] = month
    return sorted(gaps)


def read_current(path, source):
    if path.is_symlink():
        raise ValueError("Unexpected symbolic link for current.json")
    if not path.exists():
        return []
    if not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_mode & 0o077:
        raise ValueError("Expected a private local market index")
    existing = json.loads(path.read_bytes())
    if existing != release(path.parent, source, existing["editions"]):
        raise ValueError("The local market index differs from the retained publications")
    return existing["editions"]


def save(path, body):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def update(root, source, editions, *, history=False, fetch=download, listing=fetch_listing, delay=sleep):
    latest = {item["id"]: item for item in editions}
    if source == "kinki":
        documents = kinki_reins.documents(listing(kinki_reins.ARCHIVE), history)
        if latest and max(documents) < max(latest):
            raise ValueError("The Kinki archive is older than the retained report")
    else:
        documents = chubu_reins.documents()
        if history:
            documents.update(chubu_reins.history_documents())
    additions = []
    requested = 0
    for doc, url in documents.items():
        previous = latest.get(doc)
        if source == "kinki" and previous and doc != max(documents) and previous["url"] == url:
            continue
        if requested:
            delay(1)
        requested += 1
        etag = previous["etag"] if previous and previous["url"] == url else ""
        response = fetch(url, etag)
        if response is None:
            if not etag:
                raise ValueError("Unexpected 304 without a local validator")
            continue
        body, tag = response
        digest = sha256(body).hexdigest()
        if previous and previous["sha256"] == digest:
            # Preserve the observed source URL, but refresh a rotated validator for the same URL.
            if previous["url"] == url:
                previous["etag"] = tag
            continue
        if any(e["sha256"] == digest for e in editions + additions):
            raise ValueError(f"{doc}: a previous or mismatched market publication reappeared")
        rows = ADAPTERS[source].parse(doc, body)
        through = max(row["month"] for row in rows)
        if previous and previous["through"] > through:
            raise ValueError(f"{doc}: the published month went backwards")
        entry = {"id": doc, "url": url, "sha256": digest, "through": through, "etag": tag}
        path = archive_file(root, source, digest)
        if not path.exists():
            save(path, body)
        additions.append(entry)
    return additions


def collect(store, source, *, history=False, offline=False, **options):
    if source not in ADAPTERS or (history and offline):
        raise ValueError("Invalid market source or mode")
    root = external_path(store) / source
    if offline and not (root / "current.json").is_file():
        raise ValueError("No local market archive")
    private_dir(root)
    private_dir(root / "raw")
    path = root / "current.json"
    # Avoid a lost update when a manual refresh overlaps a backfill.
    import fcntl
    fd = os.open(root / ".lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "w") as lock:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Unexpected local market lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        entries = read_current(path, source)
        validators = [e["etag"] for e in entries]
        additions = [] if offline else update(root, source, entries, history=history, **options)
        if additions or validators != [e["etag"] for e in entries]:
            result = release(root, source, entries + additions)
            save(path, json_bytes(result))
        else:
            result = json.loads(path.read_bytes())
    return result, len(additions)


def summary(result, area, months=1):
    rows = result["rows"]
    print(f'{result["attribution"]}  {min(r["month"] for r in rows)}〜{max(r["month"] for r in rows)}  '
          f'{len({r["areaCode"] for r in rows})}地域  {len(rows)}行')
    for start, end in monthly_gaps((r["areaCode"], r["propertyType"], r["stage"], r["month"]) for r in rows):
        print(f"未収録月あり  {start}〜{end}。この期間をまたいだ前月比は算出しません。")
    if not area:
        return
    records = {(r["propertyType"], r["stage"], r["month"]): r for r in rows if r["areaCode"] == area}
    if not records:
        print(f"{area} の掲載なし。上位地域の値は補いません。")
        return
    stages = {"contract": "成約", "new": "新規登録", "inventory": "在庫"}
    print("対象月  集計地域  種別  区分  件数  平均価格(万円)  平均単価(万円/㎡)  単価の前月比")
    selected_months = sorted({key[2] for key in records})[-months:]
    for (kind, stage, month), current in sorted(records.items()):
        if month not in selected_months:
            continue
        if "publishedUnitChangePct" in current:
            percent = current["publishedUnitChangePct"]
        else:
            before = records.get((kind, stage, kinki_reins.shift(month, -1)), {}).get("unitManYenM2")
            price = current["unitManYenM2"]
            percent = (price / before - 1) * 100 if before and price else None
        change = f"{percent:+.1f}%" if percent is not None else "—"
        values = [current[field] for field in ("count", "priceManYen", "unitManYenM2")]
        print(month, current["areaName"], "中古マンション" if kind == "condo" else "土地", stages[stage],
              *("—" if v is None else v for v in values), change,
              "（5件未満のため参考）" if current["count"] is not None and 0 < current["count"] < 5 else "")
    print("前月比は" + ("原表の公表値" if result["dataset"].startswith("kinki") else "表示単価から試算") + "。"
          "対象物件は月・区分により異なります。個別物件の値下げ率や売却確率は示しません。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=ADAPTERS, required=True)
    parser.add_argument("--store", type=Path, required=True, help="Private root outside Git")
    parser.add_argument("--area", help="Display a published geography without substituting a wider one")
    parser.add_argument("--months", type=int, default=1, help="Number of recent months to display with --area")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--history", action="store_true", help="Backfill verified historical issues")
    group.add_argument("--offline", action="store_true", help="Recheck the retained originals without network")
    args = parser.parse_args()
    if args.months < 1:
        parser.error("--months must be positive")
    os.umask(0o077)
    try:
        result, added = collect(args.store, args.source, history=args.history, offline=args.offline)
        summary(result, args.area, args.months)
        print(f"新規取込 {added}資料  {args.store / args.source / 'current.json'}")
    except (OSError, URLError, ValueError, KeyError, TypeError, ArithmeticError, IncompleteRead) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
