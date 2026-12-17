"""Comparisons within the adopted housing and residential land releases."""

import math
import re
import unicodedata

from .model import Analysis


FIRST_DOCUMENTED_RENT_CHANGE = "2014-01"


def _annual_rows(data, *, use_code=None):
    return {
        row["year"]: row
        for row in (data or {}).get("annual", [])
        if use_code is None or row.get("useCode") == use_code
    }


def _published_years(manifest):
    return sorted(manifest.get("years", []))


def _verification(manifest, year):
    return next((row for row in manifest.get("yearlyVerification", []) if row["year"] == year), {})


def _links(*values):
    return list(dict.fromkeys(
        value for value in values if isinstance(value, str) and re.fullmatch(r"https://\S+", value)
    ))


def _year_sources(manifest, *years):
    # A landing page for a different edition cannot stand in for an annual original.
    return _links(*(_verification(manifest, year).get("source") for year in years))


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _fmt(value):
    return f"{value:,.2f}".rstrip("0").rstrip(".") if isinstance(value, float) else f"{value:,}"


def _percent(value, digits=1):
    if value != 0 and round(value, digits) == 0:
        bound = 10 ** -digits
        return f"上昇幅{bound:.{digits}f}%未満" if value > 0 else f"下落幅{bound:.{digits}f}%未満"
    return f"{value:+.{digits}f}%" if value else f"{0:.{digits}f}%"


def _delta_text(delta, unit):
    if delta == 0:
        return "横ばい"
    direction = "増" if delta > 0 else "減"
    return f"{_fmt(abs(delta))}{unit}{direction}"


def _direction(a, signal, delta):
    direction = "up" if delta > 0 else "down" if delta < 0 else "flat"
    a.mark(f"{signal}_{direction}")


def _normalized_name(name):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", name or ""))


def _same_geography(before, after, name_field):
    return (before.get("geographyType") == after.get("geographyType")
            and _normalized_name(before.get(name_field)) == _normalized_name(after.get(name_field)))


def _land_value(row):
    value = row.get("medianYenPerM2")
    count = _count(row.get("pointCount"))
    return (value, count) if _number(value) and value > 0 and count else None


def _land_median_comparison(a, manifest, first, last, before, after, fact_id):
    sources = _year_sources(manifest, first, last)
    if len(sources) != 2:
        return False
    old_value, old_count = before
    value, count = after
    delta = value - old_value
    percent = delta / old_value * 100
    comparison = (f"各年の掲載地点の価格中央値は、{first}年{_fmt(old_value)}円/㎡（{old_count}地点）、"
                  f"{last}年{_fmt(value)}円/㎡（{count}地点）で、変化率は{_percent(percent)}です。")
    coverage = "5年前から毎年、住宅地の集計があります。" if fact_id == "land_price_5y" else ""
    a.add(fact_id, "land-rollups", f"{first}-01-01/{last}-01-01",
          f"{a.name}の住宅地公示地価の{comparison}{coverage}",
          {"before": old_value, "after": value, "delta": delta, "percent": percent,
           "beforePointCount": old_count, "afterPointCount": count}, "円/㎡", sources=sources)
    if fact_id == "land_price":
        _direction(a, "land_price", delta)
    return True


def _land(a):
    dataset = "land-rollups"
    manifest = a.ledger.manifest(dataset)
    year = int(manifest["through"])
    rows = _annual_rows(a.ledger.area(dataset, a.code), use_code="000")
    current = rows.get(year, {})
    level = _land_value(current)
    sources = _year_sources(manifest, year)
    if not level or not sources:
        a.limit(f"{year}年の住宅地の公示地価は、この地域の集計値と年別出典がそろいません。")
        return
    value, count = level
    a.add("land_level", dataset, f"{year}-01-01",
          f"{a.name}の{year}年1月1日の住宅地公示地価は、掲載{count}地点の中央値{_fmt(value)}円/㎡です。",
          {"medianYenPerM2": value, "pointCount": count}, "円/㎡", sources=sources)
    if count < 5:
        a.mark("land_small_sample")
        a.limit(f"{year}年の住宅地公示地価の集計は{count}地点です。地域内の場所による違いは標準地ごとに確認してください。")

    previous = year - 1
    before = _land_value(rows.get(previous, {}))
    if not before or not _land_median_comparison(a, manifest, previous, year, before, level, "land_price"):
        a.limit(f"{previous}年と{year}年の住宅地公示地価は、地域別の値と年別出典がそろわず、前年比を算出できません。")
        return
    if before[1] < 5:
        a.mark("land_small_sample")
        a.limit(f"{previous}年の住宅地公示地価の集計は{before[1]}地点です。")

    matched = _count(current.get("matchedPointCount"))
    percent = current.get("medianChangePct")
    unverified = _count(current.get("unverifiedPreviousPointCount", 0))
    method = _verification(manifest, year).get("comparison", {}).get("method")
    if matched and matched <= min(before[1], count) and _number(percent) and method and unverified is not None:
        excluded = f"（前年地点未確認の{unverified}地点を除く）" if unverified else ""
        a.add("land_sites", dataset, f"{previous}-01-01/{year}-01-01",
              f"{a.name}の住宅地公示地価は、{previous}年から{year}年に照合できた{matched}地点{excluded}で、地点別前年比の中央値が{_percent(percent, 2)}です。",
              {"percent": percent, "matchedPointCount": matched, "unverifiedPreviousPointCount": unverified},
              "%", sources=_year_sources(manifest, previous, year))
        _direction(a, "land_sites", percent)
        if matched < 5:
            a.mark("land_sites_small_sample")
            a.limit(f"{previous}年から{year}年の住宅地公示地価の前年比を確認できたのは{matched}地点です。")
    else:
        a.limit(f"{previous}年から{year}年の住宅地公示地価は、前年と照合した地点の前年比の中央値を確認できません。")

    long_period = range(year - 5, year + 1)
    five_years = [_land_value(rows.get(past, {})) for past in long_period]
    if all(five_years) and len(_year_sources(manifest, *long_period)) == len(long_period):
        _land_median_comparison(a, manifest, year - 5, year, five_years[0], level, "land_price_5y")


