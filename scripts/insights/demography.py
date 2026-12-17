from fractions import Fraction

from .model import Analysis, source_url


REGISTRY = "resident-registry"
AGES = "resident-ages"
AGE_GROUPS = (
    ("age_0_to_14", "age0To14", "0〜14歳"),
    ("age_15_to_64", "age15To64", "15〜64歳"),
    ("age_65_plus", "age65Plus", "65歳以上"),
)
MOVEMENT_COUNTS = ("births", "deaths", "inMoves", "outMoves", "otherEntries", "otherRemovals")
MOVEMENT_CHANGES = ("naturalChange", "socialChange", "totalChange")
MAX_SAFE_COUNT = 2**53 - 1


def _integer(value):
    return type(value) is int and abs(value) <= MAX_SAFE_COUNT


def _count(value):
    return _integer(value) and value >= 0


def _latest_year(manifest):
    years = manifest.get("years")
    if isinstance(years, list) and years and all(type(year) is int and 1000 <= year <= 9999 for year in years):
        return max(years)


def _year_row(annual, year):
    rows = [row for row in annual if isinstance(row, dict) and type(row.get("year")) is int and row["year"] == year]
    if len(rows) == 1 and rows[0].get("referenceDate") == f"{year}-01-01":
        return rows[0]


def _annual(area, code):
    if isinstance(area, dict) and area.get("areaCode") == code and isinstance(area.get("annual"), list):
        return area["annual"]
    return []


def _source(manifest, year):
    rows = manifest.get("yearlyVerification")
    verification = _year_row(rows, year) if isinstance(rows, list) else None
    source = verification and verification.get("source")
    if isinstance(source, str):
        try:
            if source_url(source):
                return source
        except ValueError:
            return None


def _name(value):
    return "".join(value.split()) if isinstance(value, str) else ""


def _scope(a, row):
    authority = row.get("authorityCode")
    return (
        isinstance(authority, str) and len(authority) == 6 and authority.isascii() and authority.isdigit()
        and authority[:5] == a.code
        and _name(row.get("areaName")) == _name(a.name)
        and row.get("geographyType") == a.city.get("geographyType")
        and _name(row.get("prefectureName")) == _name(a.city.get("prefectureName"))
    )


def _movement(row):
    movement = row.get("movement")
    if movement is None:
        return None
    if (
        not isinstance(movement, dict) or type(movement.get("year")) is not int or movement["year"] != row["year"] - 1
        or not all(_count(movement.get(key)) for key in MOVEMENT_COUNTS)
        or not all(_integer(movement.get(key)) for key in MOVEMENT_CHANGES)
    ):
        return None
    if (
        movement["naturalChange"] != movement["births"] - movement["deaths"]
        or movement["socialChange"] != movement["inMoves"] - movement["outMoves"] + movement["otherEntries"] - movement["otherRemovals"]
        or movement["totalChange"] != movement["naturalChange"] + movement["socialChange"]
    ):
        return None
    return movement


def _population_flow_conflict(before, after, movement):
    return (
        movement is not None and _count(before.get("population")) and _count(after.get("population"))
        and after["population"] - before["population"] != movement["totalChange"]
    )


def _signed(value):
    return f"+{value:,}" if value > 0 else f"{value:,}"


def _ratio_change(start, end, digits, unit):
    before, after, delta = (round(value, digits) for value in (start, end, end - start))
    note = ""
    if after - before != delta:
        sign = "+" if delta > 0 else ""
        note = f"差は元の値から求め、表示桁に丸めると{sign}{float(delta):.{digits}f}{unit}です。"
    return float(before), float(after), float(delta), note


def _add_stock(a, before, after, key, label, unit, sources):
    start, end = before.get(key), after.get(key)
    if not (_count(start) and _count(end)) or before.get("sourceMarker") or after.get("sourceMarker"):
        a.limit(f"{a.name}の{label}は、{before['year']}年と{after['year']}年の公表値がそろいません。")
        return
    delta = end - start
    a.add(
        key, REGISTRY, f"{before['referenceDate']}/{after['referenceDate']}",
        f"{a.name}の住民基本台帳の{label}は、{before['year']}年1月1日の{start:,}{unit}から"
        f"{after['year']}年1月1日の{end:,}{unit}になりました（{_signed(delta)}{unit}）。",
        dict(before=start, after=end, delta=delta, changePercent=round(delta / start * 100, 6) if start else None),
        unit, sources=sources,
    )


