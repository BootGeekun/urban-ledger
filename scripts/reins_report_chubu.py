"""Monthly Chubu full-area prices and separately labelled three-month grids."""
import re

from chubu_reins import PREFECTURES
from kinki_reins import compact, shift
from reins_report_values import MONTH_FIELDS, count, number, prices, require, series, text
from source_update_errors import RetrySource


CITIES = {"toyama": "富山市", "ishikawa": "金沢市", "fukui": "福井市", "gifu": "岐阜市",
          "shizuoka": "静岡市", "aichi": "名古屋市", "mie": "津市"}
ASSETS = {"1": ("中古マンション", "condo"), "2": ("新築戸建", "newHouse"), "3": ("中古戸建", "house"),
          "4": ("土地-住宅地-", "residentialLand"), "6": ("土地-住宅地-", "residentialLand")}
CHUBU_WARNING = "登録段階の定義を確認できないため成約・新規・在庫との比較を保留"


def price_trend(doc, report):
    code, suffix = doc.slot[4:-1], doc.slot[-1]
    title, kind = ASSETS[suffix]
    area = PREFECTURES[code][1]
    if code == "aichi" and suffix in ("4", "6"):
        area = "愛知県-名古屋市以外" if suffix == "4" else "名古屋市"
    heading = compact(report[:550])
    require(title + "(" + area + ")成約・在庫価格推移" in heading and "成約物件在庫物件" in heading
            and "平均価格" in heading and ("平均建物面" if suffix in ("2", "3") else "平均面積") in heading,
            f"{doc.slot}: unexpected rolling price table")
    rows = []
    for line in report.splitlines():
        match = re.fullmatch(r"([0-9]{2})年 *([0-9]{1,2})月 (.+)", text(line))
        if not match:
            continue
        month = f"20{match[1]}-{int(match[2]):02}"
        fields = match[3].split()
        if len(fields) == 5 and fields[0] in ("0", "1") and re.search(r"月\s+[01] {15,}", line):
            fields[1:1] = [None] * 3
        require(len(fields) == 8, f"{doc.slot}: invalid number of monthly values")
        for stage, i in (("contract", 0), ("inventory", 4)):
            n, a, b, c = fields[i:i+4]
            if suffix in ("2", "3"):
                values = prices(n, price=a, land=b, floor=c, suppress=True)
            elif suffix == "1":
                values = prices(n, unit=a, price=b, floor=c, suppress=True)
            else:
                values = prices(n, unit=a, price=b, land=c, suppress=True)
            rows.append([month, area, kind, stage, *values])
    require(len(rows) == 26, f"{doc.slot}: expected thirteen months")
    if rows[-1][0] != doc.period:
        raise RetrySource(f"{doc.slot}: Chubu monthly releases not yet aligned")
    require(all(r[0] == shift(doc.period, i // 2 - 12) for i, r in enumerate(rows)), "Monthly gap")
    return [series("monthly", MONTH_FIELDS, rows)]


def profile(doc, report):
    code, suffix = doc.slot[4:-1], doc.slot[-1]
    pref = PREFECTURES[code][1]
    area = pref if suffix == "0" else pref + CITIES[code]
    heading = compact(report)
    require("最新3ヶ月の市況データ" in heading and area + "<戸建>" in heading
            and "~80m2~120m2~200m2200m2~全体" in heading
            and "1R~1LDK2K~2LDK3K~3LDK4K~全体" in heading, f"{doc.slot}: unexpected grid")
    period = (shift(doc.period, -2) + "~" + doc.period).replace("-", "/")
    if "期間:" + period not in heading:
        raise RetrySource(f"{doc.slot}: rolling quarter not yet aligned")
    lines = [text(line) for line in report.splitlines() if line.strip()]
    rows = []
    kind = "houseAll"
    cells = ("~80m2", "~120m2", "~200m2", "200m2~", "全体")
    for i, line in enumerate(lines):
        if line == "<中古マンション>":
            kind, cells = "condo", ("1R~1LDK", "2K~2LDK", "3K~3LDK", "4K~", "全体")
        if "合計件数" not in line:
            continue
        label, raw = line.split("合計件数")
        counts = [count(value) for value in raw.split()]
        require(len(counts) == 5 and sum(counts[:4]) == counts[4], "Grid counts do not reconcile")
        metrics = ("平均価格", "平均m2単価", "平均専有面積") if kind == "condo" else (
            "平均価格", "平均土地面積", "平均建物面積")
        columns = []
        for j, key in enumerate(metrics, 1):
            field, *values = lines[i+j].split()
            require(field.startswith(key) and len(values) == sum(n > 1 for n in counts),
                    f"{doc.slot}: ambiguous suppressed cells")
            it = iter(values)
            columns.append([next(it) if n > 1 else None for n in counts])
        for j, (n, band) in enumerate(zip(counts, cells, strict=True)):
            a, b, c = (col[j] for col in columns)
            features = prices(n, price=a, unit=b, floor=c) if kind == "condo" else prices(n, price=a, land=b, floor=c)
            rows.append([area, kind, label.strip(), band, *features[:-1]])
    require(len(rows) == 85 and rows[-1][1] == "condo", f"{doc.slot}: missing profile rows")
    for kind in ("condo", "houseAll"):
        for band in {r[3] for r in rows if r[1] == kind}:
            counts = [r[4] for r in rows if r[1] == kind and r[3] == band]
            require(sum(counts[:-1]) == counts[-1], f"{doc.slot}: mismatched age totals")
    return [series("threeMonthProfile", "area kind ageBand category count priceManYen unitManYenM2 landM2 floorM2",
                   rows, hold=CHUBU_WARNING)]
