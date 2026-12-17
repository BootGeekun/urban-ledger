"""Compare condo sales in the annual Kinki REINS table for exact station keys."""

import re

from publish_regional_reins import COLUMNS, validate_row

from .housing import _links, _percent


DATASET = "reins-kinki-stations"
LINE = re.compile(r"line-[0-9a-f]{16}")
YEAR = re.compile(r"[0-9]{4}")
MINIMUM_PRICE_COUNT = 10
REINS_INDEX = "https://www.kinkireins.or.jp/nenpo/"
TABLE_23_REPORT_PAGES = {2025: "https://www.kinkireins.or.jp/nenpo/1756/"}
MEASURES = (
    ("station_price", "unitManYenM2", "中古マンションの平均成約㎡単価", "万円/㎡"),
    ("station_age", "ageYears", "成約した中古マンションの平均築年数", "年"),
    ("station_total", "priceManYen", "中古マンションの平均成約価格", "万円"),
    ("station_floor", "areaM2", "成約した中古マンションの平均専有面積", "㎡"),
)


def _year(value):
    if not isinstance(value, str) or not YEAR.fullmatch(value) or int(value) < 1000:
        raise ValueError(f"Invalid station sales fiscal year: {value!r}")
    return int(value)


def _station_rows(ledger, line, station, release_first, release_last):
    doc = ledger.area(DATASET, line)
    if doc is None:
        return None, {}
    if (not isinstance(doc, dict) or doc.get("code") != line or doc.get("frequency") != "fiscalYear"
            or doc.get("columns") != COLUMNS[2:] or not isinstance(doc.get("name"), str) or not doc["name"]
            or not isinstance(doc.get("stations"), list) or not isinstance(doc.get("rows"), list)):
        raise ValueError(f"Invalid station sales line: {line}")
    first, last = _year(doc.get("from")), _year(doc.get("through"))
    if not release_first <= first <= last <= release_last:
        raise ValueError(f"Station sales line outside publication years: {line}")

    records, seen = {}, set()
    for row in doc["rows"]:
        if not isinstance(row, list) or len(row) != len(COLUMNS) - 2 or not all(isinstance(v, str) for v in row[:4]):
            raise ValueError(f"Invalid station sales row: {line}")
        try:
            validate_row(DATASET, [line, doc["name"], *row])
        except (ValueError, OverflowError) as error:
            raise ValueError(f"Invalid station sales indicator: {line} {row[0]} {row[3]}") from error
        name, kind, stage, year = row[:4]
        year = _year(year)
        key = (name, kind, stage, year)
        if key in seen or not first <= year <= last or name not in doc["stations"]:
            raise ValueError(f"Inconsistent or duplicate station sales row: {line} {name} {year}")
        seen.add(key)
        if name == station and kind == "condo" and stage == "contract":
            records[year] = dict(zip(COLUMNS[6:], row[4:], strict=True))
    if doc["name"] == "路線未特定（原表0）" or station not in doc["stations"]:
        return None, {}
    return f"{station}（{doc['name']}）", records


def _price_reading(row, periods, unit):
    values, counts = row["values"], row["counts"]
    label, last, current, count = row["label"], periods[-1], values[-1], counts[-1]
    if current is None:
        if count is None:
            reading = f"{label}は{last}年度の中古マンション成約行を確認できません。"
        elif count < MINIMUM_PRICE_COUNT:
            reading = f"{label}は{last}年度の成約が{count:,}件で、{MINIMUM_PRICE_COUNT}件未満のため単価は空欄です。"
        else:
            reading = f"{label}は{last}年度に{count:,}件で、平均成約㎡単価の公表値を確認できません。"
        previous = next((i for i in range(len(periods) - 2, -1, -1) if values[i] is not None), None)
        if previous is not None:
            reading += f"掲載できる直近は{periods[previous]}年度の{values[previous]:,.2f}{unit}（{counts[previous]:,}件）です。"
        return reading

    reading = f"{label}は{last}年度に{current:,.2f}{unit}（{count:,}件）でした。"
    if len(values) >= 2 and values[-2] is not None and values[-2] > 0:
        before = values[-2]
        rate = (current - before) / before * 100
        reading += f"{periods[-2]}年度の{before:,.2f}{unit}から前年比{_percent(rate)}です。"
        if len(values) >= 3 and values[-3] is not None and values[-3] > 0:
            earlier_rate = (before - values[-3]) / values[-3] * 100
            if 0 < round(rate, 1) < round(earlier_rate, 1):
                reading += f"上昇率は{periods[-2]}年度の{_percent(earlier_rate)}から縮小しました。"
    if len(values) >= 4 and None not in values[-4:] and values[-4] > 0:
        baseline = values[-4]
        rate = (current - baseline) / baseline * 100
        reading += f"{periods[-4]}年度の{baseline:,.2f}{unit}（{counts[-4]:,}件）と比べて{_percent(rate)}です。"
    return reading


