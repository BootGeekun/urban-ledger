"""Annual apartment starts for a project municipality and its peer wards."""

from decimal import Decimal, ROUND_HALF_UP
import re

from .housing import _delta_text, _links, _normalized_name, _percent
from .inputs import CODE, regions


DATASET = "housing-starts"
REGISTRY = "resident-registry"
TENURES = {
    "rental": ("rentalApartmentUnits", "貸家共同住宅"),
    "condo": ("condoForSaleUnits", "分譲共同住宅"),
}
TOKYO_WARDS = {f"131{number:02d}" for number in range(1, 24)}
SMALL_BASE = 10


def _name(value):
    # Table 18 uses ヶ in some official names that the registry writes with ケ.
    return _normalized_name(value).replace("ヶ", "ケ")


def _release_years(manifest, dataset=DATASET):
    years = manifest.get("years")
    if (not isinstance(years, list) or not years
            or any(type(year) is not int or not 1000 <= year <= 9999 for year in years)
            or len(set(years)) != len(years)):
        raise ValueError(f"Invalid {dataset} publication years")
    verification = manifest.get("yearlyVerification")
    if not isinstance(verification, list):
        raise ValueError(f"Invalid {dataset} annual verification")
    sources = {}
    for row in verification:
        if not isinstance(row, dict):
            raise ValueError(f"Invalid {dataset} annual verification row")
        year, source = row.get("year"), row.get("source")
        if type(year) is not int or year not in years or year in sources or not _links(source):
            raise ValueError(f"Invalid {dataset} annual source: {year!r}")
        sources[year] = source
    return years, sources


def _area_values(ledger, code, area, field, published_years, parent_name=""):
    doc = ledger.area(DATASET, code)
    if doc is None:
        return {}, set()
    if not isinstance(doc, dict) or not isinstance(doc.get("annual"), list):
        raise ValueError(f"Invalid housing starts area: {code}")

    name = _name(area["areaName"])
    kind = area["geographyType"]
    names = {name}
    if kind == "designated_city_ward":
        names.add(name.removeprefix(_name(parent_name)))
    elif kind == "special_ward_area":
        names.add("特別区部")

    values = {}
    seen = set()
    for row in doc["annual"]:
        if not isinstance(row, dict):
            raise ValueError(f"Invalid housing starts annual row: {code}")
        year = row.get("year")
        if type(year) is not int or year in seen or year not in published_years:
            raise ValueError(f"Invalid housing starts year: {code} {year!r}")
        seen.add(year)
        source_name, source_kind = row.get("sourceAreaName"), row.get("geographyType")
        if not isinstance(source_name, str) or not _name(source_name) or not isinstance(source_kind, str) or not source_kind:
            raise ValueError(f"Invalid housing starts geography: {code} {year}")
        value = row.get(field)
        markers = row.get("sourceMarkers", {})
        if (field not in row or (value is not None and (type(value) is not int or value < 0))
                or not isinstance(markers, dict)
                or (field in markers and (value is not None or not isinstance(markers[field], str) or not markers[field]))):
            raise ValueError(f"Invalid housing starts count: {code} {year} {field}")
        if kind == source_kind and _name(source_name) in names:
            values[year] = value
    return values, seen


def _ward_members(active, parent):
    wards = {key: row for key, row in active.items() if row["parent"] == parent}
    if parent == "13100" and wards.keys() != TOKYO_WARDS:
        raise ValueError("Incomplete Tokyo special ward catalog")
    return wards


