"""Parse the 13-month prefectural tables in RETPC contract reports."""

from collections import defaultdict
from math import isfinite
import re
import unicodedata

from import_reins_monthly import INTEGER, PROPERTY_TYPES, REGIONS


PRICE = ("average_price_man_yen", "成約価格", "成約物件価格", "万円", int)
AGE = ("average_age_years", "築年数", "成約物件築年数", "年", float)
COUNT = ("contract_count", "物件数", "成約物件数", "件", int)
METRICS = {
    "existing_condominium": (
        PRICE,
        ("average_price_per_sqm_man_yen", "m2単価", "成約物件m2単価", "万円", float),
        ("average_floor_area_sqm", "専有面積", "成約物件専有面積", "m2", float),
        AGE,
        COUNT,
    ),
    "existing_detached_house": (
        PRICE,
        ("average_building_area_sqm", "建物面積", "成約物件建物面積", "m2", float),
        ("average_land_area_sqm", "土地面積", "成約物件土地面積", "m2", float),
        AGE,
        COUNT,
    ),
}
PREFECTURES = {region: prefectures.split("、") for region, prefectures in REGIONS.items()}
PREFECTURES["全国"] = [prefecture for members in PREFECTURES.values() for prefecture in members]
REGION_NAMES = {"全国", *REGIONS, *PREFECTURES["全国"]}
REGION_ALIASES = {"北海道北海道": "北海道", "北関東甲信越": "北関東・甲信越"}
COVER_TITLE = re.compile(r"指定流通機構の(?:成約)?物件動向\s*\((平成|令和)(元|[0-9]+)年([0-9]{1,2})月\)")
MONTH_COLUMN = re.compile(r"(?:(H|R)(元|[0-9]+)\.)?([0-9]{1,2})月")
SUPPRESSION_NOTE = re.compile(r"※“―”は物件数が\s*1\s*件のもの")


def _era(year, month):
    if (year, month) >= (2019, 5):
        return "R", year - 2018
    return "H", year - 1988


def _era_year(token):
    return 1 if token == "元" else int(token)


