"""Compare authorised local rental files. This entry point has no network or publication step."""

import argparse
import os
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
from pathlib import Path
import re
from statistics import mean, median
from zipfile import ZipFile

from lifull_workbook import AREAS, MAIN_NS, MAX_WORKBOOK_BYTES, SEGMENTS, _index, _table, months, read_xml
from observatory.inputs import Page, Workbook, compact, digest, number, raw_json, require

HORIZONS = (3, 6, 12)
ROOT = Path(__file__).resolve().parents[1]
REFERENCES = {
    "homes": "https://lifull.com/news/",
    "nre": "https://www.nre-mf.co.jp/ja/portfolio/rate.html",
    "adr": "https://www.adr-reit.com/portfolio/occupancy/",
}


def rounded(value):
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) or 0.0


def paired(series, horizon):
    require(len(series) == 24 and horizon in HORIZONS, "Expected 24 chronological months")
    return series[12 - horizon : 12], series[24 - horizon :]


def relative(rates, horizon):
    before, after = paired(rates, horizon)
    if None in before + after or sum(before) == 0:
        return None
    return rounded((sum(after) / sum(before) - 1) * 100)


def gap(a, b, *, relative=False):
    if a is None or b is None or (relative and b == 0):
        return None
    return rounded((a / b - 1) * 100 if relative else a - b)


def rent(body, through):
    output = {}
    with ZipFile(BytesIO(body)) as archive:
        paths, strings = _index(archive)
        links = read_xml(archive, paths["目次"]).findall(f"{MAIN_NS}hyperlinks/{MAIN_NS}hyperlink")
        for group, name in SEGMENTS.items():
            series = {}
            for side in ("掲載", "反響"):
                for metric in ("賃料", "専有面積", "築年数"):
                    sheet = f"{side}{metric}_賃貸{name}"
                    labels = [
                        link.get("display") for link in links if link.get("location") == f"'{sheet}'!A1"
                    ]
                    require(
                        labels == [f"{side}物件平均{metric}"], "Revalidate rental average definitions"
                    )
                    series[side, metric] = _table(
                        read_xml(archive, paths[sheet]), strings, metric, through, window=24
                    )
            for area in AREAS:
                listed, responded = (series[side, "賃料"][area] for side in ("掲載", "反響"))
                record = output.setdefault(area, {})
                record[group] = {
                    "changePctYoY": {
                        str(h): {"listed": relative(listed, h), "responded": relative(responded, h)}
                        for h in HORIZONS
                    },
                    "latestGapPct": gap(responded[-1], listed[-1], relative=True),
                    "latestAreaGapM2": gap(
                        series["反響", "専有面積"][area][-1], series["掲載", "専有面積"][area][-1]
                    ),
                    "latestAgeGapYears": gap(
                        series["反響", "築年数"][area][-1], series["掲載", "築年数"][area][-1]
                    ),
                }
    return {
        "unit": "simple-mean-of-monthly-rents-jpy",
        "grouping": "administrative-area-layout",
        "areas": output,
    }


def reference(label):
    match = re.fullmatch(r"(20\d\d)(?:/|年)(1[0-2]|[1-9])月末", compact(label))
    require(match, "Expected month-end occupancy")
    return match[1] + "-" + match[2].zfill(2)


def paired_estates(monthly, through, horizon):
    before, after = paired(months(through, 24), horizon)
    listed = [set(monthly[m]) for m in before + after]
    common = set.intersection(*listed)
    common = {i for i in common if all(monthly[m][i] is not None for m in before + after)}
    # Require every observation; a month with no recorded rate is not a vacancy.
    if len(common) < 10:
        return {"matched": len(common), "medianChangePt": None, "lower": None, "higher": None}
    deltas = [
        sum(Decimal(str(monthly[m][i])) for m in after) - sum(Decimal(str(monthly[m][i])) for m in before)
        for i in common
    ]
    return {
        "matched": len(common),
        "medianChangePt": rounded(median(deltas) / horizon),
        "lower": sum(x < 0 for x in deltas),
        "higher": sum(x > 0 for x in deltas),
    }