def _starts(a):
    dataset = "housing-starts"
    manifest = a.ledger.manifest(dataset)
    year = _published_years(manifest)[-1]
    rows = _annual_rows(a.ledger.area(dataset, a.code))
    latest, earlier = rows.get(year, {}), rows.get(year - 1, {})
    sources = _year_sources(manifest, year - 1, year)
    for fact_id, field, label in (
        ("rental_starts", "rentalApartmentUnits", "貸家"),
        ("condo_starts", "condoForSaleUnits", "分譲住宅"),
    ):
        value = _count(latest.get(field))
        before = _count(earlier.get(field))
        heading = f"{a.name}の新設共同住宅（{label}・全構造）の着工"
        if value is None or not _year_sources(manifest, year):
            a.limit(f"{year}年の新設共同住宅（{label}）の着工戸数は、この地域の値と年別出典がそろいません。")
            continue
        if before is None or len(sources) != 2 or not _same_geography(earlier, latest, "sourceAreaName"):
            a.add(f"{fact_id}_level", dataset, str(year),
                  f"{heading}は{year}年に{_fmt(value)}戸です。",
                  {"count": value}, "戸", sources=_year_sources(manifest, year))
            a.limit(f"{year - 1}年と{year}年の新設共同住宅（{label}）は、地域区分、値または年別出典がそろわず、着工戸数の前年比を確認できません。")
            continue
        delta = value - before
        a.add(fact_id, dataset, f"{year - 1}/{year}",
              f"{heading}は{year - 1}年{_fmt(before)}戸から{year}年{_fmt(value)}戸へ、{_delta_text(delta, '戸')}です。",
              {"before": before, "after": value, "delta": delta,
               "percent": delta / before * 100 if before else None}, "戸", sources=sources)
        _direction(a, fact_id, delta)


def _month_label(month):
    return f"{month[:4]}年{int(month[5:7])}月"


def _month_index(month):
    return int(month[:4]) * 12 + int(month[5:7]) - 1


