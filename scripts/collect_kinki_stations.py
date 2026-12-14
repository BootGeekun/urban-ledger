#!/usr/bin/env python3
"""近畿レインズ年刊市況レポートの駅別成約集計をGit外に保存する。"""

import argparse
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
import fcntl
from hashlib import sha256
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import re
import stat
from time import sleep

from collect_sale_market import ETAG, LIMIT, download, private_dir, save
from kinki_reins import UPLOAD
from kinki_station_prices import parse_archive
from market_download import fetch_listing
from observe_listing_prices import external_path
from publish_retail_rent import json_bytes
from reins_listing import Links


DATASET = "kinki-stations"
FIRST_YEAR = 2016
INDEX_URL = "https://www.kinkireins.or.jp/nenpo/"
CREDIT = "公益社団法人近畿圏不動産流通機構「年刊市況レポート」表23・表26"
YEAR_LABEL = re.compile(r"([0-9]{4})年度年刊市況レポート")
YEAR_URL = re.compile(re.escape(INDEX_URL) + r"[0-9]+/")
ZIP_LABEL = "【統計データのExcelファイル(.xls)をダウンロードする】"


def valid_zip_url(year, url):
    suffix = (
        rf"[0-9]{{4}}/(?:0[1-9]|1[0-2])/report[-_]{year}[-_]Excel[-_]files"
        r"(?:-?[0-9]+)?\.zip"
    )
    return isinstance(url, str) and re.fullmatch(re.escape(UPLOAD) + suffix, url) is not None


def year_pages(body):
    pages = {}
    for href, label in Links(body).entries:
        match = YEAR_LABEL.fullmatch(label)
        if not match or int(match[1]) < FIRST_YEAR:
            continue
        year = int(match[1])
        if not href or not YEAR_URL.fullmatch(href) or year in pages or href in pages.values():
            raise ValueError(f"{year}年度の年報リンクが不正または重複しています。")
        pages[year] = href
    if not pages:
        raise ValueError("年報一覧で取込対象年度を確認できません。")
    return pages


def archive_url(body, year):
    urls = [href for href, label in Links(body).entries if label == ZIP_LABEL]
    if len(urls) != 1 or not valid_zip_url(year, urls[0]):
        raise ValueError(f"{year}年度の公式Excelファイルのリンクを確認できません。")
    return urls[0]


def archive_path(root, digest):
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("年報のSHA-256が不正です。")
    return root / "raw" / (digest + ".zip")


def check_private_file(path, limit=None):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.getuid() or info.st_mode & 0o077
            or (limit is not None and not 0 < info.st_size <= limit)):
        raise ValueError(f"所有者専用の保存ファイルを確認できません: {path}")


def read_archive(path, digest):
    check_private_file(path, LIMIT)
    body = path.read_bytes()
    if sha256(body).hexdigest() != digest:
        raise ValueError(f"保存した年報がSHA-256と一致しません: {path}")
    return body


def valid_etag(tag):
    return isinstance(tag, str) and (not tag or ETAG.fullmatch(tag) is not None)


def release(editions, tables):
    latest = {entry["fiscalYear"]: index for index, entry in enumerate(editions)}
    rows = [
        {**row, "edition": latest[year]}
        for year in sorted(latest)
        for row in tables[latest[year]]
    ]
    return {
        "dataset": DATASET, "private": True, "attribution": CREDIT,
        "editions": editions, "rows": rows,
    }


def read_current(path):
    if not path.exists() and not path.is_symlink():
        return [], []
    check_private_file(path)
    index = json.loads(path.read_bytes())
    entries = index["editions"]
    if not isinstance(entries, list) or not entries:
        raise ValueError("取込済み年報の版情報がありません。")
    tables = []
    for item in entries:
        if (not isinstance(item, dict) or set(item) != {"fiscalYear", "url", "sha256", "etag"}
                or type(item["fiscalYear"]) is not int or not FIRST_YEAR <= item["fiscalYear"] <= 9999
                or not valid_zip_url(item["fiscalYear"], item["url"]) or not valid_etag(item["etag"])):
            raise ValueError("保存した年報の版情報が不正です。")
        path_to_zip = archive_path(path.parent, item["sha256"])
        tables.append(parse_archive(read_archive(path_to_zip, item["sha256"]), item["fiscalYear"]))
    if index != release(entries, tables):
        raise ValueError("保存した集計値が年報原本と一致しません。")
    return entries, tables


