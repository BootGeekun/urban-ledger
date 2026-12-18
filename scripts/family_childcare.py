"""Normalize CFA April nursery statistics and compare like-for-like municipal plan vintages."""

from datetime import date
from decimal import Decimal
import re

from check_housing_starts_update import normalized
from family_childcare_sources import (
    FIRST_OBSERVATION, FIRST_YEAR, PLAN_TITLE, PREFECTURE_CODES, TARGET_YEAR, discover, source, validate_discovery,
)
from family_childcare_xlsx import read_sheets


AGES = ("0", "1", "2", "3+")
PLAN_AGES = ("0", "1-2", "3+")
FACILITIES = ["保育所", "幼保連携型認定こども園", "幼稚園型認定こども園等", "地域型保育事業",
              "特例保育等", "企業主導型保育事業", "地方単独事業"]
APPLICATIONS = ["申込者数", *(f"{name}を利用している者" for name in FACILITIES),
                "育児休業中の者", "特定の保育園等のみ希望している者", "求職活動を休止している者", "待機児童"]
# Fixed 2025–29 planning cycle. D:H denote the same April dates in both editions.
PLAN_YEARS = range(FIRST_YEAR, TARGET_YEAR + 1)
PLAN_DATE_CELLS = [(date(y, 4, 1) - date(1899, 12, 30)).days for y in PLAN_YEARS]
METRICS = {"applicants": (5, "申込者数"), "capacity": (9, "利用定員数"), "waiting": (13, "待機児童数")}
ALIASES = {("高知県", "梼原町"): "檮原町", ("福岡県", "須恵町"): "須惠町",
           ("京都府", "京都府宇治田原町"): "宇治田原町"}


def _key(pref, name):
    if not isinstance(name, str):
        raise ValueError(f"Missing childcare municipality name in {pref}")
    # The municipality column does not carry JIS codes. Normalize only known spelling differences.
    name = re.sub(r"[\U000e0100-\U000e01ef]", "", normalized(name)).replace("ヶ", "ケ")
    name = re.sub(r"^.+?郡(?=.+[町村]$)", "", name)
    return pref, ALIASES.get((pref, name), name)


def _registry(municipalities):
    names = {}
    for (pref, name), code in municipalities.items():
        key = _key(pref, name)
        if (key in names or not re.fullmatch("[0-9]{5}", code)
                or PREFECTURE_CODES.get(pref) != code[:2]):
            raise ValueError(f"Invalid or ambiguous childcare geography {key}")
        names[key] = code
    if len(set(names.values())) != len(names):
        raise ValueError("Repeated municipality code in childcare registry")
    return names


def _count(value):
    return type(value) is int and value >= 0


def _actual_table(rows, year, names, *, applicants):
    title = "申込者の状況" if applicants else "定員の状況"
    if year == 2024 and not applicants:
        title = "利用定員の状況"
    fields = APPLICATIONS if applicants else FACILITIES
    age_labels = (["合計", "0歳児", "1歳児", "2歳児", "3歳以上児"] if applicants
                  else ["合計", "0歳児", "1,2歳児", "3歳以上児"])
    width = len(fields)
    stop = 4 + width * len(age_labels)
    where = f"{year} {title}"
    if year == 2024:
        # Both R6 sheets use a footnote instead of a unit on row 6.
        if (5 not in rows or rows[5][1] != "＊市区町村からの報告に基づき単純に積み上げた数値である。"
                or any(c is not None for c in rows.get(6, []))):
            raise ValueError(f"{where}: unexpected 2024 reference notes or units")
    if (not {3, 6, 7, 8}.issubset(rows)
            or normalized(rows[3][1] or "") != f"(参考){title}(令和{year - 2018}年4月1日)"
            or (year != 2024 and normalized(rows[6][stop - 1] or "") != "(人)")
            or [normalized(c or "") for c in rows[7][4:stop:width]] != age_labels
            or rows[8][2:stop] != ["都道府県", "市区町村"] + fields * len(age_labels)
            or any(c is not None for c in rows[8][stop:])):
        raise ValueError(f"{where}: unexpected headings, age groups or reference date")

    result = {}
    sums = [0] * (stop - 4)
    for number in range(10, 10 + len(names)):
        row = rows.get(number)
        if (not row or not isinstance(row[2], str) or not isinstance(row[3], str)
                or row[0] != row[2] + row[3] or row[1] != number - 9):
            raise ValueError(f"{where}: missing or misaligned municipality in row {number}")
        key = _key(row[2], row[3])
        code = names.get(key)
        if not code or code in result:
            raise ValueError(f"{where}: unknown or repeated municipality {key}")
        values = row[4:stop]
        if (not all(map(_count, values)) or any(v is not None for v in row[stop:])
                or any(values[j] != sum(values[j + width::width]) for j in range(width))):
            raise ValueError(f"{where}: missing count or age totals do not reconcile for {code}")
        blocks = [values[j:j + width] for j in range(0, len(values), width)]
        if applicants and any(b[0] != sum(b[1:]) for b in blocks):
            raise ValueError(f"{where}: applicant categories do not add up for {code}")
        sums = [a + b for a, b in zip(sums, values, strict=True)]
        result[code] = blocks

    last = 10 + len(names)
    if (last not in rows or rows[last][:stop] != ["計", None, "計", None, *sums]
            or any(c is not None for n, row in rows.items() if n > last for c in row)):
        raise ValueError(f"{where}: municipality coverage or national totals changed")
    return result