def _other_wards(ledger, active, code, area, local, local_years, field, published_years, periods):
    parent = area["parent"]
    wards = _ward_members(active, parent)
    if parent == "13100":
        parent_area = {"areaName": "東京都特別区部", "geographyType": "special_ward_area"}
        label = "東京都のその他22特別区の合計"
        old_years = set()
    else:
        parent_area = active[parent]
        label = f"{parent_area['areaName']}のその他{len(wards) - 1}区の合計"
        old_years = set()
        # The registry includes retired codes. Calendar-year observation rows,
        # not the registry's January boundary dates, determine the old roster.
        for row in ledger.catalog():
            key = row["areaCode"]
            if (key not in wards and key[:2] == parent[:2] and row["geographyType"] == "designated_city_ward"
                    and _name(row["areaName"]).startswith(_name(parent_area["areaName"]))):
                _, seen = _area_values(ledger, key, row, field, published_years, parent_area["areaName"])
                old_years.update(seen)

    first_registry_year = min(ledger.manifest("resident-registry")["years"])
    first_current_year = max(row["firstYear"] for row in wards.values())
    if first_current_year == first_registry_year:
        first_current_year = min(published_years)
    if old_years:
        first_current_year = max(first_current_year, max(old_years) + 1)

    siblings = [_area_values(ledger, key, row, field, published_years, parent_area["areaName"])[0]
                for key, row in wards.items() if key != code]
    if not siblings:
        raise ValueError(f"Incomplete designated city ward catalog: {parent}")

    total, total_years = _area_values(ledger, parent, parent_area, field, published_years)
    result = {}
    for year in periods:
        if (year < first_current_year
                or (year in local_years and year not in local) or (year in total_years and year not in total)):
            continue
        counts = [values.get(year) for values in siblings]
        if None in counts:
            continue
        count = sum(counts)
        city_count, local_count = total.get(year), local.get(year)
        if city_count is not None and (count > city_count or (local_count is not None and city_count != local_count + count)):
            raise ValueError(f"Housing starts city and ward counts differ: {parent} {year} {field}")
        result[year] = count
    return label, result, first_current_year


def _level_reading(label, values, periods):
    observed = [(year, values[year]) for year in periods if values.get(year) is not None]
    if not observed:
        return f"{label}は、対象期間に比較できる戸数を確認できませんでした。"
    year, value = observed[-1]
    latest = "" if year == periods[-1] else "値を確認できる直近の"
    reading = f"{label}は{latest}{year}年に{value:,}戸でした。"
    if len(observed) < 3:
        return reading
    peak = max(observed, key=lambda point: (point[1], point[0]))
    trough = min(observed, key=lambda point: (point[1], -point[0]))
    if peak[1] == trough[1]:
        return reading + f"{observed[0][0]}〜{year}年の確認値は毎回{value:,}戸でした。"
    notes = []
    for title, (extreme_year, count) in (("最多", peak), ("最少", trough)):
        ties = "（同数の年あり）" if sum(value == count for _, value in observed) > 1 else ""
        notes.append(f"{title}は{extreme_year}年の{count:,}戸{ties}")
    return reading + f"{observed[0][0]}〜{year}年の確認値で" + "、".join(notes) + "でした。"


def _change_reading(label, values, year):
    before, after = values.get(year - 1), values.get(year)
    if before is None or after is None:
        return f"{label}は{year}年の前年比を確認できません。"
    delta = _delta_text(after - before, "戸")
    base = f"{label}は{year - 1}年の{before:,}戸から{year}年に{delta}"
    if before == 0:
        return base + "でした。前年が0戸のため率は算出できません。"
    low = "、前年10戸未満" if before < SMALL_BASE else ""
    return base + f"（前年比{_percent((after - before) / before * 100)}{low}）でした。"


