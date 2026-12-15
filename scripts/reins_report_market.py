"""REINS monthly watch: normal and supplementary samples must stay separate."""
import re

import chubu_reins
from kinki_reins import compact, shift
from regional_reins_pdf import HEADERS, LOCAL, METRO, PREFECTURE_CODES, STAGES, WEST_NAMES
from reins_report_kinki import CEILINGS, CHANGES, quarter_ending
from reins_report_values import BAND_FIELDS, KINDS, MONTH_FIELDS, bands, count, number, prices, require, series, text


LAND_WARNING = "全国版の土地の価格帯合計と概況の件数が一致しないため比較を保留"
TITLES = ("中古マンション", "中古戸建住宅", "新築戸建住宅", "土地")
MONTHLY = MONTH_FIELDS + CHANGES
DATE_PATTERNS = {"E": r"^((?:[0-9]{2}/)?[0-9]{2}) (.+)$",
                 "C": r"^([0-9]{2} [0-9]{1,2}) (.+)$", "W": r"^([0-9]{4}年[0-9]{2}月) (.+)$"}


def price_columns(kind, values, counts_only=False):
    n = count(values[0])
    if counts_only or n == 0 or (n == 1 and all(v.strip("-") == "" for v in values[2:])):
        return [*prices(n), None if counts_only or len(values) < 2 else number(values[1]), *([None] * 6)]
    size = 12 if kind in ("house", "condo") else 11
    # When the preceding month/year was zero the source drops columns.
    # Restore only layouts whose missing ratios are known for the entire row.
    if len(values) == size - 7:
        values = [values[0], None, values[1], None, None, values[2], None, None,
                  values[3], None, None, *values[4:]]
    elif len(values) == size - 4:
        values = [values[0], None, values[1], None, values[2], values[3], None,
                  values[4], values[5], None, *values[6:]]
    elif len(values) == size - 3:
        values = [*values[:4], None, *values[4:6], None, *values[6:8], None, *values[8:]]
    require(len(values) == size, f"Unrecognized {kind} price columns")
    a, b, c = (values[i] for i in (2, 5, 8))
    age = values[11] if size == 12 else None
    if kind == "condo":
        data = prices(n, unit=a, price=b, floor=c, age=age)
    elif kind.startswith("land"):
        data = prices(n, unit=a, price=b, land=c)
    else:
        data = prices(n, price=a, land=b, floor=c, age=age)
    return [*data, *(number(values[i]) for i in (1, 3, 4, 6, 7, 9, 10))]


def monthly_group(doc, group, kind, stage, names):
    seen = set()
    for block in group.split("○")[1:]:
        lines = [text(line) for line in block.splitlines() if line.strip()]
        area = compact(lines[0]).split("(")[0]
        require(area in names and area not in seen, f"{doc.ref}: duplicate or unexpected monthly area {area}")
        seen.add(area)
        heading = compact("".join(lines[1:4])).replace("年/月", "").replace("年月", "")
        only_count = doc.ref == "W01" and kind == "condo" and area == "宮崎県" and heading.startswith(HEADERS["house"])
        marker = "件数価格土地面積建物面積" if kind == "newHouse" else HEADERS[
            "house" if only_count else "land" if kind.startswith("land") else kind]
        require(heading.startswith(marker) and "(万円)" in heading, f"{doc.ref}: {area} {kind} metric heading")
        matches = [match.groups() for line in lines[1:] if (match := re.match(DATE_PATTERNS[doc.ref[0]], line))]
        require(len(matches) == 13, f"{doc.ref}: {area} {kind} monthly count {len(matches)}")
        for i, (label, raw) in enumerate(matches):
            month = shift(doc.period, i - 12)
            expected = month[2:].replace("-", "/") if i == 0 or month.endswith("-01") else month[-2:]
            if doc.ref == "W01":
                expected = month.replace("-", "年") + "月"
            if doc.ref == "C03":
                expected = month[2:4] + " " + str(int(month[-2:]))
            require(label == expected, f"{doc.ref}: date mismatch at {area} {month}")
            yield [month, area, kind, stage, *price_columns(kind, raw.split(), only_count)]
    require(seen == set(names), f"{doc.ref}: {kind} missing areas {set(names)-seen}")


def distributions(doc, group, kind, stage, names):
    # The standalone Fukuoka heading in the national price distributions
    # lacks the circle used by the other 46 prefectures.
    if doc.ref == "E01":
        group = re.sub(r"(?m)^[ \t]*福岡県[ \t]*$", "○福岡県", group)
    limits = CEILINGS if kind == "condo" else (*CEILINGS[:-1], 20000, None)
    seen = set()
    for block in group.split("○")[1:]:
        lines = [text(line) for line in block.splitlines() if line.strip()]
        area = compact(lines[0])
        require(area in names and area not in seen, f"{doc.ref}: unknown price band area {area}")
        seen.add(area)
        heading = "".join(lines[1:4]).replace(",", "").replace(" ", "")
        require("".join(f"~{n}" for n in limits[:-1]) in heading, "Unexpected price bands")
        dates = []
        cells = []
        for line in lines[1:]:
            date = re.match(r"^(20[0-9]{2}/[0-9]{2}(?:~[0-9]{2}|末)) *(.*)$", line)
            if date:
                dates.append(date[1])
                line = date[2]
            if len(line.split()) == len(limits)+1 and re.fullmatch(r"[0-9, -]+", line):
                cells.append([0 if x == "-" else x for x in line.split()])
        require(len(dates) == len(cells) == 5, f"{doc.ref}: unexpected price band coverage at {area}")
        for i, (label, values) in enumerate(zip(dates, cells, strict=True)):
            quarter = shift(quarter_ending(doc.period), 3*(i-4))
            expected = (quarter + "末" if stage == "inventory" else shift(quarter, -2) + "~" + quarter[-2:])
            require(label == expected.replace("-", "/"), "Price band quarter mismatch")
            yield from bands(quarter, area, kind, stage, limits, values)
    require(seen == set(names), "Missing price band coverage")