def _add_household_size(a, before, after, sources):
    if "population" not in a.facts or "households" not in a.facts:
        return
    if before["households"] == 0 or after["households"] == 0:
        a.limit(f"{a.name}は世帯数が0の年を含むため、1世帯当たりの人口を比較できません。")
        return
    start, end, delta, note = _ratio_change(
        Fraction(before["population"], before["households"]), Fraction(after["population"], after["households"]), 2, "人",
    )
    a.add(
        "household_size", REGISTRY, f"{before['referenceDate']}/{after['referenceDate']}",
        f"{a.name}の住民基本台帳で人口を世帯数で割ると、{before['year']}年1月1日は1世帯当たり{start:.2f}人、"
        f"{after['year']}年1月1日は{end:.2f}人でした。" + note,
        dict(before=start, after=end, delta=delta, beforePopulation=before["population"], afterPopulation=after["population"],
             beforeHouseholds=before["households"], afterHouseholds=after["households"]),
        "人/世帯", sources=sources,
    )
    if delta and start != end:
        a.mark("household_size_up" if delta > 0 else "household_size_down")


def _add_movement(a, movement, source):
    year = movement["year"]
    natural, social = movement["naturalChange"], movement["socialChange"]
    net_migration = movement["inMoves"] - movement["outMoves"]
    other_change = movement["otherEntries"] - movement["otherRemovals"]
    a.add(
        "movement", REGISTRY, str(year),
        f"{a.name}の{year}年の人口動態は、出生{movement['births']:,}人、死亡{movement['deaths']:,}人で"
        f"自然増減{_signed(natural)}人、社会増減{_signed(social)}人でした"
        f"（転入と転出の差{_signed(net_migration)}人、その他の記載・消除の差{_signed(other_change)}人）。"
        f"自然増減と社会増減の合計は{_signed(movement['totalChange'])}人です。",
        {**{key: movement[key] for key in (*MOVEMENT_COUNTS, *MOVEMENT_CHANGES)},
         "netMigration": net_migration, "otherChange": other_change},
        "人", sources=[source],
    )
    if natural * social < 0:
        a.mark("natural_social_opposite")
    if net_migration * social < 0:
        a.mark("net_migration_social_opposite")


def _registry(a, annual, manifest):
    year = _latest_year(manifest)
    if year is None:
        a.limit(f"{a.name}の住民基本台帳の最新年を確認できません。")
        return
    before, after = (_year_row(annual, target) for target in (year - 1, year))
    sources = [_source(manifest, target) for target in (year - 1, year)]
    if year - 1 not in manifest["years"] or not before or not after or not all(sources) or sources[0] == sources[1]:
        a.limit(f"{a.name}の住民基本台帳は、前年と最新年の地域データまたは年別出典がそろいません。")
        return
    if any(not _scope(a, row) or row.get("sourceKind") != "official" for row in (before, after)):
        a.limit(f"{a.name}の住民基本台帳は、前年と最新年で同じ地域区分・集計範囲を確認できません。")
        return
    movement = _movement(after)
    if after.get("movementInvalid") or (after.get("movement") is not None and movement is None):
        a.limit(f"{a.name}は{year - 1}年の人口動態の内訳が一致せず、前年と最新年の比較を保留しています。")
        return
    if _population_flow_conflict(before, after, movement):
        a.limit(f"{a.name}は年初人口の差と{year - 1}年の人口動態の合計が一致せず、人口・世帯数の比較を保留しています。")
        return
    _add_stock(a, before, after, "population", "人口", "人", sources)
    _add_stock(a, before, after, "households", "世帯数", "世帯", sources)
    _add_household_size(a, before, after, sources)
    if "population" in a.facts and "households" in a.facts:
        if after["population"] < before["population"] and after["households"] > before["households"]:
            a.mark("population_down_households_up")
    if movement is not None and "population" in a.facts:
        _add_movement(a, movement, sources[1])
    else:
        a.limit(f"{a.name}の{year - 1}年の人口動態は、年初人口の差と照合できません。")


def _valid_age_bands(row):
    counts = [row.get(field) for _, field, _ in AGE_GROUPS]
    population = row.get("population")
    return (
        _count(population) and population > 0 and all(_count(value) for value in counts)
        and _count(row.get("missingAgeBandCount")) and row["missingAgeBandCount"] == 0
        and _count(row.get("unallocatedPopulation"))
        and sum(counts) + row["unallocatedPopulation"] == population
    )


