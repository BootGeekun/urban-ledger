#!/usr/bin/env python3
"""Import permitted asking-price observations into a private local SQLite file."""

import argparse
from contextlib import closing
import csv
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from itertools import groupby
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys


REPO = Path(__file__).resolve().parents[1]
REGION_CATALOG = REPO / "data/published/resident-registry/catalog.json"
PREFECTURES = {f"{code:02d}" for code in range(1, 48)}
PROPERTY_TYPES = {"land", "existing_condominium"}
INPUT_FIELDS = (
    "source", "listing_id", "property_type", "region_code", "area_sqm",
    "observed_on", "asking_price_yen",
)
REPORT_FIELDS = (
    *INPUT_FIELDS[:5], "first_observed_on", "first_price_yen", "last_observed_on",
    "latest_price_yen", "previous_price_yen", "latest_change_yen",
    "decrease_count", "total_decrease_yen", "increase_count", "total_increase_yen",
    "observation_count", "elapsed_days", "first_to_latest_change_yen", "first_to_latest_change_pct",
    "latest_change_pct",
)
DATABASE_ID = 0x554C4F31
SCHEMA = """
CREATE TABLE observations (
    source TEXT NOT NULL,
    listing_id TEXT NOT NULL,
    property_type TEXT NOT NULL,
    region_code TEXT NOT NULL,
    area_centi_sqm INTEGER NOT NULL,
    observed_on TEXT NOT NULL,
    asking_price_yen INTEGER NOT NULL,
    PRIMARY KEY (source, listing_id, observed_on)
) WITHOUT ROWID
"""


@lru_cache(maxsize=1)
def municipality_codes():
    areas = json.loads(REGION_CATALOG.read_text(encoding="utf-8"))["areas"]
    return frozenset(
        area["areaCode"] for area in areas
        if area["geographyType"] in {"municipality", "designated_city", "designated_city_ward", "special_ward"}
    )


def parse_observation(values, line):
    if len(values) != len(INPUT_FIELDS):
        raise ValueError(f"CSV {line}行目の列数が一致しません。")
    source, listing_id, property_type, region, area, observed_on, price = values
    for field, value in (("source", source), ("listing_id", listing_id)):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", value):
            raise ValueError(f"CSV {line}行目の {field} の形式が不正です。")
    if property_type not in PROPERTY_TYPES:
        raise ValueError(f"CSV {line}行目の property_type は対象外です。")
    if region not in PREFECTURES and region not in municipality_codes():
        raise ValueError(f"CSV {line}行目の region_code が不正です。")
    if not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,2})?", area):
        raise ValueError(f"CSV {line}行目の area_sqm の形式が不正です。")
    whole, _, fraction = area.partition(".")
    area_centi_sqm = int(whole) * 100 + int(fraction.ljust(2, "0"))
    if not area_centi_sqm:
        raise ValueError(f"CSV {line}行目の area_sqm は正の面積を指定してください。")
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", observed_on):
            raise ValueError
        if date.fromisoformat(observed_on) > datetime.now(timezone(timedelta(hours=9))).date():
            raise ValueError
    except ValueError:
        raise ValueError(f"CSV {line}行目の observed_on が不正です。") from None
    if not re.fullmatch(r"[0-9]{1,15}", price) or not int(price):
        raise ValueError(f"CSV {line}行目の asking_price_yen は正の整数を指定してください。")
    return source, listing_id, property_type, region, area_centi_sqm, observed_on, int(price)


def read_observations(path):
    rows = []
    seen = set()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        if tuple(next(reader, ())) != INPUT_FIELDS:
            raise ValueError("CSV は指定の7列を指定順で記載してください。")
        for values in reader:
            line = reader.line_num
            row = parse_observation(values, line)
            key = (*row[:2], row[5])
            if key in seen:
                raise ValueError(f"CSV {line}行目で出典・掲載ID・観測日が重複しています。")
            seen.add(key)
            rows.append((line, row))
    if not rows:
        raise ValueError("CSV に観測行がありません。")
    return rows


def external_path(path):
    absolute = path.expanduser().absolute()
    # Check the supplied route as well as the target of any symbolic links.
    resolved = absolute.resolve()
    for candidate in (absolute, resolved):
        if candidate.is_relative_to(REPO) or any(
            (parent / ".git").exists() for parent in (candidate, *candidate.parents)
        ):
            raise ValueError("入出力先はGit作業ツリーの外を指定してください。")
    return resolved


def private_file(path):
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)


def database_connection(path, *, create=False):
    if create:
        try:
            os.close(private_file(path))
        except FileExistsError:
            pass
    for suffix in ("", "-journal", "-wal", "-shm"):
        candidate = path.with_name(path.name + suffix)
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            if not suffix:
                raise
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077:
            raise ValueError("SQLiteファイルと付属ファイルは本人専用の通常ファイルを指定してください。")
    mode = "rw" if create else "ro"
    return sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True)