def estates(body, through):
    workbook = Workbook(body)
    sheets = sorted(
        [
            (int(m[1]), s)
            for s in workbook.sheets
            if (m := re.fullmatch(r"稼働率一覧\(第(\d+)期\)", compact(s)))
        ],
        reverse=True,
    )
    monthly = {}
    for _, name in sheets[:5]:
        sheet = workbook.rows(name)
        require(sheet[2][1:3] == ["物件番号", "物件名称"], "Check occupancy identifiers")
        period = [reference(cell) for cell in sheet[2][3:]]
        for m in period:
            require(m not in monthly, "Repeated occupancy month")
            monthly[m] = {}
        for row in sheet.values():
            if len(row) < 2 or not row[1].startswith("Rs-"):
                continue
            require(
                re.fullmatch("Rs-[TS]-[0-9]+", row[1]) and len(row) == len(period) + 3,
                "Check residential series",
            )
            for m, value in zip(period, row[3:], strict=True):
                if compact(value) in ("", "-", "ー", "―"):
                    continue
                require(row[1] not in monthly[m], "Duplicate residential property")
                rate = number(value, integer=False, maximum=1)
                monthly[m][row[1]] = (Decimal(str(rate)) * 100).quantize(Decimal("0.000001"))
    require(
        monthly
        and max(monthly) == through
        and all(m in monthly and len(monthly[m]) >= 30 for m in months(through, 24)),
        "Incomplete or mismatched residential periods",
    )
    return {
        "unit": "percentage-points",
        "grouping": "same-residential-property-ids",
        "occupancy": {str(h): paired_estates(monthly, through, h) for h in HORIZONS},
    }


def portfolio(body, through):
    rows = Page(body, REFERENCES["adr"]).rows
    buckets = {"全体": {}, "東京23区": {}, "首都圏": {}, "政令指定都市及びこれに準ずる都市": {}}
    require(len(rows) == 10, "Recheck occupancy table coverage")
    for start in (0, 5):
        first = rows[start]
        require(first[0] == "年月" and len(first) == 13, "Unexpected portfolio year")
        periods = [reference(m) for m in first[1:]]
        for values in rows[start + 1 : start + 5]:
            target = buckets[values[0]]
            for m, text in zip(periods, values[1:], strict=True):
                rate = compact(text)
                require(m not in target and rate.endswith("%"), "Unexpected portfolio percentage")
                target[m] = Decimal(str(number(rate[:-1], integer=False, maximum=100)))
    output = {}
    for label, rates in buckets.items():
        require(sorted(rates) == months(through, 24), "Nonconsecutive portfolio months")
        output[label] = {}
        for h in HORIZONS:
            before, after = paired([rates[m] for m in sorted(rates)], h)
            output[label][str(h)] = rounded(mean(after) - mean(before))
    return {"unit": "percentage-points", "grouping": "provider-portfolio-regions", "changes": output}


def calculate(kind, body, through):
    require(0 < len(body) <= MAX_WORKBOOK_BYTES, "Unexpected file size")
    require(re.fullmatch(r"20[0-9]{2}-(?:0[1-9]|1[0-2])", through), "Expected calendar month")
    outcome = {"homes": rent, "nre": estates, "adr": portfolio}[kind](body, through)
    return {
        "schema": 1,
        "provider": kind,
        "source": REFERENCES[kind],
        "through": through,
        "comparison": "same-months-one-year-earlier",
        "privateReviewOnly": True,
        "analysis": outcome,
    }


def retain(report, archive):
    require(
        report.get("privateReviewOnly") is True
        and report.get("provider") in REFERENCES
        and re.fullmatch(r"20[0-9]{2}-(?:0[1-9]|1[0-2])", report.get("through", "")),
        "Expected local review",
    )
    root = archive.resolve()
    require(not root.is_relative_to(ROOT), "Keep internal analysis outside this checkout")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    file = root / (report["provider"] + "-" + report["through"] + "-" + digest(report) + ".json")
    content = raw_json(report)
    try:
        with os.fdopen(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(content)
    except FileExistsError:
        require(not file.is_symlink() and file.read_bytes() == content, "Unexpected analysis history")
    return file


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("provider", choices=REFERENCES)
    cli.add_argument("file", type=Path)
    cli.add_argument("--through", required=True)
    cli.add_argument("--archive", type=Path, required=True)
    args = cli.parse_args()
    months(args.through, 24)
    require(args.file.is_file() and args.file.stat().st_size <= MAX_WORKBOOK_BYTES, "Check input size")
    with args.file.open("rb") as f:
        body = f.read(MAX_WORKBOOK_BYTES + 1)
    report = calculate(args.provider, body, args.through)
    print(retain(report, args.archive).name)


if __name__ == "__main__":
    main()
