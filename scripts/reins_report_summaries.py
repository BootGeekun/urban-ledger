"""Comparable 13-period time series from public summary reports."""
from collections import Counter
import re

from kinki_reins import compact, shift
from reins_report_topics import quarter_in
from reins_report_values import PRICE_FIELDS, prices, require, series, text


FIELD = {"価格": "price", "m2単価": "unit", "専有面積": "floor", "建物面積": "floor",
         "土地面積": "land", "面積": "land", "築年数": "age", "件数": "count"}
STAGE = {"成約": "contract", "新規登録": "new", "在庫": "inventory", "": "contract"}
PROPERTY = {"中古マンション": "condo", "中古戸建住宅": "house", "土地": "land50to350",
            "土地(100~200m2)": "land100to200"}
START = re.compile(r"^(?:成約)?件数 (?:\(件\) )?[0-9,]+ [0-9,]+ ")
INDICATOR = re.compile(r"^(成約|新規登録|在庫)?(件数|価格|m2単価|専有面積|土地面積|建物面積|築年数|面積)"
                       r"(?: *\((件|万円|万円/m2|m2|年)\))? ([-0-9,. ]+)$")
EXPECTED = {"W02": 16, "W03": 40, "C05": 72, "K04": 9, "E03": 6, "E04": 10}


def summary(doc, report):
    monthly = doc.ref in ("E03", "W02")
    if monthly:
        require(f"{doc.period[:4]}年{int(doc.period[-2:])}月" in compact(report[:550]), "Summary month mismatch")
    else:
        require(quarter_in(doc, report), "Wrong summary quarter")
    stamps = [shift(doc.period, (i-12)*(1 if monthly else 3)) for i in range(13)]
    endpoints = [int(month[-2:]) for month in stamps]
    labels = [f"{n}月" if monthly else f"{n-2}~{n}月" for n in endpoints]
    lines = [text(line) for line in report.splitlines() if line.strip()]
    indexes = [i for i, line in enumerate(lines) if START.match(line)]
    rows, seen = [], set()
    for i in indexes:
        area = lines[i-2].split()[0].removesuffix("地方")
        require(lines[i-1].split()[-13:] == labels, f"{doc.ref}: unexpected date sequence in {area}")
        metrics = {}
        for line in lines[i:i+42]:
            m = INDICATOR.fullmatch(line)
            if not m or len(m[4].split()) != 13:
                continue
            label = FIELD[m[2]]
            if m[3]:
                valid = {"count": ("件",), "price": ("万円",), "unit": ("万円/m2", "万円"), "age": ("年",)}
                require(m[3] in valid.get(label, ("m2",)), f"Unexpected unit for {label}")
            stage = STAGE[m[1] or ""]
            if stage == "contract" and label == "count" and metrics:
                break
            fields = metrics.setdefault(stage, {})
            require(label not in fields, f"{doc.ref}: repeated {label}")
            fields[label] = m[4].split()
        if doc.ref.startswith("W"):
            asset = "condo" if "unit" in metrics["contract"] else "house"
        else:
            asset = PROPERTY[lines[i-1].split()[0]]
        for stage, cols in metrics.items():
            expected = {"count", "price"}
            if doc.ref != "C05":
                if asset == "condo":
                    expected.update(("unit", "floor", "age"))
                elif asset == "house":
                    expected.update(("land", "floor", "age"))
                else:
                    expected.update(("land", "unit"))
            require(cols.keys() == expected, f"{doc.ref}: missing {area}/{asset}/{stage} {expected ^ cols.keys()}")
            key = (area, asset, stage)
            require(key not in seen, f"{doc.ref}: duplicate summary series")
            seen.add(key)
            for j, stamp in enumerate(stamps):
                values = {field: raw[j] for field, raw in cols.items()}
                n = values.pop("count")
                rows.append([stamp, area, asset, stage, *prices(n, **values)])
    require(len(seen) == EXPECTED[doc.ref], f"{doc.ref}: expected {EXPECTED[doc.ref]} series, got {len(seen)}")
    return [series("monthlySummary" if monthly else "quarterlySummary", "period area kind stage " + PRICE_FIELDS, rows)]