def supply_comparisons(ledger, code, *, tenure="rental", years=8) -> list[dict]:
    """Compare published calendar-year levels and adjacent-year growth rates."""
    if not isinstance(code, str) or not CODE.fullmatch(code):
        raise ValueError(f"Invalid housing starts area code: {code!r}")
    if not isinstance(tenure, str) or tenure not in TENURES:
        raise ValueError(f"Invalid housing starts tenure: {tenure!r}")
    if type(years) is not int or years < 1:
        raise ValueError(f"Invalid housing starts period length: {years!r}")

    active = regions(ledger)
    area = active.get(code)
    if area is None:
        return []
    field, measure = TENURES[tenure]
    published_years, sources = _release_years(ledger.manifest(DATASET))
    last = max(published_years)
    first = max(min(published_years), last - years + 1)
    periods = range(first, last + 1)
    parent = area["parent"]
    parent_name = active[parent]["areaName"] if parent and parent != "13100" else ""
    local, local_years = _area_values(ledger, code, area, field, published_years, parent_name)
    local = {year: value for year, value in local.items() if year in sources}
    peers = {}
    boundary_note = ""
    if parent:
        peer, counts, first_current_year = _other_wards(
            ledger, active, code, area, local, local_years, field, published_years, range(first - 1, last + 1),
        )
        local = {year: value for year, value in local.items() if year >= first_current_year}
        if first_current_year > first:
            boundary_note = f"現行の区構成を確認できる{first_current_year}年以降を掲載します。"
        peers[peer] = {year: value for year, value in counts.items() if year in sources}
    if not any(local.get(year) is not None for year in periods):
        return []

    series = {area["areaName"]: local, **peers}
    combined = "比較対象は対象区を除く全区の戸数の合計です。" if peers else ""
    method = ("国土交通省の住宅着工統計第18表で、建て方が共同住宅、構造が総計に当たる暦年の着工を集計。"
              f"{combined}{boundary_note}欠測・原表の記号・区域を照合できない年は空欄とし、公表値の0戸を区別します。")
    caution = "集計範囲は市区全域です。着工は工事開始時点の戸数で、竣工や入居までには時間差があります。着工戸数だけで個別事業の影響や将来の需給は判断できません。"
    title_scope = "と".join(series)
    common = {"dataset": DATASET, "periodKind": "year", "periods": [str(year) for year in periods]}
    levels = {
        **common, "id": f"housing_starts_{tenure}", "title": f"{measure}の着工戸数（{title_scope}）", "unit": "戸",
        "series": [{"label": label, "values": [values.get(year) for year in periods]} for label, values in series.items()],
        "summary": "".join(_level_reading(label, values, periods) for label, values in series.items()),
        "method": method, "caution": caution,
        "sources": _links(*(sources[year] for year in periods if any(values.get(year) is not None for values in series.values()))),
    }
    changes = {
        label: {year: (values[year] - values[year - 1]) / values[year - 1] * 100 for year in periods
                if values.get(year) is not None and values.get(year - 1, 0)}
        for label, values in series.items()
    }
    readings = "".join(_change_reading(label, values, last) for label, values in series.items())
    change_years = {year for values in changes.values() for year in values}
    if not change_years:
        levels["summary"] += readings
        return [levels]

    small_base = any(0 < series[label][year - 1] < SMALL_BASE for label, values in changes.items() for year in values)
    growth = {
        **common, "id": f"housing_starts_{tenure}_yoy", "title": f"{measure}の着工戸数の前年比（{title_scope}）", "unit": "%",
        "series": [{"label": label, "values": [values.get(year) for year in periods]} for label, values in changes.items()],
        "summary": readings,
        "method": "同じ区域で集計できる連続2暦年の戸数から増減率を計算。前年が0戸、またはどちらかの年が空欄の場合は算出しません。",
        "caution": ("前年が10戸未満の比較では数戸の差でも増減率が大きくなります。" if small_base else "") + caution,
        "sources": _links(*(sources[year] for year in sorted(change_years | {year - 1 for year in change_years}))),
    }
    return [levels, growth]


def _annual_households(ledger, area, years):
    code = area["areaCode"]
    doc = ledger.area(REGISTRY, code)
    if doc is None:
        return {}
    if (not isinstance(doc, dict) or doc.get("areaCode") != code or not isinstance(doc.get("annual"), list)):
        raise ValueError(f"Invalid resident register area: {code}")
    seen, counts = set(), {}
    for row in doc["annual"]:
        year = row.get("year") if isinstance(row, dict) else None
        if type(year) is not int or year in seen:
            raise ValueError(f"Invalid or duplicate resident register year: {code}")
        seen.add(year)
        if year not in years:
            continue
        households = row.get("households")
        if households is not None and (type(households) is not int or households < 0):
            raise ValueError(f"Invalid resident register household count: {code} {year}")
        identity = row.get("authorityCode")
        name = row.get("areaName")
        if (isinstance(identity, str) and re.fullmatch(rf"{code}[0-9]", identity)
                and isinstance(name, str) and _name(name) == _name(area["areaName"])
                and row.get("geographyType") == area["geographyType"] and row.get("sourceKind") == "official"
                and row.get("referenceDate") == f"{year}-01-01" and households):
            counts[year] = households
    return counts