def _retail_rent(a):
    dataset = "retail-rent"
    manifest = a.ledger.manifest(dataset)
    area_code = a.code
    row = a.ledger.area(dataset, area_code)
    if row is None and a.city.get("parent"):
        area_code = a.city["parent"]
        row = a.ledger.area(dataset, area_code)
    if row is None:
        a.limit("小売物価統計の月次の民営家賃は、この地域の調査値が掲載されていません。")
        return

    source_name = row["areaName"]
    is_parent = area_code != a.code
    area_name = a.name
    if is_parent:
        area_name = "東京都特別区部" if area_code == "13100" else re.sub(r"【[^】]*】", "", source_name).strip()
    reference = f"（{a.name}の参考）" if is_parent else ""
    scope = f"{area_name}の調査地区{reference}"
    numbers = {
        month: value for month, value in zip(row["months"], row["values"], strict=True)
        if _number(value) and value > 0
    }
    if not numbers:
        a.limit(f"{scope}の月次の民営家賃の掲載値がありません。")
        return
    last = max(numbers)
    first = f"{int(last[:4]) - 1:04d}{last[4:]}"
    value = numbers[last]
    through = manifest["through"]
    coverage_note = row.get("coverageNote") or source_name
    ended = re.search(r"(?:調査|掲載)終了(?:\s*】)?(?:\s*$|、)", coverage_note)
    latest_missing = last != through or any(month > last for month in row.get("unavailableMonths", []))
    changes = row.get("changes", [])
    recent_changes = [change for change in changes if first < change["month"] <= last]
    active_change = max((change for change in changes if change["month"] <= first),
                        key=lambda change: change["month"], default={})
    sources = _links(row.get("source"), manifest.get("source"), active_change.get("source"),
                     *(change.get("source") for change in recent_changes))
    if not sources:
        a.limit(f"{scope}の月次の民営家賃は、出典を確認できません。")
        return
    if is_parent:
        a.mark("rent_ancestor_scope")
    context = "調査・掲載終了前の最後の公表値です。" if ended else (
        "この地域で値を確認できる最後の月です。" if latest_missing else "")
    a.add("rent_level", dataset, last,
          f"{scope}の{_month_label(last)}の民営家賃は、延べ面積3.3㎡当たり月額{_fmt(value)}円です。{context}",
          {"value": value}, "円/月・3.3㎡", sources=sources, area_code=area_code, area_name=area_name)

    if ended:
        a.mark("rent_ended")
        a.limit(f"{scope}の民営家賃は調査または掲載が終了しています。最後の掲載値は{_month_label(last)}です。")
        return
    if latest_missing:
        a.mark("rent_latest_missing")
        a.limit(f"{scope}の民営家賃の最後の掲載値は{_month_label(last)}です。採用版の最終月（{_month_label(through)}）の値を確認できません。")
        return
    if recent_changes:
        a.mark("rent_survey_change")
        change_months = "・".join(_month_label(change["month"]) for change in recent_changes)
        a.limit(f"{scope}の民営家賃は{change_months}の調査地区変更をまたぐため、{_month_label(last)}の前年同月比を算出しません。")
        return
    if first < FIRST_DOCUMENTED_RENT_CHANGE:
        a.limit(f"{scope}の{_month_label(last)}の民営家賃は、前年同月までの調査地区の比較条件を確認できません。")
        return

    months = {_month_index(month) for month in numbers}
    months.difference_update(_month_index(month) for month in row.get("unavailableMonths", []))
    if not months.issuperset(range(_month_index(first), _month_index(last) + 1)):
        a.limit(f"{scope}の民営家賃は{_month_label(first)}から{_month_label(last)}の月次値に欠測があるため、前年同月比を算出しません。")
        return
    before = numbers[first]
    delta = value - before
    percent = delta / before * 100
    a.add("rent_change", dataset, f"{first}/{last}",
          f"{scope}の民営家賃（3.3㎡当たり月額）は{_month_label(first)}の{_fmt(before)}円から{_month_label(last)}の{_fmt(value)}円へ、前年同月比{_percent(percent, 2)}です。",
          {"before": before, "after": value, "delta": delta, "percent": percent}, "円/月・3.3㎡",
          sources=sources, area_code=area_code, area_name=area_name)
    _direction(a, "rent", delta)


def _housing_rent(a):
    dataset = "housing-rent"
    manifest = a.ledger.manifest(dataset)
    year = _published_years(manifest)[-1]
    row = _annual_rows(a.ledger.area(dataset, a.code)).get(year, {})
    survey = _verification(manifest, year)
    source = (survey.get("defaultAreaSource") or {}).get("source") or survey.get("source")
    if not _links(source):
        a.limit(f"{year}年の住宅・土地統計調査の平均支払家賃は、調査年の出典を確認できません。")
        return

    building_total = row.get("values", {}).get("0", {})
    band = "2"
    value = _count(building_total.get(band))
    fact_id, floor_area, note = "housing_rent", "30〜49㎡", ""
    if value is None:
        missing = f"{a.name}の{year}年の延べ面積30〜49㎡の平均支払家賃は、原表に数値の掲載がありません。"
        band = "3"
        value = _count(building_total.get(band))
        if value is None:
            a.limit(missing)
            return
        fact_id, floor_area = "housing_rent_50_69", "50〜69㎡"
        conditions = "50〜69㎡は面積条件の異なる集計です。"
        note = f"{missing}{conditions}"
        a.limit(note)
    amount = f"1住戸当たり月額{_fmt(value)}円" if value else "表章単位未満（原表は0円）"
    values = {"value": value}
    coverage = ""
    count_bands = manifest.get("rentBands", [])
    if (manifest.get("rentBandCountsUnit") == "戸" and count_bands
            and count_bands[0].get("code") == "00" and count_bands[0].get("label") == "総数"):
        counts = row.get("rentBandCounts", {}).get("0", {}).get(band, [])
        count = _count(counts[0]) if counts else None
        if count is not None:
            values["estimatedDwellings"] = count
            count_label = f"{_fmt(count)}戸" if count else "表章単位未満（原表は0戸）"
            coverage = f"この面積・建て方の民営借家は、公表推計で{count_label}です（家賃0円と不詳を含む総数）。"
            if count <= 100:
                a.mark("housing_rent_small_base")
    a.add(fact_id, dataset, survey.get("surveyDate", str(year)),
          f"{a.name}の{year}年の民営借家（専用住宅、建て方総数、延べ面積{floor_area}）の平均支払家賃の推計は{amount}です。"
          f"家賃0円の住戸と共益費・管理費を除きます。{coverage}{note}",
          values, "円/月・1住戸", sources=_links(source, survey.get("glossary")))