def _age_registry_conflict(a, ages, annual):
    registry = [_year_row(annual, age["year"]) for age in ages]
    for age, row in zip(ages, registry):
        if row and (
            not _scope(a, row) or row.get("sourceKind") != "official"
            or (_count(row.get("population")) and age["population"] != row["population"])
        ):
            return True
    before, after = registry
    if before and after:
        movement = _movement(after)
        return (
            after.get("movementInvalid") or (after.get("movement") is not None and movement is None)
            or _population_flow_conflict(before, after, movement)
        )
    return False


def _add_age_share(a, before, after, group, sources):
    fact_id, field, label = group
    start, end, delta, note = _ratio_change(
        Fraction(before[field] * 100, before["population"]), Fraction(after[field] * 100, after["population"]), 1, "ポイント",
    )
    a.add(
        fact_id, AGES, f"{before['referenceDate']}/{after['referenceDate']}",
        f"{a.name}の住民基本台帳で、{label}の割合は{before['year']}年1月1日が{start:.1f}％（{before[field]:,}人）、"
        f"{after['year']}年1月1日が{end:.1f}％（{after[field]:,}人）でした。" + note,
        dict(before=start, after=end, delta=delta, beforeCount=before[field], afterCount=after[field],
             beforePopulation=before["population"], afterPopulation=after["population"]),
        "%", sources=sources,
    )
    if fact_id == "age_65_plus" and delta and start != end:
        a.mark("age_65_plus_share_up" if delta > 0 else "age_65_plus_share_down")
        if delta * (after[field] - before[field]) < 0:
            a.mark("age_65_plus_count_share_opposite")


def _add_age_count(a, before, after, group, sources):
    fact_id, field, label = group
    start, end = before[field], after[field]
    a.add(
        f"{fact_id}_count", AGES, f"{before['referenceDate']}/{after['referenceDate']}",
        f"{a.name}の住民基本台帳で公表された{label}の人数は、{before['year']}年1月1日が{start:,}人、"
        f"{after['year']}年1月1日が{end:,}人でした（{_signed(end - start)}人）。",
        dict(before=start, after=end, delta=end - start, beforeUnallocated=before["unallocatedPopulation"],
             afterUnallocated=after["unallocatedPopulation"]),
        "人", sources=sources,
    )


def _ages(a, registry):
    manifest = a.ledger.manifest(AGES)
    year = _latest_year(manifest)
    if year is None:
        a.limit(f"{a.name}の住民基本台帳の年齢別人口の最新年を確認できません。")
        return
    annual = _annual(a.ledger.area(AGES, a.code), a.code)
    before, after = (_year_row(annual, target) for target in (year - 1, year))
    sources = [_source(manifest, target) for target in (year - 1, year)]
    if year - 1 not in manifest["years"] or not before or not after or not all(sources) or sources[0] == sources[1]:
        a.limit(f"{a.name}の年齢別人口は、前年と最新年の地域データまたは年別出典がそろいません。")
        return
    if not _scope(a, before) or not _scope(a, after):
        a.limit(f"{a.name}の年齢別人口は、前年と最新年で同じ地域区分・集計範囲を確認できません。")
        return
    if not _valid_age_bands(before) or not _valid_age_bands(after):
        a.limit(f"{a.name}は年齢階級の内訳がそろわない年があり、年齢別の比較を保留しています。")
        return
    if _age_registry_conflict(a, (before, after), registry):
        a.limit(f"{a.name}の年齢別人口は、同日の住民基本台帳の人口や集計範囲との整合を確認できません。")
        return
    if before["unallocatedPopulation"] or after["unallocatedPopulation"]:
        a.limit(f"{a.name}は年齢階級に配分されていない人口があるため、構成比の比較を保留し、公表された人数を比較しています。")
        for group in AGE_GROUPS:
            _add_age_count(a, before, after, group, sources)
    else:
        for group in AGE_GROUPS:
            _add_age_share(a, before, after, group, sources)


def analyze(a: Analysis):
    registry = _annual(a.ledger.area(REGISTRY, a.code), a.code)
    _registry(a, registry, a.ledger.manifest(REGISTRY))
    _ages(a, registry)
