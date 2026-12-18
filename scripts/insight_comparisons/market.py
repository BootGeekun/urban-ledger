"""Single-prefecture market comparisons. Never substitute a multi-prefecture series."""
import re

from .sources import KINKI, MONTHLY, PRICE, VOLUME, fact, page, unique


# 北海道地方 consists exclusively of 北海道. No other regional series is interchangeable.
MARKETS = {
    "01000": ("北海道", "2-1", MONTHLY),
    "13000": ("東京都", "4-1", MONTHLY),
    "23000": ("愛知県", "4-2", MONTHLY),
    "27000": ("大阪府", "4-3", KINKI),
}
MONTH = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")


def index_pair(header, code, name, series_code, months):
    item = unique(header["series"], code=series_code)
    if not item:
        return None
    price = header["dataset"] == PRICE
    if (item["prefectureCodes"] != [code[:2]] or item["name"] != ("北海道地方" if code == "01000" else name)
            or header["frequency"] != "monthly" or header["baseYear"] != 2010 or header["baseIndex"] != 100
            or header["seasonalAdjustment"] != ("original" if price else "seasonally-adjusted")):
        raise ValueError("Changed MLIT geography, denominator or adjustment")
    pair = []
    for month in months:
        row = unique(item["rows"], month=month)
        if not row:
            return None
        entry = row if price else row["values"].get("condo")
        if not entry:
            return None
        value = entry.get("index" if price else "seasonallyAdjustedIndex")
        if (entry.get("referenceOnly") or type(value) not in (float, int) or not 0 < value < 2**53
                or type(entry.get("sampleCount")) is not int or entry["sampleCount"] < 10):
            return None
        pair.append(value)
    return pair


def contracts(ledger, code, name, dataset, months):
    data = ledger.indexed(dataset, code[:2])
    if data is None:
        return None
    header = ledger.manifest(dataset)
    pair, links = [], []
    if dataset == KINKI:
        if (data["name"] != name or data["frequency"] != "month"
                or data["columns"][:5] != ["station", "propertyType", "stage", "period", "count"]):
            raise ValueError("Changed Kinki REINS geography or columns")
        links = [header["sourceUrl"]]
        for month in months:
            values = [row[4] for row in data["rows"] if row[:4] == ["", "condo", "contract", month]]
            if len(values) != 1:
                return None
            pair.append(values[0])
    else:
        if data["areaName"] != name:
            raise ValueError("Changed monthly REINS geography")
        for month in months:
            row = unique(data["rows"], month=month)
            if row is None or not row.get("existing_condominium"):
                return None
            pair.append(row["existing_condominium"].get("contract_count"))
            # An issue can contain revisions to preceding report months.
            report = header["reports"][header["reportsByMonth"][month]]
            if not month <= report["month"] <= header["through"]:
                raise ValueError("REINS issue predates its observation")
            links.append(report["url"])
    if not all(type(count) is int and count >= 0 for count in pair):
        return None
    return pair, list(dict.fromkeys(links))


def percentage(before, after):
    return round((after / before - 1) * 100, 6)


def describe(values):
    change = percentage(*values)
    if values[1] == values[0]:
        return "横ばいでした"
    if abs(change) < 0.05:
        return "小幅に上昇しました" if values[1] > values[0] else "小幅に低下しました"
    return f"{abs(change):.1f}％" + ("上昇しました" if change > 0 else "低下しました")


def comparison(ledger, code):
    if code not in MARKETS:
        return None
    name, series, reins = MARKETS[code]
    price, volume, sales = (ledger.manifest(dataset) for dataset in (PRICE, VOLUME, reins))
    ends = [header["through"] for header in (price, volume, sales)]
    if not all(MONTH.fullmatch(month) for month in ends):
        raise ValueError("Invalid comparison month")
    end = min(ends)
    start = f"{int(end[:4]) - 1:04}{end[4:]}"
    if start < "2025-01":  # reporting system changed in January 2025
        return None
    months = start, end
    prices = index_pair(price, code, name, series, months)
    volumes = index_pair(volume, code, name, series, months)
    reports = contracts(ledger, code, name, reins, months)
    if not prices or not volumes or not reports:
        return None
    counts, links = reports
    return render(code, end, prices, volumes, counts, ([price["source"]], [volume["source"]], links))