def _report_months(cover, month):
    if not re.fullmatch(r"20[0-9]{2}-(?:0[1-9]|1[0-2])", month):
        raise ValueError("対象年月は YYYY-MM で指定してください。")
    year, month_number = map(int, month.split("-"))
    titles = COVER_TITLE.findall(cover)
    if len(titles) != 1:
        raise ValueError("表紙の資料名と対象年月を一意に確認できません。")
    era, era_year, cover_month = titles[0]
    cover_era = ({"平成": "H", "令和": "R"}[era], _era_year(era_year))
    if cover_era != _era(year, month_number) or int(cover_month) != month_number:
        raise ValueError("表紙の対象年月が指定年月と一致しません。")
    last = year * 12 + month_number - 1
    return [(index // 12, index % 12 + 1) for index in range(last - 12, last + 1)]


def _validate_month_columns(line, months, title):
    columns = line.split()
    if len(columns) != len(months):
        raise ValueError(f"{title}の年月列が13列ではありません。")
    previous_era = None
    for column, (year, month) in zip(columns, months, strict=True):
        match = MONTH_COLUMN.fullmatch(column)
        if not match or int(match[3]) != month:
            raise ValueError(f"{title}の年月列が指定年月の13か月と一致しません。")
        era = _era(year, month)
        if match[1]:
            if (match[1], _era_year(match[2])) != era:
                raise ValueError(f"{title}の年月列の年が一致しません。")
        elif previous_era != era:
            raise ValueError(f"{title}の年月列の年が不足しています。")
        previous_era = era


def _table_rows(tables, label, metric, months):
    field, old_title, new_title, unit, value_type = metric
    title = f"{new_title}({label})"
    matches = tables.get(title, []) + tables.get(f"{old_title}({label})", [])
    if len(matches) != 1:
        raise ValueError(f"{title}の集計表を一意に確認できません。")
    heading, *lines = matches[0]
    if re.sub(r"\s+", "", heading.partition("単位")[2]) != f":{unit}":
        raise ValueError(f"{title}の集計表の単位が一致しません。")
    if not lines:
        raise ValueError(f"{title}の年月列を確認できません。")
    _validate_month_columns(lines[0], months, title)
    rows = lines[1:]
    if rows and re.fullmatch(r"[0-9]+", rows[-1]):
        rows.pop()
    if rows and SUPPRESSION_NOTE.fullmatch(rows[-1]):
        rows.pop()

    number = re.compile(INTEGER if value_type is int else rf"{INTEGER}(?:\.[0-9]+)?")
    regions = {}
    for line in rows:
        tokens = line.split()
        region = "".join(tokens[:-len(months)])
        region = REGION_ALIASES.get(region, region)
        if region not in REGION_NAMES or region in regions:
            raise ValueError(f"{title}に不明、重複、または列数が異なる地域行があります。")
        values = []
        for token in tokens[-len(months):]:
            if token == "―" and field != "contract_count":
                values.append(None)
            elif number.fullmatch(token):
                value = value_type(token.replace(",", ""))
                if value_type is float and not isfinite(value):
                    raise ValueError(f"{title}の{region}に無効な値があります。")
                values.append(value)
            else:
                raise ValueError(f"{title}の{region}に無効な値があります。")
        regions[region] = values
    if regions.keys() != REGION_NAMES:
        raise ValueError(f"{title}に不足している地域があります。")
    return regions


def _validate_values(month, label, records):
    for region, members in PREFECTURES.items():
        if records[region]["contract_count"] != sum(records[name]["contract_count"] for name in members):
            raise ValueError(f"{month}の{label}の{region}の件数と都道府県の合計が一致しません。")

    for region, record in records.items():
        count = record["contract_count"]
        for field, value in record.items():
            if field == "contract_count":
                continue
            if (count == 0 and value in (None, 0)) or (count == 1 and value is None):
                record[field] = None
            elif count < 2 or value is None or (value == 0 and field != "average_age_years"):
                raise ValueError(f"{month}の{label}の{region}で件数と{field}の値が整合しません。")


def _validate_averages(month, kind, records):
    for region, members in PREFECTURES.items():
        total = records[region]["contract_count"]
        parts = [records[member] for member in members]
        if total < 2 or any(row["contract_count"] == 1 for row in parts):
            continue  # A suppressed average cannot be reconstructed.
        for field, value in records[region].items():
            if field == "contract_count":
                continue
            # The original area row is inconsistent for this one series.
            # Preserve the published number with a warning in its area metadata.
            if (region, kind, field) == ("北陸", "existing_condominium", "average_age_years"):
                continue
            rounded_unit = 1 if field == "average_price_man_yen" else 0.01
            average = sum((row[field] or 0) * row["contract_count"] for row in parts) / total
            if abs(average - value) > rounded_unit + 1e-8:
                raise ValueError(f"{month}の{kind}の{region}の{field}と都道府県の加重平均が一致しません。")


def parse_contracts(text: str, month: str):
    """Extract the report month and the preceding 12 months from pdftotext -layout output."""
    cover, *pages = unicodedata.normalize("NFKC", text).split("\f")
    months = _report_months(cover, month)
    tables = defaultdict(list)
    for page in pages:
        lines = [line.strip() for line in page.splitlines() if line.strip()]
        if lines:
            tables[lines[0].split()[0]].append(lines)

    result = {f"{year:04d}-{number:02d}": {} for year, number in months}
    for property_type, metrics in METRICS.items():
        label = PROPERTY_TYPES[property_type][0]
        values = {spec[0]: _table_rows(tables, label, spec, months) for spec in metrics}
        for index, (target_month, regions) in enumerate(result.items()):
            records = {
                region: {field: series[region][index] for field, series in values.items()}
                for region in values["contract_count"]
            }
            _validate_values(target_month, label, records)
            _validate_averages(target_month, property_type, records)
            for region, record in records.items():
                regions.setdefault(region, {})[property_type] = record
    return result
