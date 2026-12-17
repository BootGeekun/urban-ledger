"""Market, station and project context only where the requested area has matching evidence."""
from .inputs import MARKETS
from .model import Analysis
from .stations import add_nearby_station

# An editorial rule to keep a change based on a handful of trades out of the lead.
# It is not a confidence interval or a statement about statistical significance.
MIN_CONTRACTS = 10
COLUMNS = ["station", "propertyType", "stage", "period", "count", "priceManYen",
           "unitManYenM2", "ageYears", "areaM2"]
PROJECT_FIELDS = {
    "completionOrPlanned": "完了（予定）年月日",
    "lastChange": "最終変更年月日",
    "remarks": "摘要",
}


def _month(value, offset=0):
    year, month = map(int, value.split("-"))
    year, month = divmod(year * 12 + month - 1 + offset, 12)
    return f"{year:04}-{month + 1:02}"


def _month_label(period):
    return f"{period[:4]}年{int(period[-2:])}月"


def _window_label(end):
    start = _month(end, -2)
    if start[:4] == end[:4]:
        return f"{end[:4]}年{int(start[-2:])}〜{int(end[-2:])}月"
    return f"{_month_label(start)}〜{_month_label(end)}"


def _enough(row):
    return row and row[4] is not None and row[4] >= MIN_CONTRACTS and row[6] and row[6] > 0


def _market_pair(rows, month):
    earlier, latest = rows.get(_month(month, -12)), rows.get(month)
    if _enough(earlier) and _enough(latest):
        return earlier, latest


def _diverging(pair):
    if not pair:
        return False
    before, after = pair
    return after[6] >= before[6] * 1.05 and after[4] <= before[4] * 0.95


def _series(a, dataset, rows, kind, stage, through):
    label = "中古マンション" if kind == "condo" else "住宅地"
    scope = f"{label}（専有面積350㎡未満）" if dataset == "reins-west" else label
    action = {"contract": "成約", "new": "新規登録", "inventory": "在庫"}[stage]
    east = dataset == "reins-east"
    prior = _month(through, -12)
    period = f"{prior}/{through}"
    earlier_label = _window_label(prior) if east else _month_label(prior)
    latest_label = _window_label(through) if east else _month_label(through)
    span = f"{earlier_label}と{latest_label}"
    counts_label = "成約報告の月平均件数" if east else "成約報告件数"
    code = f"{kind}_{stage}"
    if stage == "contract":
        pair = _market_pair(rows, through)
        if pair is None:
            observations = [rows.get(month) for month in (prior, through)]
            counts = "、".join(
                f"{row[4]:,}件" if row and row[4] is not None else "公表値なし" for row in observations
            )
            a.limit(f"{a.name}の{scope}の{span}で、{counts_label}は順に{counts}です。"
                    f"両期間で{MIN_CONTRACTS}件以上かつ平均㎡単価がそろう場合に比較します。")
            return
        before, after = pair
        unit_change = after[6] - before[6]
        count_change = after[4] - before[4]
        values = dict(before=before[6], after=after[6], beforeCount=before[4], afterCount=after[4],
                      percent=round((after[6] / before[6] - 1) * 100, 2),
                      beforePrice=before[5], afterPrice=after[5], windowMonths=3 if east else 1)
        text = (f"{a.name}の{scope}のレインズ集計で{span}を比べると、"
                f"平均成約㎡単価は{before[6]:,.2f}万円/㎡から{after[6]:,.2f}万円/㎡"
                f"（{values['percent']:+.2f}%）、{counts_label}は{before[4]:,}件から{after[4]:,}件です。")
        if before[5] and after[5]:
            first_price, last_price = (f"{row[5]:,.2f}".rstrip("0").rstrip(".") for row in pair)
            text += f"平均成約総額は{first_price}万円から{last_price}万円です。"
            if unit_change * (after[5] - before[5]) < 0:
                text += "平均㎡単価と平均総額は逆方向に動きました。"
                a.mark(f"{kind}_unit_price_total_price_opposite")
        if east:
            text += "各期間の価格も、月別平均を3か月で単純平均しています。"
        text += "面積や築年数など、成約した物件の構成によって平均は変わります。" if kind == "condo" else (
            "面積や立地など、成約した土地の構成によって平均は変わります。")
        if unit_change > 0 and count_change < 0:
            a.mark(f"{kind}_unit_price_up_count_down")
        # Do not count overlapping three-month means as successive independent months.
        preceding = _month(through, -1)
        preceding_pair = _market_pair(rows, preceding)
        if not east and _diverging(pair) and _diverging(preceding_pair):
            earlier, latest = preceding_pair
            values.update(previousMonthBefore=earlier[6], previousMonthAfter=latest[6],
                          previousMonthBeforeCount=earlier[4], previousMonthAfterCount=latest[4])
            text += (f"{_month_label(preceding)}も前年同月比で平均㎡単価が"
                     f"{(latest[6] / earlier[6] - 1):+.1%}、成約報告件数が"
                     f"{(latest[4] / earlier[4] - 1):+.1%}でした。")
            a.mark(f"{kind}_unit_price_up_count_down_two_months")
        a.add(code, dataset, period, text, values, "万円/㎡・件・万円・％")
    else:
        before, after = rows.get(prior), rows.get(through)
        if not before or not after or before[4] is None or after[4] is None:
            return
        sample = "（各期間の月平均）" if east else ""
        text = (f"レインズが集計した{a.name}の{scope}の{action}件数{sample}は、"
                f"{span}で{before[4]:,}件から{after[4]:,}件になりました。")
        a.add(code, dataset, period, text, dict(before=before[4], after=after[4], windowMonths=3 if east else 1), "件")