def check_database(connection, *, initialize=False):
    database_id = connection.execute("PRAGMA application_id").fetchone()[0]
    if database_id == DATABASE_ID:
        return
    if initialize and database_id == 0 and not connection.execute(
        "SELECT 1 FROM sqlite_master LIMIT 1"
    ).fetchone():
        connection.execute(SCHEMA)
        connection.execute(f"PRAGMA application_id = {DATABASE_ID}")
        return
    raise ValueError("指定のSQLiteファイルは売出価格の観測用データベースではありません。")


def import_observations(db_path, rows):
    added = unchanged = 0
    with closing(database_connection(db_path, create=True)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        check_database(connection, initialize=True)
        for line, row in rows:
            source, listing_id, property_type, region, area, observed_on, price = row
            identity = connection.execute(
                "SELECT property_type, region_code, area_centi_sqm FROM observations "
                "WHERE source = ? AND listing_id = ? LIMIT 1", (source, listing_id),
            ).fetchone()
            if identity is not None and identity != (property_type, region, area):
                raise ValueError(f"CSV {line}行目で同一出典・掲載IDの種別、地域または面積が一致しません。")
            existing = connection.execute(
                "SELECT asking_price_yen FROM observations "
                "WHERE source = ? AND listing_id = ? AND observed_on = ?",
                (source, listing_id, observed_on),
            ).fetchone()
            if existing is None:
                connection.execute("INSERT INTO observations VALUES (?, ?, ?, ?, ?, ?, ?)", row)
                added += 1
            elif existing == (price,):
                unchanged += 1
            else:
                raise ValueError(f"CSV {line}行目で同一出典・掲載ID・観測日の売出価格が一致しません。")
    return added, unchanged


def percent_change(start, end):
    if start is None:
        return None
    return (Decimal((end - start) * 100) / start).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def summarize(rows):
    for key, observations in groupby(rows, key=lambda row: row[:5]):
        source, listing_id, property_type, region, area = key
        first_day, first_price = next(observations)[5:]
        latest_day, latest_price = first_day, first_price
        previous_price = latest_change = None
        decrease_count = decrease_total = increase_count = increase_total = 0
        observation_count = 1
        for observation in observations:
            previous_price = latest_price
            latest_day, latest_price = observation[5:]
            latest_change = latest_price - previous_price
            if latest_change < 0:
                decrease_count += 1
                decrease_total -= latest_change
            elif latest_change > 0:
                increase_count += 1
                increase_total += latest_change
            observation_count += 1
        whole, fraction = divmod(area, 100)
        elapsed_days = (date.fromisoformat(latest_day) - date.fromisoformat(first_day)).days
        yield (
            source, listing_id, property_type, region, f"{whole}.{fraction:02d}",
            first_day, first_price, latest_day, latest_price, previous_price, latest_change,
            decrease_count, decrease_total, increase_count, increase_total, observation_count,
            elapsed_days, latest_price - first_price if previous_price else None,
            percent_change(first_price, latest_price) if previous_price else None,
            percent_change(previous_price, latest_price),
        )


def write_report(db_path, output):
    with closing(database_connection(db_path)) as connection:
        check_database(connection)
        history = connection.execute(
            "SELECT * FROM observations ORDER BY source, listing_id, observed_on"
        )
        descriptor = private_file(output)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(REPORT_FIELDS)
                writer.writerows(summarize(history))
        except BaseException:
            output.unlink(missing_ok=True)
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="利用を許諾された売出価格の観測を手元で集計します。")
    parser.add_argument("--db", required=True, type=Path, help="Git作業ツリー外のSQLiteファイル")
    commands = parser.add_subparsers(dest="command", required=True)
    importer = commands.add_parser("import", help="CSVから観測を差分取込")
    importer.add_argument("--csv", required=True, type=Path, help="Git作業ツリー外の観測CSV")
    report = commands.add_parser("report", help="掲載ごとの要約CSVを新規作成")
    report.add_argument("--output", required=True, type=Path, help="Git作業ツリー外の新規CSV")
    args = parser.parse_args(argv)
    try:
        db_path = external_path(args.db)
        if args.command == "import":
            rows = read_observations(external_path(args.csv))
            added, unchanged = import_observations(db_path, rows)
            print(f"新規観測 {added} 件、登録済み {unchanged} 件")
        else:
            write_report(db_path, external_path(args.output))
            print("手元用の要約CSVを作成しました。")
    except (csv.Error, UnicodeError):
        print("UTF-8 CSVの形式を確認してください。", file=sys.stderr)
        return 2
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    except (OSError, RuntimeError, sqlite3.Error):
        print("入出力先とSQLiteファイルの状態を確認してください。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
