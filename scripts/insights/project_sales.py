"""Aggregate one manually obtained XIT001 response without retaining transactions."""

from decimal import Decimal
import re
from statistics import median


DATASET = "mlit-xit001"
SOURCE = "https://www.reinfolib.mlit.go.jp/"
MANUAL = SOURCE + "help/apiManual/xit001/"
PROPERTY_TYPES = {"中古マンション等", "宅地(土地)", "宅地(土地と建物)", "農地", "林地"}
MINIMUM_COUNT = 10
# The 2021 release covers only part of the first quarter. Start four-year windows in 2022 or later.
FIRST_END_YEAR = 2026
GROUPS = ("district", "peers")
QUARTERS = {"annual": [1, 2, 3, 4], "half": [1, 2]}


def _validate_scope(code, district):
    if (not isinstance(code, str) or not re.fullmatch(r"[0-9]{5}", code)
            or not 1 <= int(code[:2]) <= 47 or code[2:] == "000"):
        raise ValueError("XIT001 requires a five-digit municipality or ward code")
    if not isinstance(district, str) or not district or district.strip() != district:
        raise ValueError("XIT001 requires an exact district name")


def _year(year):
    if isinstance(year, str) and re.fullmatch(r"[0-9]{4}", year):
        year = int(year)
    if type(year) is not int or not 2021 <= year <= 9999:
        raise ValueError("XIT001 closed sale data requires a calendar year from 2021 onward")
    return year


def _positive_integer(raw, *, grouped=False):
    # TradePrice is published as an integer in yen. Area also uses comma grouping.
    if isinstance(raw, str):
        raw = raw.strip()
        if grouped and re.fullmatch(r"[1-9][0-9]{0,2}(?:,[0-9]{3})+", raw):
            raw = raw.replace(",", "")
        if not re.fullmatch(r"[0-9]{1,16}", raw):
            return None
        raw = int(raw)
    return raw if type(raw) is int and 0 < raw <= (1 << 53) - 1 else None


def _sample(by_quarter, required):
    quarters = [quarter for quarter in required if by_quarter[quarter]]
    values = [price for quarter in quarters for price in by_quarter[quarter]]
    count = len(values)
    value = float(round(median(values), 6)) if quarters == required and count >= MINIMUM_COUNT else None
    return {"count": count, "quarters": quarters, "median": value}


def summarize_sales(data, code, year, district) -> dict:
    """Summarize the XIT001 data array requested by city, year and priceClassification=02."""
    _validate_scope(code, district)
    year = _year(year)
    if not isinstance(data, list):
        raise ValueError("XIT001 requires a data array")
    # For single-digit prefectures, XIT001 may omit the code's initial zero.
    codes = {code, code.removeprefix("0")}
    period_pattern = re.compile(rf"{year}年第([1-4])四半期")
    groups = {key: {quarter: [] for quarter in QUARTERS["annual"]} for key in GROUPS}
    for row in data:
        if not isinstance(row, dict):
            raise ValueError("Invalid XIT001 record")
        municipality, kind, period = (row.get(key) for key in ("MunicipalityCode", "Type", "Period"))
        if not isinstance(municipality, str) or municipality not in codes or row.get("PriceCategory") != "成約価格情報":
            raise ValueError("XIT001 contains a different municipality or price category")
        if not isinstance(kind, str) or kind not in PROPERTY_TYPES:
            raise ValueError("Unknown XIT001 property type")
        match = period_pattern.fullmatch(period) if isinstance(period, str) else None
        if match is None:
            raise ValueError("Invalid XIT001 quarter or year")
        if kind != "中古マンション等":
            continue

        name = row.get("DistrictName")
        if name is None or (isinstance(name, str) and not name.strip()):
            continue
        if not isinstance(name, str) or name != name.strip():
            raise ValueError("Invalid XIT001 district name")
        area = _positive_integer(row.get("Area"), grouped=True)
        yen = _positive_integer(row.get("TradePrice"))
        if area is not None and yen is not None:
            group = "district" if name == district else "peers"
            groups[group][int(match[1])].append(Decimal(yen) / (area * 10_000))

    return {
        "areaCode": code, "year": year, "district": district,
        **{window: {key: _sample(group, required) for key, group in groups.items()}
           for window, required in QUARTERS.items()},
    }


def _validate_sample(sample, required):
    if not isinstance(sample, dict) or sample.keys() != {"count", "quarters", "median"}:
        raise ValueError("Invalid XIT001 sample summary")
    count, quarters, value = (sample[key] for key in ("count", "quarters", "median"))
    if (type(count) is not int or not isinstance(quarters, list)
            or any(type(quarter) is not int or quarter not in required for quarter in quarters)
            or quarters != sorted(set(quarters)) or count < len(quarters) or bool(count) != bool(quarters)):
        raise ValueError("Invalid XIT001 sample count or quarter coverage")
    if count >= MINIMUM_COUNT and quarters == required:
        if type(value) not in (int, float) or not 0 <= value <= (1 << 53) / 10_000:
            raise ValueError("Invalid XIT001 median")
    elif value is not None:
        raise ValueError("Ineligible XIT001 sample contains a published median")