def _actuals(body, year, names):
    sheets = read_sheets(body, width=64, height=2200)
    if sheets.keys() != {"定員の状況", "申込者の状況"}:
        raise ValueError(f"{year}: expected exactly two childcare reference tables")
    apps = _actual_table(sheets["申込者の状況"], year, names, applicants=True)
    places = _actual_table(sheets["定員の状況"], year, names, applicants=False)
    observations = {}
    for code, (total, *ages) in apps.items():
        capacity, *by_age = places[code]
        observations[code] = {
            "year": year, "asOf": f"{year}-04-01", "sourceId": f"childcare-{year}",
            "applicants": total[0], "waiting": total[11], "specificOnly": total[9],
            "parentalLeave": total[8], "jobSearchPaused": total[10],
            "capacity": sum(capacity), "capacityCore": sum(capacity[:4]),
            "byAge": {key: {"applicants": row[0], "waiting": row[11], "specificOnly": row[9]}
                      for key, row in zip(AGES, ages, strict=True)},
            "capacityByAge": dict(zip(PLAN_AGES, map(sum, by_age), strict=True)),
        }
    return observations


def _check_layout(rows, edition, label):
    expected = ["実績" if y <= edition else "見込み・計画数" for y in PLAN_YEARS]
    if (not set(range(2, 17)).issubset(rows)
            or any(c is not None for n, r in rows.items() if n > 16 for c in r)
            or rows[3][2:] != ["年齢", *PLAN_DATE_CELLS] or rows[4][3:] != expected
            or [normalized(rows[n][1] or "") for n in (5, 9, 13)]
            != ["申込者数(保育ニーズ)", "利用定員数(整備量)", "待機児童数"]
            or [normalized(rows[n][2] or "") for n in range(5, 17)]
            != ["0歳児", "1・2歳児", "3歳以上児", "合計"] * 3):
        raise ValueError(f"{edition} {label}: unexpected childcare plan dates, categories or ages")


def _observed_age_counts(row, field):
    if field == "capacity":
        ages = [row["capacityByAge"][age] for age in PLAN_AGES]
    else:
        values = row["byAge"]
        ages = [values["0"][field], values["1"][field] + values["2"][field], values["3+"][field]]
    return [*ages, row[field]]


def _discrepancies(rows, edition, annual):
    reasons = []
    for column, year in enumerate(PLAN_YEARS, 3):
        if year > edition:
            break
        for field, (start, label) in METRICS.items():
            counts = [rows[n][column] for n in range(start, start + 4)]
            observed = _observed_age_counts(annual[year], field)
            if counts == observed:
                continue
            if not all(map(_count, counts)):
                note = "人数を確認できません"
            elif counts[-1] != observed[-1]:
                note = f"計画表の実績{counts[-1]:,}人と参考表{observed[-1]:,}人に差があります"
            else:
                note = "年齢別の実績が参考表と異なります"
            reasons.append(f"{edition}年度版の{year}年{label}は{note}")
    return reasons


def _forecast(rows, edition, year, reasons):
    # Retain independent values. Never round an unpublished integer or derive one from a residual.
    result = {
        "edition": edition, "year": year, "sourceId": f"childcare-plan-{edition}",
        "byAge": {age: {} for age in PLAN_AGES}, "reasons": list(reasons),
    }
    for field in ("applicants", "capacity"):
        start, label = METRICS[field]
        counts = [None] * 4
        if rows is not None:
            counts = [rows[n][3 + year - FIRST_YEAR] for n in range(start, start + 4)]
            if not all(map(_count, counts)):
                note = "端数" if any(isinstance(n, Decimal) for n in counts) else "欠測または人数として扱えない値"
                result["reasons"].append(f"{edition}年度版の{year}年{label}に{note}があります")
                counts = [n if _count(n) else None for n in counts[:3]] + [None]
            elif sum(counts[:3]) != counts[-1]:
                result["reasons"].append(f"{edition}年度版の{year}年{label}で年齢別の和と合計が異なります")
                counts = [None] * 4
        for age, value in zip(PLAN_AGES, counts[:3], strict=True):
            result["byAge"][age][field] = value
        result[field] = counts[-1]
    return result