def replay(document):
    """Check an adopted month independently of later seasonal revisions."""
    facts = document["evidence"]
    if len(facts) != 3:
        raise ValueError("Expected three market indicators")
    pairs = [[f["values"]["before"], f["values"]["after"]] for f in facts]
    return render(document["areaCode"], facts[0]["period"].split("/")[-1], *pairs, [f["sources"] for f in facts])


def render(code, end, prices, volumes, counts, sources):
    name, _, reins = MARKETS[code]
    start = f"{int(end[:4]) - 1:04}{end[4:]}"
    if (not MONTH.fullmatch(end) or start < "2025-01"
            or not all(type(n) is int and n >= 0 for n in counts)
            or not all(type(n) in (int, float) and 0 < n < 2**53 for n in (*prices, *volumes))):
        raise ValueError("Invalid market observations or months")
    period = f"{start}/{end}"
    dates = f"{start[:4]}年{int(start[-2:])}月と{end[:4]}年{int(end[-2:])}月"
    region = "北海道地方（北海道のみ）" if code == "01000" else name
    facts = []
    for key, dataset, label, pair, links in (
        ("condo_price_index", PRICE, "マンション（区分所有）の価格指数（原系列）", prices, sources[0]),
        ("condo_sales_volume", VOLUME, "既存マンションの販売量指数（季節調整済み）", volumes, sources[1]),
    ):
        digits = 2 if dataset == PRICE else 1
        facts.append(fact(
            code, name, key, dataset, period, "指数（2010年平均＝100）",
            {"before": pair[0], "after": pair[1], "changePercent": percentage(*pair)}, links,
            f"国土交通省によると、{region}の{label}は、{dates}の順に{pair[0]:.{digits}f}、{pair[1]:.{digits}f}です。",
        ))
    issuer = "近畿レインズ" if reins == KINKI else "不動産流通推進センターのレインズ統計"
    facts.append(fact(
        code, name, "condo_contract_count", reins, period, "件",
        {"before": counts[0], "after": counts[1], "delta": counts[1] - counts[0]}, sources[2],
        f"{issuer}で、{name}の中古マンションの成約報告は{dates}の順に{counts[0]:,}件、{counts[1]:,}件です。",
    ))
    summary = (
        f"{name}では、{end[:4]}年{int(end[-2:])}月のマンション価格指数が前年同月比で{describe(prices)}。"
        f"同じ月に既存マンションの販売量指数は前年同月比で{describe(volumes)}。"
        f"レインズの中古マンションの成約報告は{counts[0]:,}件から{counts[1]:,}件になりました。"
    )
    caution = (
        "価格指数は原系列で中古以外も含み得ます。販売量指数は個人が購入した既存住宅の登記を季節調整したものです。"
        "いずれも2010年平均を100とします。レインズの成約報告とは対象や集計時点が異なり、個別物件の価格や売却期間は分かりません。"
    )
    signals = []
    if (prices[1] - prices[0]) * (volumes[1] - volumes[0]) < 0:
        signals.append("price_volume_opposite")
    if (volumes[1] - volumes[0]) * (counts[1] - counts[0]) < 0:
        signals.append("volume_reports_opposite")
    return page("prefecture", facts, signals, summary, caution, {
        "sell": (
            "価格の動きと取引の件数を分けて見る",
            "価格指数だけでは、売り出す物件と似た住戸にどれだけ買い手がついたかは分かりません。",
            "最寄り駅と築年数、広さをそろえ、近隣で成約した住戸の件数と単価を確認してください。",
        ),
        "buy": (
            "購入候補に近い住戸の成約を調べる",
            "広い地域の価格指数と販売量から、希望する間取りや立地の物件がどのくらい選べるかは判断できません。",
            "通える駅の範囲を決め、同じ広さと築年帯の売り出し物件と直近の成約事例を比較してください。",
        ),
    })
