"""Opt-in comparisons from existing municipal statistics for a project area."""

from datetime import date

from .project_context import DAYTIME, MIGRATION, _annual, municipality_kind
from .project_growth_context import economic_context, population_projection
from .project_housing_releases import check_housing_source, housing_available
from .project_tables import JST, PROJECTION_TABLE, check_table, comparison_table


HOUSING = "housing-stock"
CONTEXT_LIMITS = {
    "domestic_migration": "この市区で、全年齢と20代の国内転入超過数を同じ年に確認できません。",
    "rental_vacancies": "この市区全体の賃貸用空き家数を住宅・土地統計調査で確認できません。",
    "daytime": "この市区の国勢調査で、昼間人口と常住人口を同じ年にそろえて確認できません。",
    PROJECTION_TABLE: "この市区と同じ区域で国立社会保障・人口問題研究所の将来推計人口を確認できません。",
    "economic_census": "この市区全体の2021年6月1日時点の事業所・従業者の集計を確認できません。",
}


def _releases(meta):
    years = meta["years"]
    checked = meta["yearlyVerification"]
    by_year = {row["year"]: row for row in checked}
    if (not years or any(type(year) is not int or not 1000 <= year <= 9999 for year in years)
            or years != sorted(set(years)) or len(checked) != len(years) or by_year.keys() != set(years)):
        raise ValueError("Statistical release years and sources disagree")
    return [by_year[year] for year in years]


def _migration_source(release, code):
    if "parts" not in release:
        return release
    prefix = code[:2]
    matches = [part for part in release["parts"] if part["firstPrefix"] <= prefix <= part["lastPrefix"]]
    if len(matches) != 1 or matches[0]["year"] != release["year"]:
        raise ValueError(f"Cannot match a net migration source to {code}/{release['year']}")
    return matches[0]


def _migration_label(value):
    if value == 0:
        return "差し引き0人"
    return f"{abs(value):,}人の{'転入' if value > 0 else '転出'}超過"


def _domestic_migration(ledger, code, area, as_of, _gaps):
    today = as_of.astimezone(JST).date()
    name = area["areaName"]
    meta = ledger.manifest(MIGRATION)
    bands = meta["ageBands"]
    twenties = [i for i, label in enumerate(bands) if label in ("20〜24歳", "25〜29歳")]
    if meta["unit"] != "人" or len(twenties) != 2 or bands[twenties[0]:twenties[1] + 1] != ["20〜24歳", "25〜29歳"]:
        raise ValueError("Unexpected net migration unit or age bands")
    sources = [_migration_source(release, code) for release in _releases(meta)]
    eligible = [source for source in sources
                if max(date(source["year"], 12, 31), date.fromisoformat(source["publicUpdateDate"])) <= today][-3:]
    years = [source["year"] for source in eligible]
    rows = _annual(ledger, MIGRATION, code, name, years, short=True, statistical=True)
    if not any(rows):
        return None
    totals, twenties_totals, citations = [], [], []
    for source, row in zip(eligible, rows, strict=True):
        if row is None:
            totals.append(None)
            twenties_totals.append(None)
            continue
        total, ages = row["netMigration"], row["byAge"]
        if (type(total) is not int or not isinstance(ages, list) or len(ages) != len(bands)
                or any(type(value) is not int for value in ages)):
            raise ValueError(f"Invalid net migration counts: {code}/{row['year']}")
        totals.append(total)
        twenties_totals.append(sum(ages[index] for index in twenties))
        citations.append(source["source"])
    last = max(i for i, value in enumerate(totals) if value is not None)
    return comparison_table(
        "domestic_migration", MIGRATION, f"{name}の国内転入超過数（全年齢と20代）", "人", "year", years,
        [("全年齢（年齢不詳を含む）", totals), ("20代（20〜24歳と25〜29歳）", twenties_totals)],
        f"{years[last]}年は、全年齢で{_migration_label(totals[last])}、20代で{_migration_label(twenties_totals[last])}でした。",
        "男女計・外国人を含む暦年の国内転入者数から国内転出者数を引いた値です。"
        "20代は20〜24歳と25〜29歳の公表値を合計しました。負の値は転出超過、空欄は値を確認できない年です。",
        f"{municipality_kind(area)}全体の国内移動です。全年齢には20代も含まれますが、他の年代の移動により"
        "全年齢と20代で転入超過と転出超過が逆になることがあります。国外との移動、町丁目別の動き、借り手の数は含まれません。",
        citations,
    )