def _round_percentage(numerator, denominator):
    # Round the ratio to tenths of a percent, including exact ties.
    tenths, remainder = divmod(abs(numerator) * 1000, denominator)
    rounded = tenths + (2 * remainder >= denominator)
    return (-rounded if numerator < 0 else rounded) / 10


def _vacancy_values(row):
    total = _count(row.get("totalDwellings"))
    vacant = _count(row.get("vacantDwellings"))
    if not total or vacant is None or vacant > total:
        return None
    percent = _round_percentage(vacant, total)
    return {"totalDwellings": total, "vacantDwellings": vacant, "percent": percent,
            "rentalVacantDwellings": _count(row.get("rentalVacantDwellings"))}


def _vacancy(a):
    dataset = "housing-stock"
    manifest = a.ledger.manifest(dataset)
    years = _published_years(manifest)
    year = years[-1]
    rows = _annual_rows(a.ledger.area(dataset, a.code))
    row = rows.get(year, {})
    values = _vacancy_values(row)
    survey = _verification(manifest, year)
    date = survey.get("referenceDate", str(year))
    coverage = survey.get("coverageExclusions", {})
    restricted = a.code in coverage.get("affectedAreaCodes", [])
    source = row.get("verification", {}).get("source") or survey.get("source")
    sources = _links(source, coverage.get("source") if restricted else None)
    if not values or not source or not sources:
        a.limit(f"{year}年の空き家率は、この地域の総住宅数・空き家数と調査年の出典がそろわず算出できません。")
        return

    count = values["vacantDwellings"]
    total = values["totalDwellings"]
    percent = values["percent"]
    rental = values["rentalVacantDwellings"]
    scope = "の抽出対象地区" if restricted else ""
    extra = f"空き家のうち賃貸用は{_fmt(rental)}戸です。" if rental is not None else ""
    if count == 0 or rental == 0:
        extra += "公表戸数の0は表章単位未満です。"
    a.add("vacancy", dataset, date,
          f"{a.name}{scope}の{year}年の空き家率は概算{percent:.1f}%です（公表推計の総住宅{_fmt(total)}戸、空き家{_fmt(count)}戸）。{extra}",
          values, "%", sources=sources)
    if len(years) < 2:
        return
    previous_year = years[-2]
    previous_row = rows.get(previous_year, {})
    previous_survey = _verification(manifest, previous_year)
    old_coverage = previous_survey.get("coverageExclusions", {})
    if restricted or a.code in old_coverage.get("affectedAreaCodes", []):
        a.limit(f"{previous_year}年または{year}年は調査の抽出範囲に除外があるため、空き家率の調査年間比較を見送ります。")
        return
    before = _vacancy_values(previous_row)
    old_source = previous_row.get("verification", {}).get("source") or previous_survey.get("source")
    sources = _links(old_source, source)
    if not before or len(sources) != 2 or not _same_geography(previous_row, row, "areaName"):
        a.limit(f"{previous_year}年と{year}年は、地域区分、値または調査年の出典がそろわず、空き家率を比較できません。")
        return
    before_percent = before["percent"]
    before_total = before["totalDwellings"]
    before_count = before["vacantDwellings"]
    delta = _round_percentage(count * before_total - before_count * total, total * before_total)
    change = f"{delta:+.1f}ポイント" if delta else "0.0ポイント"
    rounding = ""
    if round(percent - before_percent, 1) != delta:
        rounding = "各年の割合と差は、それぞれ小数第1位に丸めて表示しています。"
    previous_date = previous_survey.get("referenceDate", str(previous_year))
    a.add("vacancy_change", dataset, f"{previous_date}/{date}",
          f"{a.name}の総住宅数に占める空き家の割合（公表推計からの概算）は、{previous_year}年{before_percent:.1f}%、"
          f"{year}年{percent:.1f}%です。公表戸数比から求めた差は{change}です。{rounding}",
          {"before": before_percent, "after": percent, "deltaPercentagePoints": delta}, "ポイント", sources=sources)
    _direction(a, "vacancy", delta)


def analyze(a: Analysis):
    _land(a)
    _starts(a)
    _retail_rent(a)
    _housing_rent(a)
    _vacancy(a)