def east_market(doc, report):
    pages = report.split("\f")
    national = doc.ref == "E01"
    require(("全国版" in pages[0]) == national and "Market Watch" in pages[0], "East market watch cover")
    names = PREFECTURE_CODES if national else METRO
    scope = "都道府県別" if national else "首都圏・都県別"
    sections = {}
    active = None
    for page in pages[1:]:
        heading = compact(page[:180]).split("○")[0]
        if "レポート" in heading:
            kind = next((k for k, title in zip(KINDS, TITLES, strict=True) if title in heading), None)
            stage = next((stage for label, stage in STAGES.items() if label in heading), None)
            category = ("district" if "地域別概況" in heading else "reference" if "別集計" in heading else
                        "bands" if "価格帯別件数" in heading else "main")
            require(kind and stage and (category == "district" or scope in heading)
                    and (kind, stage, category) not in sections, f"{doc.ref}: unexpected market section")
            if kind == "land" and not national:
                require("100~200m2" in heading, "Capital region land size changed")
            active = sections[kind, stage, category] = []
        if active is not None:
            active.append(page)
    facts, references, prices_by_band = [], [], []
    for kind in KINDS:
        asset = "land100to200" if kind == "land" and not national else kind
        for stage in STAGES.values():
            def group(key):
                pages = sections.pop((kind, stage, key), [])
                require(pages, f"{kind}/{stage}/{key}: missing market section")
                return "\n".join(pages)
            facts.extend(monthly_group(doc, group("main"), asset, stage, names))
            if not national and kind in ("condo", "house"):
                districts = LOCAL.keys() - ({"東京都都心3区"} if kind == "house" else set())
                facts.extend(monthly_group(doc, group("district"), asset, stage, districts))
            if kind != "condo":
                references.extend(monthly_group(doc, group("reference"), asset, stage, names))
            prices_by_band.extend(distributions(doc, group("bands"), asset, stage, names))
    require(not sections, "Unexpected East release sections")
    monthly = {tuple(r[:4]): r[4] for r in facts}
    verified, held, discrepancies = [], [], []
    for row in prices_by_band:
        quarter, *key = row[:4]
        counts = [monthly.get((shift(quarter, i), *key)) for i in ([0] if key[-1] == "inventory" else [-2, -1, 0])]
        differs = None not in counts and sum(counts) != row[6]
        if national and row[2] == "land" and row[3] != "contract":
            held.append(row)
        elif differs:
            discrepancies.append(row)
        else:
            verified.append(row)
    result = [series("monthly", MONTHLY, facts), series("restrictedSample", MONTHLY, references),
              series("quarterlyPrices", BAND_FIELDS, verified)]
    if discrepancies:
        result.append(series("unreconciledQuarterlyPrices", BAND_FIELDS, discrepancies,
                             hold="価格帯合計と同じ号の月次件数が一致しないため比較を保留"))
    if held:
        result.append(series("quarterlyLandOffers", BAND_FIELDS, held, hold=LAND_WARNING))
    return result


def chubu_market(doc, report):
    pages = [p for p in report.split("\f") if p.strip()]
    names = {"中部圏", *(pref for code, pref in chubu_reins.PREFECTURES.values())}
    require(len(pages) == 25 and "マーケットウォッチ" in compact(pages[0]), "Chubu market watch cover")
    rows = []
    for j, (kind, title) in enumerate(zip(KINDS, TITLES, strict=True)):
        asset = "land100to200" if kind == "land" else kind
        for i, (marker, stage) in enumerate(STAGES.items()):
            start = 1 + j*6 + i*2
            marker = marker.replace("成約状況", "成約登録状況")
            heading = compact(pages[start].split("○")[0])
            require(title in heading and marker in heading and (kind != "land" or "100~200m2" in heading),
                    f"Chubu market watch: {asset} {stage} mismatch")
            rows.extend(monthly_group(doc, "\n".join(pages[start:start+2]), asset, stage, names))
    return [series("monthly", MONTHLY, rows)]


def west_market(doc, report):
    parts = re.split(r"(?=(?:中古戸建住宅\(土地面積50m2以上500m2未満\)|中古マンション\(専有面積350m2未満\)"
                     r"|土地\(面積50m2以上500m2未満\))レポート)", report.replace("\f", "\n"))
    require(len(parts) == 4, "West geographic series missing")
    rows = []
    for item, kind in zip(parts[1:], ("house", "condo", "land"), strict=True):
        require("成約状況" in item.split("○")[0], "West market stage changed")
        rows.extend(monthly_group(doc, item, kind, "contract", WEST_NAMES))
    return [series("monthly", MONTHLY, rows)]