def _markets(a):
    for dataset in MARKETS:
        doc = a.ledger.area(dataset, a.code)
        if not doc:
            continue
        if (doc["name"] not in (a.name, a.city["prefectureName"] + a.name)
                or doc["columns"] != COLUMNS or doc["frequency"] != "month"
                or doc["through"] != a.ledger.manifest(dataset)["through"]):
            raise ValueError(f"Unrecognized market series: {a.code} {dataset}")
        # Chubu only publishes land for Nagoya at this granularity.
        kind = "land" if dataset == "reins-chubu" else "condo"
        for stage in ("contract", "new", "inventory"):
            series = {}
            for row in doc["rows"]:
                if len(row) != len(COLUMNS):
                    raise ValueError("Invalid market row")
                if row[:3] == ["", kind, stage]:
                    if row[3] in series:
                        raise ValueError("Duplicate market period")
                    series[row[3]] = row
            if series:
                _series(a, dataset, series, kind, stage, doc["through"])


def _station(a):
    dataset = "station-passengers"
    doc = a.ledger.area(dataset, a.code)
    if not doc:
        add_nearby_station(a)
        return
    year = int(a.ledger.manifest(dataset)["through"])
    for station in doc["stations"]:
        pair = [[row for row in station["annual"] if row["year"] == y] for y in (year - 1, year)]
        if any(len(rows) != 1 for rows in pair):
            continue
        before, after = (rows[0] for rows in pair)
        if not all(row["availabilityCode"] == row["duplicateCode"] == 1 and
                   type(row["passengersPerDay"]) is int and row["passengersPerDay"] >= 0 and not row["note"]
                   for row in (before, after)):
            continue
        before, after = [row["passengersPerDay"] for row in (before, after)]
        a.add("station_" + station["stationCode"], dataset, f"{year - 1}/{year}",
              f"{a.name}にある{station['stationName']}駅（{station['operator']}・{station['line']}）の"
              f"1日当たり乗降客数は、{year - 1}年度に{before:,}人、{year}年度に{after:,}人でした。"
              "この事業者・路線の駅についての比較です。",
              dict(before=before, after=after, delta=after-before), "人/日",
              sources=[*a.ledger.sources(dataset), station["stationSource"]], station=station)


def _record(value):
    value = " ".join(value.split())
    if len(value) > 44:
        value = value[:44] + "…"
    return f"「{value}」" if value else "空欄"


def _project_example(row):
    before = row["previous"]["fields"]
    fields = [
        f"「{label}」が{_record(before[key])}から{_record(row[key])}"
        for key, label in PROJECT_FIELDS.items() if key in before
    ]
    return f"{row['name']}（当初決定欄{_record(row['initialDecision'])}）では" + "、".join(fields) + "に変わりました。"


def _redevelopment(a):
    dataset = "urban-redevelopment"
    doc = a.ledger.area(dataset, a.code)
    if not doc:
        return
    meta = a.ledger.manifest(dataset)
    prev = meta["previousEdition"]
    rows = [row for row in doc["rows"] if row["areaCodes"] == [a.code] and row.get("previous") and
            any(key in row["previous"]["fields"] for key in PROJECT_FIELDS)]
    if not rows:
        return
    examples = "".join(_project_example(row) for row in rows[:2])
    a.add("plan_revisions", dataset, f"{prev['asOf']}/{meta['asOf']}",
          f"{a.name}では、国の市街地再開発事業の調査表（{prev['asOf']}時点版と{meta['asOf']}時点版）で"
          f"名称と当初決定日などを照合できた地区のうち、{len(rows)}地区で記載が変わりました。"
          f"{examples}記載の変更だけで事業の進捗は判断できません。最新の状況は事業者の資料で確認できます。",
          {"changedDistricts": len(rows)}, "地区",
          sources=[prev["archiveSource"], meta["archiveSource"], prev["source"], meta["source"]])
    a.mark("plan_revision_recorded")


def analyze(a: Analysis):
    _markets(a)
    _station(a)
    _redevelopment(a)