def _aggregate_notes(pref, summary, found, expected):
    # A prefectural residual is never assigned to a municipality. Compare complete totals only.
    if found.keys() != expected or any(rows is None for rows, reasons in found.values()):
        return [f"{pref}では一部の市区町村表に欠測があります。都道府県合計表からの逆算はしていません。"]
    gaps = {}
    age_labels = ("0歳", "1・2歳", "3歳以上", "合計")
    for start, label in METRICS.values():
        for column, year in enumerate(PLAN_YEARS, 3):
            differences = []
            for idx in range(start, start + 4):
                total = summary[idx][column]
                parts = [rows[idx][column] for rows, _ in found.values()]
                if not _count(total) or not all(map(_count, parts)):
                    break
                differences.append(total - sum(parts))
            if len(differences) == 4 and any(differences):
                gaps.setdefault((label, tuple(differences)), []).append(str(year))
    notes = []
    for (label, differences), years in gaps.items():
        detail = "、".join(f"{age}{delta:+,}人" if delta else f"{age}の差は0人"
                          for age, delta in zip(age_labels, differences, strict=True) if delta or age == "合計")
        notes.append(f"{pref}の{'・'.join(years)}年の{label}で、都道府県合計表から市区町村別の合計を引くと"
                     f"{detail}です。市区町村別の値は原表どおりです。")
    return notes


def _prefecture_plans(body, edition, pref, names, annual, notes):
    # The 2025 Kyoto workbook includes formatted but empty cells through row 947.
    sheets = read_sheets(body, width=8, height=1024)
    summary = sheets.pop(pref, None)
    if (not summary or 2 not in summary or summary[2][1] != "都道府県合計表"
            or summary[2][7] != pref or not sheets):
        raise ValueError(f"{edition}: expected a prefecture-wide childcare plan workbook for {pref}")
    _check_layout(summary, edition, pref)
    expected = {code for (p, name), code in names.items() if p == pref}
    found = {}
    for sheet, rows in sheets.items():
        if 2 not in rows or normalized(rows[2][1] or "") != PLAN_TITLE + "(市区町村全域)":
            raise ValueError(f"{edition} {pref} {sheet}: expected municipality-wide plan")
        key = _key(pref, sheet)
        # The Nagasaki 2025 tab has a typo. Require the exact header and the reference area.
        if (edition, pref, sheet, rows[2][7]) == (2025, "長崎県", "川谷町", "川棚町"):
            key = pref, "川棚町"
            notes.append("長崎県の「川谷町」シートは、表内の市区町村名「川棚町」で照合しました。")
        code = names.get(key)
        if not code or code in found:
            raise ValueError(f"{edition} {pref}: unknown or repeated plan tab {sheet}")
        if rows[2][7] is None and all(v is None for n, row in rows.items() if n >= 3 for v in row[2:]):
            found[code] = None, [f"{edition}年度版の市区町村シートに数値の記載がありません"]
            continue
        if (_key(pref, rows[2][7]) != key
                or normalized(rows[2][6] or "") not in {"市区町村名:", "保育提供区域名:"}):
            raise ValueError(f"{edition} {pref} {sheet}: conflicting plan municipality name")
        _check_layout(rows, edition, sheet)
        found[code] = rows, _discrepancies(rows, edition, annual[code])

    notes.extend(_aggregate_notes(pref, summary, found, expected))
    for code in sorted(expected):
        rows, reasons = found.get(code, (None, [f"{edition}年度版に該当の市区町村シートがありません"]))
        yield code, [_forecast(rows, edition, year, reasons) for year in PLAN_YEARS if year > edition]


def _revision(plans):
    target = [row for row in plans if row["year"] == TARGET_YEAR]
    old, new = target[-2:]
    if old["edition"] + 1 != new["edition"]:
        raise ValueError("Expected consecutive childcare plan editions")
    reasons = old["reasons"] + new["reasons"]
    result = {"year": TARGET_YEAR, "fromEdition": old["edition"], "toEdition": new["edition"],
              "reasons": reasons}
    for field in ("applicants", "capacity"):
        result[field + "Change"] = None if reasons else new[field] - old[field]
    return result


def collect(*, fetch, municipalities, years, discovery=None):
    """Fetch only the original XLSX files when passed the stored discovery result."""
    if discovery is None:
        discovery = discover(fetch=fetch)
    validate_discovery(discovery)
    years = list(years)
    if (not years or not set(years).issubset(discovery["actualYears"]) or years[-1] > TARGET_YEAR
            or years != list(range(FIRST_OBSERVATION, years[-1] + 1))):
        raise ValueError("Check childcare coverage and the 2025–29 plan cycle")
    editions = [year for year in years if year in discovery["planYears"]]
    if len(editions) < 2 or editions[-1] >= TARGET_YEAR:
        raise ValueError("Two editions with a 2029 April forecast are needed")
    names = _registry(municipalities)
    sources = []
    annual = {code: {} for code in sorted(names.values())}
    plans = {code: [] for code in annual}
    for year in years:
        entry = discovery["actual"][str(year)]
        sources.append(source(year, entry))
        for code, row in _actuals(fetch(entry["url"]), year, names).items():
            annual[code][year] = row
    for edition in editions:
        entry = discovery["plans"][str(edition)]
        metadata = source(edition, entry, plan=True)
        sources.append(metadata)
        for pref in PREFECTURE_CODES:
            body = fetch(entry["workbooks"][pref])
            for code, forecasts in _prefecture_plans(body, edition, pref, names, annual, metadata["notes"]):
                plans[code].extend(forecasts)
    areas = {
        code: {"childcare": {"annual": list(annual[code].values()), "plans": plans[code],
                             "revision": _revision(plans[code])}}
        for code in annual
    }
    return {"sources": sources, "areas": areas}