def _rental_vacancies(ledger, code, area, as_of, gaps):
    name = area["areaName"]
    meta = ledger.manifest(HOUSING)
    if meta["unit"] != "戸":
        raise ValueError("Unexpected housing stock unit")
    releases = [row for row in _releases(meta) if housing_available(row["year"], code, as_of)][-3:]
    if not releases:
        return None
    years = [row["year"] for row in releases]
    periods = [row["referenceDate"] for row in releases]
    if periods != [f"{year}-10-01" for year in years]:
        raise ValueError("Unexpected housing stock survey date")
    rows = _annual(ledger, HOUSING, code, name, years, statistical=True)
    if not rows:
        return None
    values, citations, restricted_years = [], [], []
    for release, row in zip(releases, rows, strict=True):
        coverage = release["coverageExclusions"]
        if code in coverage["affectedAreaCodes"]:
            restricted_years.append(release["year"])
            values.append(None)
            citations.append(coverage["source"])
            continue
        if row is None or row["geographyType"] != area["geographyType"]:
            values.append(None)
            continue
        count = row["rentalVacantDwellings"]
        if count is not None and (type(count) is not int or count < 0):
            raise ValueError(f"Invalid rental vacancy count: {code}/{row['year']}")
        values.append(count)
        if count is not None:
            # The 2013 national index points to a different table from the local workbook.
            source = row["verification"] if row["year"] == 2013 else release
            check_housing_source(row["year"], code, source)
            citations.append(source["source"])
    if restricted_years:
        joined = "・".join(map(str, restricted_years))
        gaps.append(f"{joined}年の住宅・土地統計調査では、調査対象から除外された地域があるため{municipality_kind(area)}全体の賃貸用空き家数を比較できません。")
    observed = [i for i, value in enumerate(values) if value is not None]
    if not observed:
        return None
    first, last = observed[0], observed[-1]
    summary = f"{years[last]}年10月1日の推計は{values[last]:,}戸でした。"
    if first != last:
        summary += f"{years[first]}年10月1日の推計は{values[first]:,}戸でした。"
    return comparison_table(
        "rental_vacancies", HOUSING, f"{name}の賃貸用空き家数", "戸", "date", periods,
        [("賃貸用の空き家", values)], summary,
        "総務省の住宅・土地統計調査の各調査年10月1日時点の推計です。原表上の「賃貸用の住宅」または"
        "「賃貸用の空き家」の公表戸数を使いました。未掲載・記号・調査範囲を確認できない年次は空欄とし、"
        "原表の0は表章単位未満として表示します。",
        f"{municipality_kind(area)}全体の推計戸数には標本誤差があります。個々の物件や事業地周辺の空室率、現在の募集戸数は分かりません。"
        "調査年ごとに地域の境界や対象住宅が変わる場合があります。", citations,
    )


def _daytime(ledger, code, area, as_of, _gaps):
    today = as_of.astimezone(JST).date()
    name = area["areaName"]
    meta = ledger.manifest(DAYTIME)
    fields = ("daytimePopulation", "nighttimePopulation")
    if any(meta["units"][field] != "人" for field in fields):
        raise ValueError("Unexpected daytime population unit")
    releases = [row for row in _releases(meta) if date.fromisoformat(row["published"]) <= today][-3:]
    years = [row["year"] for row in releases]
    rows = _annual(ledger, DAYTIME, code, name, years, statistical=True)
    if not rows:
        return None
    kind = {"designated_city": "1", "designated_city_ward": "0", "special_ward": "0", "municipality": (
        "2" if name.endswith("市") else "3")}[area["geographyType"]]
    day, night, citations = [], [], []
    for release, row in zip(releases, rows, strict=True):
        values = (None, None)
        if row is not None and row["areaTypeCode"] == kind:
            if row["referenceDate"] != release["referenceDate"] or row["referenceDate"] != f"{row['year']}-10-01":
                raise ValueError(f"Unexpected daytime population date: {code}/{row['year']}")
            values = tuple(None if row[field] in ("-", "X") and row[field] in meta.get("markers", {})
                           else row[field] for field in fields)
            if any(value is not None and (type(value) is not int or value < 0) for value in values):
                raise ValueError(f"Invalid daytime population: {code}/{row['year']}")
        day.append(values[0])
        night.append(values[1])
        if any(value is not None for value in values):
            citations.append(release["source"])
    comparable = [i for i, (d, n) in enumerate(zip(day, night, strict=True)) if d is not None and n]
    if not comparable:
        return None
    last = comparable[-1]
    return comparison_table(
        "daytime", DAYTIME, f"{name}の昼間人口と常住人口", "人", "year", years,
        [("昼間人口", day), ("常住人口", night)],
        f"{years[last]}年の常住人口は{night[last]:,}人、昼間人口は{day[last]:,}人でした。"
        f"常住人口100人に対して昼間人口は{100 * day[last] / night[last]:.1f}人です。",
        "国勢調査の各年10月1日時点の男女・全年齢計です。昼間人口は通勤・通学による出入りを反映し、"
        "従業地・通学地が不詳等の常住者を含みます。空欄は値を確認できない年次です。",
        f"{municipality_kind(area)}全体の調査値です。現在の人流、観光や買物による来訪者、駅の乗降人数、"
        "計画地周辺の歩行者数を示すものではありません。", citations,
    )


def add_context_tables(ledger, code, chosen, tables, gaps, as_of, *, economic_industries=()):
    """Add selected local series, retaining the established daytime table ID."""
    build = {"domestic_migration": _domestic_migration, "rental_vacancies": _rental_vacancies, "daytime": _daytime}
    if (not isinstance(chosen, list) or any(not isinstance(key, str) or key not in CONTEXT_LIMITS for key in chosen)
            or len(set(chosen)) != len(chosen)):
        raise ValueError("Choose unique supported contextTables identifiers")
    if economic_industries != () and ("economic_census" not in chosen or not isinstance(economic_industries, list)
            or len(economic_industries) > 3
            or any(not isinstance(code, str) or len(code) != 1 or not "A" <= code <= "S" for code in economic_industries)
            or len(set(economic_industries)) != len(economic_industries)):
        raise ValueError("Select up to three distinct economicIndustries codes A–S with economic_census")
    today = as_of.astimezone(JST).date()
    area = ledger.cities[code]
    for key in chosen:
        if key == "economic_census":
            selected = economic_context(ledger, code, area, today, economic_industries)
        else:
            row = (population_projection(ledger, code, area, today) if key == PROJECTION_TABLE
                   else build[key](ledger, code, area, as_of, gaps))
            selected = [row] if row else []
        if not selected:
            tables[:] = [table for table in tables if table["id"] != key]
            gaps.append(CONTEXT_LIMITS[key].replace("この市区", "この" + municipality_kind(area)))
        for row in selected:
            existing = next((i for i, table in enumerate(tables) if table["id"] == row["id"]), len(tables))
            row["credit"] = ledger.manifest(row["dataset"])["credit"]
            check_table(row, as_of, code)
            tables[existing:existing + 1] = [row]