def refresh(root, entries, tables, *, history, listing, fetch, delay):
    pages = year_pages(listing(INDEX_URL))
    latest = {entry["fiscalYear"]: entry for entry in entries}
    last_year = max(pages)
    if latest and last_year < max(latest):
        raise ValueError("公式一覧の最新年度が保存済みの年度より古くなっています。")
    years = range(FIRST_YEAR, last_year + 1) if history else (last_year,)
    if any(year not in pages for year in years):
        raise ValueError("公式一覧に不足している年度があります。")

    pending = {}
    added = 0
    for year in years:
        delay(1)
        url = archive_url(listing(pages[year]), year)
        previous = latest.get(year)
        etag = previous["etag"] if previous and previous["url"] == url else ""
        delay(1)
        response = fetch(url, etag)
        if response is None:
            if not etag:
                raise ValueError(f"{year}年度の取得が検証情報なしで304を返しました。")
            continue
        body, tag = response
        if not valid_etag(tag) or not 0 < len(body) <= LIMIT:
            raise ValueError(f"{year}年度の応答が不正です。")

        digest = sha256(body).hexdigest()
        if previous and previous["sha256"] == digest:
            # The same workbook can move without being a new edition.
            previous["url"] = url
            previous["etag"] = tag
            continue
        if any(entry["sha256"] == digest for entry in entries):
            raise ValueError(f"{year}年度の資料が過去の版に戻っています。公開状況を確認してください。")

        records = parse_archive(body, year)
        path = archive_path(root, digest)
        if path.exists() or path.is_symlink():
            read_archive(path, digest)
        else:
            pending[path] = body
        entries.append({"fiscalYear": year, "url": url, "sha256": digest, "etag": tag})
        tables.append(records)
        added += 1

    for path, body in pending.items():
        save(path, body)
    return added


def collect(store, *, history=False, offline=False, listing=fetch_listing, fetch=download, delay=sleep):
    if history and offline:
        raise ValueError("--history と --offline は同時に指定できません。")
    root = external_path(store) / DATASET
    path = root / "current.json"
    if offline and not path.is_file():
        raise ValueError("保存済みの駅別年報がありません。")
    private_dir(root)
    private_dir(root / "raw")
    # Revalidation and replacement share the lock so overlapping refreshes keep both histories.
    fd = os.open(root / ".lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "w") as lock:
        check_private_file(root / ".lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        entries, tables = read_current(path)
        previous_entries = [entry.copy() for entry in entries]
        added = 0 if offline else refresh(root, entries, tables, history=history,
                                          listing=listing, fetch=fetch, delay=delay)
        result = release(entries, tables)
        if entries != previous_entries:
            save(path, json_bytes(result))
    return result, added


def display(value, precision):
    if value is None:
        return "—"
    return str(Decimal(str(value)).quantize(Decimal(precision), rounding=ROUND_HALF_UP))


def summary(result, station=None, line=None):
    years = sorted({entry["fiscalYear"] for entry in result["editions"]})
    print(result["attribution"])
    print("収録年度 " + "、".join(map(str, years)) + f"　{len(result['rows'])}行")
    if station is None:
        return
    rows = [row for row in result["rows"] if row["station"] == station and (line is None or row["line"] == line)]
    if not rows:
        print("指定された駅名・路線名と一致する掲載がありません。")
        return
    labels = {"condo": "中古マンション", "land": "土地"}
    statuses = {"available": "公表", "missing": "一部欠測", "suppressed": "非公表"}
    identities = Counter((row["fiscalYear"], row["propertyType"], row["line"], row["station"]) for row in rows)
    if max(identities.values()) > 1:
        print("同じ年度・種別・路線・駅の複数行があります。原表の行を合算せず表示します。")
    if any(row["line"] == "0" for row in rows):
        print("路線欄の 0 は原表の表記です。路線を特定できません。")
    print("年度\t物件種別\t路線\t駅\t件数\t平均価格(万円)\t平均単価(万円/㎡)\t平均面積(㎡)\t平均築年数(年)\t公表区分")
    for row in rows:
        values = [display(row.get(field), "0.01") for field in ("unitManYenM2", "areaM2", "ageYears")]
        print(row["fiscalYear"], labels[row["propertyType"]], row["line"], row["station"],
              row["count"], display(row["priceManYen"], "1"), *values, statuses[row["status"]], sep="\t")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, required=True, help="Git管理外の保存先")
    parser.add_argument("--station", help="表示する駅名（完全一致）")
    parser.add_argument("--line", help="表示する路線名（完全一致）")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--history", action="store_true", help="2016年度から最新年度までを確認")
    modes.add_argument("--offline", action="store_true", help="通信せず保存した原本を再検証")
    args = parser.parse_args()
    if args.line is not None and args.station is None:
        parser.error("--line には --station が必要です。")

    os.umask(0o077)
    try:
        result, added = collect(args.store, history=args.history, offline=args.offline)
        summary(result, args.station, args.line)
        print(f"新規取込 {added}資料  {args.store / DATASET / 'current.json'}")
    except (OSError, ValueError, KeyError, TypeError, IncompleteRead) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