def _level_reading(row, periods, unit):
    values = row["values"]
    latest = next((i for i in range(len(periods) - 1, -1, -1) if values[i] is not None), None)
    if latest is None:
        return f"{row['label']}には対象期間に掲載できる値がありません。"
    reading = f"{row['label']}は{periods[latest]}年度に{values[latest]:,.2f}{unit}（{row['counts'][latest]:,}件）でした。"
    if latest == len(periods) - 1 and len(periods) >= 4 and None not in values[-4:]:
        reading += f"{periods[-4]}年度は{values[-4]:,.2f}{unit}（{row['counts'][-4]:,}件）でした。"
    return reading


def station_comparisons(ledger, stations, *, years=8) -> list[dict]:
    """Read the specified line and station pairs, without linking published names."""
    if type(years) is not int or years < 1:
        raise ValueError("Station sales comparison requires a positive fiscal-year window")
    if not isinstance(stations, (list, tuple)) or not 1 <= len(stations) <= 2:
        raise ValueError("Station sales comparison requires one or two line and station pairs")
    keys = []
    for item in stations:
        if not isinstance(item, dict):
            raise ValueError("Invalid station sales comparison input")
        line, station = item.get("line"), item.get("station")
        if (not isinstance(line, str) or not LINE.fullmatch(line) or not isinstance(station, str)
                or not station or station != station.strip()):
            raise ValueError("Station sales comparison requires exact line and station keys")
        keys.append((line, station))
    if len(set(keys)) != len(keys):
        raise ValueError("Station sales comparison repeats a station")

    manifest = ledger.manifest(DATASET)
    release_first, last = _year(manifest.get("from")), _year(manifest.get("through"))
    sources = _links(manifest.get("sourceUrl"))
    if release_first > last or not sources or manifest.get("frequency") != "fiscalYear":
        raise ValueError("Invalid station sales publication period or source")
    periods = list(range(max(release_first, last - years + 1), last + 1))
    selected = [_station_rows(ledger, *key, release_first, last) for key in keys]
    if not any(year in selected[0][1] for year in periods):
        return []
    matched = [(label, records) for label, records in selected if label is not None]

    method = ("近畿圏不動産流通機構「年刊市況レポート」表23の中古マンション成約を対象に、"
              "公表された路線と駅名が一致する行を抽出。年度は4月から翌年3月です。")
    if len(matched) == 2:
        method += "比較先は案件ごとに指定した駅です。"
    caution = ("年報の駅集計は駅からの一定半径や開発区域とは異なります。"
               "成約した住戸は年度や駅によって築年数や専有面積などの構成が異なります。"
               "平均値の変化から個別住戸の値動きや事業の影響は特定できません。")
    if len(matched) < len(keys):
        caution += "指定された比較駅は、路線と駅名が一致する集計を確認できませんでした。"
    if periods[0] < 2021:
        caution += "2020年度以前の注記では、2025年度に明記された専有面積の下限を確認できません。"

    tables = []
    for table_id, field, title, unit in MEASURES:
        prices = field in ("unitManYenM2", "priceManYen")
        series = []
        for label, records in matched:
            observations = [records.get(year, {}) for year in periods]
            values = [row.get(field) if not prices or row.get("count", 0) >= MINIMUM_PRICE_COUNT else None
                      for row in observations]
            series.append({"label": label, "values": values, "counts": [row.get("count") for row in observations]})
        if table_id != "station_price" and not any(value is not None for row in series for value in row["values"]):
            continue

        reader = _price_reading if table_id == "station_price" else _level_reading
        summary = "".join(reader(row, periods, unit) for row in series)
        if table_id == "station_price" and len(series) == 2:
            a, b = (row["values"][-1] for row in series)
            if a is not None and b is not None and a != b:
                higher, lower = series if a > b else series[::-1]
                summary += f"{last}年度は{higher['label']}が{lower['label']}を{abs(a - b):,.2f}{unit}上回りました。"

        metric_note = "欠測は空欄、年次の記載がない駅の成約件数は不明です。"
        if prices:
            metric_note += f"成約件数が{MINIMUM_PRICE_COUNT}件未満の年度は価格を空欄にします。"
        if table_id == "station_total":
            metric_note += "平均成約価格は原表の価格欄を使います。"
        elif table_id == "station_floor":
            metric_note += "平均専有面積は原表の専有面積欄を使います。"
        small_sample_note = ""
        if not prices and any(
            value is not None and count < MINIMUM_PRICE_COUNT
            for row in series for value, count in zip(row["values"], row["counts"], strict=True)
        ):
            feature = "平均築年数" if table_id == "station_age" else "平均専有面積"
            small_sample_note = f"成約が少ない年度は数件の成約で{feature}が変わりやすくなります。"
        table_sources = sources
        if REINS_INDEX in sources:
            report_pages = (
                TABLE_23_REPORT_PAGES[year] for i, year in enumerate(periods)
                if year in TABLE_23_REPORT_PAGES and any(row["counts"][i] is not None for row in series)
            )
            table_sources = _links(*report_pages, *sources)
        tables.append({
            "id": table_id, "title": title, "dataset": DATASET, "unit": unit, "periodKind": "fiscal_year",
            "periods": [str(year) for year in periods], "series": series, "summary": summary,
            "method": method + metric_note, "caution": caution + small_sample_note, "sources": table_sources,
            "credit": "公益社団法人近畿圏不動産流通機構「年刊市況レポート」表23",
        })
    return tables