def validate_summaries(summaries, code, district):
    _validate_scope(code, district)
    if not isinstance(summaries, list):
        raise ValueError("XIT001 comparisons require a list of annual summaries")
    indexed = {}
    for item in summaries:
        if (not isinstance(item, dict) or item.keys() != {"areaCode", "year", "district", "annual", "half"}
                or item["areaCode"] != code or item["district"] != district
                or type(item["year"]) is not int):
            raise ValueError("XIT001 comparison scope differs from its summary")
        year = _year(item["year"])
        if year in indexed:
            raise ValueError("XIT001 comparisons require one summary per calendar year")
        for window, required in QUARTERS.items():
            if not isinstance(item[window], dict) or item[window].keys() != set(GROUPS):
                raise ValueError("Invalid XIT001 comparison groups")
            for sample in item[window].values():
                _validate_sample(sample, required)
        for key in GROUPS:
            annual, half = item["annual"][key], item["half"][key]
            first_half = [quarter for quarter in annual["quarters"] if quarter <= 2]
            second_half_count = len(annual["quarters"]) - len(first_half)
            if (half["quarters"] != first_half or annual["count"] < half["count"] + second_half_count
                    or (not second_half_count and annual["count"] != half["count"])):
                raise ValueError("XIT001 annual and first-half coverage do not agree")
        indexed[year] = item
    return indexed


def sales_method(window):
    span = "暦年の1〜12月" if window == "annual" else "各年1〜6月（日付は集計期間の末日）"
    return ("広さ・築年を問わず、公表成約価格（円）を専有面積（㎡）と1万で割り、各事例の㎡単価の中央値を求めた。"
            f"対象期間は{span}。各区分で対象{len(QUARTERS[window])}四半期すべてに有効な事例があり、"
            f"合計{MINIMUM_COUNT}件以上の場合に中央値を表示する。")


def sales_comparisons(summaries, code, area_name, district, *, end_year=None) -> list[dict]:
    """Use four prior full years and two first halves ending in the target year.

    The latest supplied year is the default target, with 2026 as the earliest target.
    """
    _validate_scope(code, district)
    if not isinstance(area_name, str) or not area_name or area_name.strip() != area_name:
        raise ValueError("A municipality or ward name is required for XIT001 comparisons")
    indexed = validate_summaries(summaries, code, district)
    if end_year is None:
        end_year = max(FIRST_END_YEAR, max(indexed, default=FIRST_END_YEAR))
    else:
        end_year = _year(end_year)
        if end_year < FIRST_END_YEAR:
            raise ValueError(f"XIT001 comparison end year must be {FIRST_END_YEAR} or later")
    return district_tables({district: indexed}, area_name, end_year)


def district_tables(samples_by_name, area_name, end_year):
    """Use each district only once. Complements are meaningful for a single focus district."""
    multiple = len(samples_by_name) > 1
    names = list(samples_by_name)
    selection = (f"公表地区名が{'・'.join(names)}のいずれかと完全一致する事例を地区ごとに比較。" if multiple else
                 f"地区名が「{names[0]}」に完全一致する事例と同じ市区内のその他の地区を比較。")
    method = (f"国土交通省「不動産情報ライブラリ」の成約価格情報（XIT001）で{area_name}の「中古マンション等」を集計。"
              + selection + "地区名のない事例は除外。")
    scope = f"{area_name}の地区別" if multiple else f"{names[0]}と{area_name}内のその他の地区"
    groups = [(name, "district", data) for name, data in samples_by_name.items()]
    if not multiple:
        groups.append((f"{area_name}内のその他の地区", "peers", samples_by_name[names[0]]))
    caution = (
        "件数は㎡単価を計算できた公表事例数。公表価格・面積は丸められており、時期や地区で事例の広さ・築年・立地などの構成が異なる。"
        "集計範囲は公表上の地区名による。中央値の変化には物件構成の変化も含まれ、個別物件の値上がり率や開発の効果は特定できない。"
        "事例の追加や訂正によって集計値は変わり得る。提供情報の最新性、正確性、完全性等は保証されていない。"
    )
    tables = []
    for window, years, title in (
        ("annual", range(end_year - 4, end_year), "通年"),
        ("half", range(end_year - 1, end_year + 1), "上半期"),
    ):
        series = []
        for label, key, indexed in groups:
            samples = [indexed[year][window][key] if year in indexed else {} for year in years]
            series.append({"label": label, "values": [sample.get("median") for sample in samples],
                           "counts": [sample.get("count") for sample in samples]})
        missing = []
        if multiple:
            missing = [r["label"] for r in series if all(v is None for v in r["values"])]
            series = [r for r in series if r["label"] not in missing]
            if len(series) < 2:
                continue
        comparable = [i for i in range(len(years)) if all(row["values"][i] is not None for row in series)]
        if not comparable:
            continue
        last = comparable[-1]
        values = "、".join(
            f"{row['label']}は{row['values'][last]:,.2f}万円/㎡（{row['counts'][last]:,}件）" for row in series
        )
        summary = f"{years[last]}年の{title}の成約㎡単価中央値は、{values}だった。"
        if window == "half" and len(comparable) == 1:
            missing_year = next(year for i, year in enumerate(years) if i not in comparable)
            label = "全地区" if multiple else "両区分"
            summary += f"{missing_year}年の上半期は、{label}の比較に必要な事例を確認できなかった。"
        if missing:
            summary += f"比較可能な期間がない{'、'.join(missing)}は表示していません。"
        tables.append({
            "id": f"sales_{window}",
            "title": f"{scope}の中古マンション成約㎡単価中央値（{title}）",
            "dataset": DATASET, "unit": "万円/㎡", "periodKind": "year" if window == "annual" else "date",
            "periods": [str(year) if window == "annual" else f"{year}-06-30" for year in years],
            "series": series,
            "summary": summary,
            "method": method + sales_method(window),
            "caution": caution,
            "sources": [SOURCE, MANUAL],
            "credit": "国土交通省「不動産情報ライブラリ」成約価格情報（XIT001）をもとに街模様が加工。",
        })
    return tables
