"""All 134 sheets of the Kinki monthly release, including detached houses."""
from hashlib import sha256
import re

import kinki_reins as kinki
from reins_report_books import xlsx_sheets
from reins_report_values import BAND_FIELDS, MONTH_FIELDS, bands, number, prices, require, series, text

SHEETS = {2: "condo", 52: "house", 102: "newHouse", 120: "land50to350"}
HEADINGS = {
    "condo": ("中古マンション", "m2単価", "価格", "専有面積"),
    "house": ("中古戸建住宅", "価格", "土地面積", "建物面積"),
    "newHouse": ("新築戸建住宅", "価格", "土地面積", "建物面積"),
    "land50to350": ("土地(面積50~350m2)", "m2単価", "価格", "面積(参考)"),
}
CEILINGS = (1000, 2000, 3000, 4000, 5000, 7000, 10000, None)
CHANGES = (" countYoYPct firstYoYPct firstMoMPct secondYoYPct secondMoMPct thirdYoYPct thirdMoMPct")


def parts(first, kind):
    sections = [(2, "pref", "contract"), (2, "pref", "new"), (2, "pref", "inventory")]
    if kind != "land50to350":
        sections.append((2, "pref", "bands"))
    sections.extend([(5, "block", "contract"), (5, "block", "new")])
    if kind in ("condo", "house"):
        sections.append((32, "cities", "contract"))
    for size, scope, stage in sections:
        for index in range(size):
            yield first + index, index, scope, stage
        first += size


def quarter_ending(period):
    return kinki.shift(period, -(int(period[-2:]) % 3))


def quarter_bands(rows, start, period, label, kind):
    header = rows[start+1]
    limits = CEILINGS if kind == "condo" else (*CEILINGS[:-1], 20000, None)
    end = 6 + len(limits) * 3
    require(header[end] == "計" and [text(header[i]) for i in range(6, end-3, 3)] ==
            ["~" + format(limit, ",") for limit in limits[:-1]], "Kinki price ranges changed")
    for i in range(5):
        row = rows[start + 3 + i * 2]
        quarter = kinki.shift(quarter_ending(period), 3*(i-4))
        expected = kinki.shift(quarter, -2).replace("-", "/") + "~" + quarter[-2:]
        require(text(row[4]) == expected, f"Kinki: expected price quarter ending {quarter}")
        values = [0 if row[j] == "-" else row[j] for j in range(6, end+1, 3)]
        yield from bands(quarter, label, kind, "contract", limits, values)


def age_years(raw):
    # The workbook labels this column 年.月; e.g. 25.11 means 25 years and
    # eleven months, not 25.11 decimal years.
    value = number(raw)
    if value is None:
        return None
    months = round((value - int(value)) * 100)
    require(0 <= months <= 11, "Unexpected Kinki age (year.month)")
    return number(int(value) + months / 12)


def area_rows(rows, start, scope, code, label, kind, stage, period):
    title = kinki.compact(rows[start][1])[1:]
    header = start + 1
    if kinki.compact(rows[header][1]) != "年/月":
        if scope == "block":
            title += kinki.compact(rows[header][3])
        header += 1
    expected = kinki.BLOCK_HEADING_SHA256.get(label) if scope == "block" else None
    matches = sha256(title.encode()).hexdigest() == expected if expected else title == kinki.compact(label)
    require(matches, f"Kinki: unexpected area for {label}")
    name = kinki.BLOCK_LABELS.get(label, kinki.city_name(code, label))
    require(tuple(kinki.compact(rows[header][j]) for j in (1, 2, 4, 7, 10)) ==
            ("年/月", "件数", *HEADINGS[kind][1:]), f"Kinki: unexpected {kind} columns")
    has_age = kind in ("condo", "house")
    if has_age:
        require(kinki.compact(rows[header][13]) == "築年数" and text(rows[header+1][13]) == "(年.月)",
                "Kinki age units changed")
    for i in range(13):
        row = rows[header + 2 + i]
        month = kinki.shift(period, i - 12)
        expected = month[2:].replace("-", "/") if i == 0 or month.endswith("-01") else month[-2:]
        require(text(row[1]) == expected, f"Kinki monthly period mismatch for {month}")
        n, first, second, third = (row[j] for j in (2, 4, 7, 10))
        age = age_years(row[13]) if has_age and n else None
        if kind == "condo":
            values = prices(n, unit=first, price=second, floor=third, age=age)
        elif kind == "land50to350":
            values = prices(n, unit=first, price=second, land=third)
        else:
            values = prices(n, price=first, land=second, floor=third, age=age)
        changes = [number(row[j] * 100) if isinstance(row[j], (float, int)) else number(row[j])
                   for j in (3, 5, 6, 8, 9, 11, 12)]
        yield [month, name, kind, stage, *values, code, scope, *changes]


def monthly_kinki(period, body):
    pages = {}
    for name, rows in xlsx_sheets(body, monthly=True):
        require(name not in pages, "Duplicate Kinki worksheet")
        pages[name] = rows
    return parse_monthly_kinki(period, pages)


def parse_monthly_kinki(period, pages):
    require(pages.keys() == {f"P{i}" for i in range(2, 136)}, "Kinki release must contain 134 sheets")
    facts, distributions = [], []
    for first, kind in SHEETS.items():
        for page, index, scope, stage in parts(first, kind):
            rows = pages[f"P{page}"]
            col = 4 if stage == "bands" else 1
            if index == 0:
                title = "".join(text(x).replace(" ", "") for row in rows[:4] for x in row)
                marker = "成約価格帯" if stage == "bands" else kinki.STAGE_TITLE[stage]
                require(marker in title and HEADINGS[kind][0] in title, f"Kinki P{page}: unexpected section")
            starts = [i for i, row in enumerate(rows) if text(row[col]).startswith("○")]
            areas = kinki.coverage(20 + index if scope == "cities" else index, scope)
            require(len(starts) == len(areas), f"Kinki P{page}: missing geographical headings")
            for start, (code, label) in zip(starts, areas, strict=True):
                if stage == "bands":
                    require(kinki.compact(rows[start][4])[1:] == kinki.compact(label), "Kinki price band area")
                    distributions.extend(quarter_bands(rows, start, period, label, kind))
                else:
                    facts.extend(area_rows(rows, start, scope, code, label, kind, stage, period))
    return [series("monthly", MONTH_FIELDS + " code scope" + CHANGES, facts),
            series("quarterlyPrices", BAND_FIELDS, distributions)]