def supply_intensity(ledger, code, tables) -> list[dict]:
    """Normalize published apartment starts by same-area households on January 1."""
    if not isinstance(code, str) or not CODE.fullmatch(code):
        raise ValueError(f"Invalid housing starts area code: {code!r}")
    level_ids = {f"housing_starts_{tenure}": tenure for tenure in TENURES}
    levels = [table for table in tables if table.get("id") in level_ids]
    if not levels:
        return []
    if len(levels) != 1 or not isinstance(levels[0].get("periods"), list) or not levels[0]["periods"]:
        raise ValueError("Provide one apartment starts level table")
    level = levels[0]
    tenure = level_ids[level["id"]]
    periods = level["periods"]
    # Reuse the source's ward roster and boundary checks before adding a separate denominator.
    checked = supply_comparisons(ledger, code, tenure=tenure, years=len(periods))
    if not checked or any(level.get(key) != checked[0][key]
                          for key in ("dataset", "unit", "periodKind", "periods", "series", "sources")):
        raise ValueError("Housing starts level does not match the adopted area, periods, and counts")
    active = regions(ledger)
    area = active[code]
    parent = area["parent"]
    cohorts = [[area]]
    if parent:
        cohorts.append([ward for key, ward in _ward_members(active, parent).items() if key != code])

    years = [int(year) for year in periods]
    _, registry_sources = _release_years(ledger.manifest(REGISTRY), REGISTRY)
    verifiable_years = set(years) & registry_sources.keys()
    denominators, series = [], []
    for row, cohort in zip(level["series"], cohorts, strict=True):
        household_rows = [_annual_households(ledger, member, verifiable_years) for member in cohort]
        bases = [sum(rows[year] for rows in household_rows) if all(year in rows for rows in household_rows) else None
                 for year in years]
        ratios = [float((Decimal(1_000 * starts) / base).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
                  if starts is not None and base else None for starts, base in zip(row["values"], bases, strict=True)]
        denominators.append(bases)
        series.append({"label": row["label"], "values": ratios})
    comparable = [i for i, year in enumerate(years) if all(row["values"][i] is not None for row in series)]
    if not comparable:
        return []
    latest = comparable[-1]
    reading = "、".join(
        f"{row['label']}{row['values'][latest]:,.2f}戸（{original['values'][latest]:,}戸／{base[latest]:,}世帯）"
        for row, original, base in zip(series, level["series"], denominators, strict=True)
    )
    used_years = [year for i, year in enumerate(years) if any(row["values"][i] is not None for row in series)]
    measure = TENURES[tenure][1]
    scope = ("比較先は同じ市・特別区部の対象区を除いた全区です。着工戸数・全世帯数をそれぞれ合計してから比率を算出。"
             if parent else "対象は市区全域です。")
    return [{
        "id": "starts_intensity", "dataset": DATASET, "title": f"全世帯1,000世帯当たりの{measure}着工戸数",
        "periodKind": "year", "unit": "戸／千世帯", "periods": periods, "series": series,
        "summary": f"{years[latest]}年の1,000世帯当たりの着工戸数は、{reading}でした。",
        "method": (f"住宅着工統計第18表の暦年の着工戸数を、同じ区域の同年1月1日の住民基本台帳の全世帯数で割り、1,000倍。{scope}"
                   "いずれかを照合できない年は空欄。"),
        "caution": ("分母は持ち家などを含む全世帯です。工事が始まった戸数を地域の世帯規模で比較する指標で、"
                    "個別事業の供給戸数、竣工・入居戸数、空室率や賃貸需要の測定には使えません。"),
        "sources": _links(*level["sources"], *(registry_sources[year] for year in used_years)),
        "credit": "国土交通省「住宅着工統計」第18表、総務省「住民基本台帳に基づく人口、人口動態及び世帯数」をもとに街模様が加工。",
    }]
