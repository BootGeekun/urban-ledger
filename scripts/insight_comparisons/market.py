"""Same-area, same-month evidence. A six-month reading needs two complete seasons."""
import re

from insights.inputs import digest
from .sources import KINKI, MONTHLY, PRICE, VOLUME, fact, page, unique


# 北海道地方 consists exclusively of 北海道. No other regional series is interchangeable.
MARKETS = {
    "01000": ("北海道", "2-1", MONTHLY),
    "13000": ("東京都", "4-1", MONTHLY),
    "23000": ("愛知県", "4-2", MONTHLY),
    "27000": ("大阪府", "4-3", KINKI),
}
MONTH = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")
FIRST_REINS_MONTH = "2025-01"  # New registration system. Never compare across its introduction.
INDEX_UNIT = "指数（2010年平均＝100）"
TREND_IDS = ("condo_price_trend", "condo_volume_trend", "condo_contract_trend")
PERIODS = (("early", 0, 3), ("late", 3, 6), ("half", 0, 6))


def _seasons(end):
    """Six months in chronological order, then their counterparts a year later."""
    if not isinstance(end, str) or not MONTH.fullmatch(end):
        raise ValueError("Invalid comparison month")
    final = int(end[:4]) * 12 + int(end[5:]) - 1
    return [f"{i // 12:04d}-{1 + i % 12:02d}" for year in (final - 12, final) for i in range(year - 5, year + 1)]


def _valid_index(value):
    return type(value) in (float, int) and 0 < value < 2**53


def _valid_count(n, minimum=0):
    return type(n) is int and minimum <= n < 2**53


def _monthly_indices(header, code, name, series_code, months):
    item = unique(header["series"], code=series_code)
    if not item:
        return {}
    price = header["dataset"] == PRICE
    if (item["prefectureCodes"] != [code[:2]] or item["name"] != ("北海道地方" if code == "01000" else name)
            or header["frequency"] != "monthly" or header["baseYear"] != 2010 or header["baseIndex"] != 100
            or header["seasonalAdjustment"] != ("original" if price else "seasonally-adjusted")):
        raise ValueError("Changed MLIT geography, denominator or adjustment")
    data = {}
    for month in months:
        row = unique(item["rows"], month=month)
        if not row:
            continue
        entry = row if price else row["values"].get("condo")
        if not entry or entry.get("referenceOnly") or row.get("referenceOnly"):
            continue
        value = entry.get("index" if price else "seasonallyAdjustedIndex")
        samples = entry.get("sampleCount")
        if _valid_index(value) and _valid_count(samples, 10):
            data[month] = value, samples
    return data


def _monthly_contracts(ledger, code, name, dataset, months):
    data = ledger.indexed(dataset, code[:2])
    if data is None:
        return {}
    header = ledger.manifest(dataset)
    reports = {}
    if dataset == KINKI:
        if (data["name"] != name or data["frequency"] != "month"
                or data["columns"][:5] != ["station", "propertyType", "stage", "period", "count"]):
            raise ValueError("Changed Kinki REINS geography or columns")
        for month in months:
            rows = [row for row in data["rows"] if row[:4] == ["", "condo", "contract", month]]
            if len(rows) > 1 or (rows and len(rows[0]) < 5):
                raise ValueError("Duplicate or malformed monthly Kinki REINS count")
            if rows and _valid_count(rows[0][4]):
                reports[month] = rows[0][4], header["sourceUrl"]
    else:
        if data["areaName"] != name:
            raise ValueError("Changed monthly REINS geography")
        for month in months:
            row = unique(data["rows"], month=month)
            if row is None or not row.get("existing_condominium"):
                continue
            count = row["existing_condominium"].get("contract_count")
            if not _valid_count(count):
                continue
            # An issue can contain revisions to preceding report months.
            report = header["reports"][header["reportsByMonth"][month]]
            issue = report.get("month")
            if not isinstance(issue, str) or not MONTH.fullmatch(issue) or not month <= issue <= header["through"]:
                raise ValueError("REINS issue month is invalid for its observation")
            reports[month] = count, report["url"]
    return reports


def comparison(ledger, code):
    if code not in MARKETS:
        return None
    name, series, reins = MARKETS[code]
    price, volume, sales = (ledger.manifest(dataset) for dataset in (PRICE, VOLUME, reins))
    ends = [header["through"] for header in (price, volume, sales)]
    if not all(isinstance(m, str) and MONTH.fullmatch(m) for m in ends):
        raise ValueError("Invalid comparison month")
    end = min(ends)
    seasons = _seasons(end)
    pair = (seasons[5], end)
    if pair[0] < FIRST_REINS_MONTH:
        return None
    months = seasons if seasons[0] >= FIRST_REINS_MONTH else pair
    prices = _monthly_indices(price, code, name, series, months)
    volumes = _monthly_indices(volume, code, name, series, months)
    reports = _monthly_contracts(ledger, code, name, reins, months)
    available = prices.keys() & volumes.keys() & reports.keys()
    if not available.issuperset(pair):
        return None

    def collect(period):
        return [
            ([data[m][0] for m in period], [data[m][1] for m in period], [header["source"]])
            for data, header in ((prices, price), (volumes, volume))
        ] + [([reports[m][0] for m in period], [], list(dict.fromkeys(reports[m][1] for m in period)))]

    monthly = collect(pair)
    # One weak month anywhere blocks all three trend lines. No substitution with
    # a regional proxy, a rolling average, a different issuer or an older period.
    complete = available.issuperset(seasons) and all(reports[m][0] >= 10 for m in seasons)
    return render(code, end, *(values for values, _, _ in monthly),
                  [urls for _, _, urls in monthly], collect(seasons) if complete else None)


def _unpack(f, *, index):
    nums = f["values"]
    values = [nums[f"{side}{i}"] for side in ("before", "after") for i in range(1, 7)]
    samples = [nums[f"{side}Sample{i}"] for side in ("before", "after") for i in range(1, 7)] if index else []
    return values, samples, f["sources"]


def replay(document):
    """Recompute from retained monthly observations, not later seasonal revisions."""
    try:
        facts = document["evidence"]
        if len(facts) not in (3, 6):
            raise ValueError("Expected three aligned monthly indicators and optionally three trends")
        pairs = [[f["values"]["before"], f["values"]["after"]] for f in facts[:3]]
        window = [_unpack(f, index=i < 2) for i, f in enumerate(facts[3:])] or None
        result = render(document["areaCode"], facts[0]["period"].split("/")[-1],
                        *pairs, [f["sources"] for f in facts[:3]], window)
        if digest(result["evidence"]) != digest(facts):
            raise ValueError("Market periods, observations or derived values do not agree")
        return result
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError("Malformed retained market observations") from exc


def percentage(before, after):
    return round((after / before - 1) * 100, 6)


def _rate(change):
    if change == 0:
        return "横ばい"
    prefix = "＋" if change > 0 else "−"
    return prefix + ("0.1％未満" if abs(change) < 0.05 else f"{abs(change):.1f}％")


def _span(a, b):
    if a[:4] == b[:4]:
        return f"{int(a[5:])}〜{int(b[5:])}月"
    return f"{int(a[5:])}月〜{b[:4]}年{int(b[5:])}月"


def _aggregate(values, samples, *, index):
    if index:
        valid = len(samples) == 12 and all(_valid_count(n, 10) for n in samples) and all(map(_valid_index, values))
    else:
        valid = not samples and all(_valid_count(n, 10) for n in values)
    if len(values) != 12 or not valid:
        raise ValueError("Invalid six-month market sample")
    result = {}
    for i, value in enumerate(values):
        key = "before" if i < 6 else "after"
        result[f"{key}{i % 6 + 1}"] = value
        if index:
            result[f"{key}Sample{i % 6 + 1}"] = samples[i]
    for part, start, stop in PERIODS:
        divisor = stop - start
        # Growth of period means, not the mean of monthly growth rates.
        before = sum(values[start:stop])
        after = sum(values[start + 6:stop + 6])
        result[part + "Before"] = round(before / divisor, 6) if index else before
        result[part + "After"] = round(after / divisor, 6) if index else after
        result[part + "ChangePercent"] = percentage(before, after)
    return result


def _trend_facts(monthly, seasons, window):
    if seasons[0] < FIRST_REINS_MONTH or len(window) != 3:
        raise ValueError("Incomplete or incompatible market windows")
    period = seasons[6] + "/" + seasons[-1]
    labels = ("マンション価格指数", "既存マンション販売量指数", "中古マンションの成約報告")
    facts = []
    for i, (nums, samples, links) in enumerate(window):
        point = monthly[i]
        values = _aggregate(nums, samples, index=i < 2)
        if point["values"]["before"] != nums[5] or point["values"]["after"] != nums[-1]:
            raise ValueError("Market window and monthly endpoints differ")
        if ((point["dataset"] != MONTHLY and links != point["sources"]) or len(links) > 12
                or not set(point["sources"]).issubset(links)):
            raise ValueError("Market attribution differs from the monthly series")
        statements = []
        for part, start, stop in PERIODS:
            months = _span(seasons[6 + start], seasons[5 + stop])
            before, after = values[part + "Before"], values[part + "After"]
            numbers = f"{before:.2f}から{after:.2f}" if i < 2 else f"{before:,}件から{after:,}件"
            statements.append(f"{months}は{numbers}（{_rate(values[part + 'ChangePercent'])}）")
        measure = "各期間の月平均" if i < 2 else "各期間の合計"
        text = (f"{point['areaName']}の{labels[i]}（{measure}）。"
                f"{seasons[6][:4]}年{_span(seasons[6], seasons[-1])}を前年同期と比較。"
                + "、".join(statements) + "。")
        facts.append(fact(point["areaCode"], point["areaName"], TREND_IDS[i], point["dataset"],
                          period, point["unit"], values, links, text))
    return facts


def _outlook(price, volume, reports):
    """Interpret the last three months relative to last year, not just the final month."""
    p0, v0, r0 = (round(v["earlyChangePercent"], 1) for v in (price, volume, reports))
    p, v, r = (round(v["lateChangePercent"], 1) for v in (price, volume, reports))
    price_text = "価格指数は上昇" if p > 0 else "価格指数は低下" if p < 0 else "価格指数はほぼ横ばい"
    if 0 < p < p0:
        price_text = "価格の伸びは鈍化"
    change = reports["lateAfter"] - reports["lateBefore"]
    if v < 0 and r < 0:
        narrowing = v0 < v and r0 < r
        if narrowing:
            movement = "販売量と成約報告の前年割れ幅は縮小"
        elif v < v0 < 0 and r < r0 < 0:
            movement = "販売量と成約報告の落ち込みは拡大"
        else:
            movement = "販売量と成約報告はともに前年割れ"
        if 0 < p < p0 and narrowing:
            buy = "価格の伸びは鈍りましたが、成約報告の前年割れ幅は縮まりました。取引減が続いて価格も下がると見て、購入を待つ根拠は弱まっています。"
            sell = "価格の伸びが緩むなか、前半と同じ上昇率を見込んで売出額を決めると、買い手の反応が鈍るおそれがあります。"
        elif p > 0 and narrowing:
            buy = "取引の落ち込みが和らぐなか、価格は前年を上回っています。大幅な値引きを当て込むと、予算に収まる候補を多く見積もるおそれがあります。"
            sell = "売出額を上げるなら、内覧が少ない場合の価格見直しの時期も決めておくと、売却の長期化に備えられます。"
        elif p > 0:
            buy = "値上がりに取引の増加は伴っていません。価格上昇を理由に購入を急ぐより、近い条件で成立した単価を交渉の軸にできる局面です。"
            sell = "このまま取引が前年を下回ると、指数の上昇分を一律に上乗せした売出額では、買い手を待つ期間が長引くおそれがあります。"
        else:
            buy = "価格も取引も勢いが弱い時期です。購入を急ぐ前に、同じ予算で広さをどこまで選べるかが比較の軸になります。"
            sell = "取引が前年を下回る時期に高めの価格で売り出すなら、買い手の反応を待つ期間も売却日程に見込む必要があります。"
        sell = f"後半3か月の成約報告は前年同期より{-change:,}件減りました。" + sell
    elif v > 0 and r > 0:
        if v > r:
            movement = "成約報告の伸びは販売量を下回る"
            buy = "登記から見る販売量ほど中古の成約は伸びていません。購入競争が同じ勢いで強まっているとみると、予算を上げすぎるおそれがあります。"
            sell = (f"後半3か月の成約報告は前年同期より{change:,}件増えました。"
                    "登記の伸びだけを頼りに短期で売れると見込むと、住み替えの日程が窮屈になりかねません。")
        else:
            movement = "販売量と成約報告がともに増加"
            buy = "取引が増えた時期です。予算に近い成約事例から、実際に買えた広さを比べる材料が増えています。"
            sell = "新しい成約事例が増えたので、過去の高値だけに頼らず、直近の単価の分布から売出価格の幅を絞れる時期です。"
    else:
        movement = "販売量指数" + _rate(v) + "、成約報告" + _rate(r)
        if r > 0:
            buy = "登記上の販売量は増えていなくても、中古では取引が増えています。買い手が減ったと見て値引きを当て込むのは早い局面です。"
            sell = "登記上の販売量よりも中古の成約に動きがあります。買い替えの計画では、広い市場の鈍さだけで売却を先送りする理由は弱まります。"
        elif r < 0:
            buy = "登記上の販売量と異なり、中古の成約は減りました。購入を急ぐかは、中古の売出額と成約単価の差も判断材料になります。"
            sell = "中古の成約が減るなか、販売量指数だけを頼りにすると、予定した売却日までの余裕を短く見積もるおそれがあります。"
        else:
            buy = "中古の成約件数は前年とほぼ同水準です。購入予算を動かす材料としては、取引の件数より成約単価の動きが重要になります。"
            sell = "中古の成約件数は前年とほぼ同水準です。取引が増えることを当て込んだ強気の値付けには慎重さが要ります。"
    return price_text + "、" + movement, buy, sell


def _trend_reading(name, seasons, facts):
    price, volume, reports = [f["values"] for f in facts]
    title, buy, sell = _outlook(price, volume, reports)
    period = seasons[6][:4] + "年" + _span(seasons[6], seasons[-1])
    summary = (
        f"{name}の{period}は前年同期比で、マンション価格指数が{_rate(price['halfChangePercent'])}、"
        f"既存マンション販売量指数が{_rate(volume['halfChangePercent'])}。"
        f"中古マンションの成約報告は{reports['halfBefore']:,}件から{reports['halfAfter']:,}件"
        f"（{_rate(reports['halfChangePercent'])}）でした。"
    )
    first, last = _span(seasons[6], seasons[8]), _span(seasons[9], seasons[11])
    if seasons[8][:4] != seasons[9][:4]:
        last = seasons[9][:4] + "年" + last

    def pair_text(row):
        return _rate(row["earlyChangePercent"]) + " → " + _rate(row["lateChangePercent"])

    body = (
        f"{first}と{last}の前年同期比を順に見ると、価格指数は{pair_text(price)}、"
        f"販売量指数は{pair_text(volume)}、成約報告は{pair_text(reports)}です。"
    )
    changes = [reports[f"after{i}"] - reports[f"before{i}"] for i in range(1, 7)]
    if all(n < 0 for n in changes):
        body += "成約報告は6か月とも前年同月を下回りました。"
    elif all(n > 0 for n in changes):
        body += "成約報告は6か月とも前年同月を上回りました。"
    else:
        n = sum(diff > 0 for diff in changes[3:])
        body += f"後半3か月のうち、成約報告が前年同月を上回ったのは{n}か月です。"
    return summary, {"buy": (title, body, buy), "sell": (title, body, sell)}


def render(code, end, prices, volumes, counts, sources, window=None):
    name, _, reins = MARKETS[code]
    seasons = _seasons(end)
    start = seasons[5]
    if (start < FIRST_REINS_MONTH or len(sources) != 3
            or not all(len(xs) == 2 for xs in (prices, volumes, counts))
            or not all(_valid_count(n) for n in counts)
            or not all(_valid_index(n) for n in (*prices, *volumes))):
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
            code, name, key, dataset, period, INDEX_UNIT,
            {"before": pair[0], "after": pair[1], "changePercent": percentage(*pair)}, links,
            f"国土交通省によると、{region}の{label}は、{dates}の順に{pair[0]:.{digits}f}、{pair[1]:.{digits}f}です。",
        ))
    issuer = "近畿レインズ" if reins == KINKI else "不動産流通推進センターのレインズ統計"
    facts.append(fact(
        code, name, "condo_contract_count", reins, period, "件",
        {"before": counts[0], "after": counts[1], "delta": counts[1] - counts[0]}, sources[2],
        f"{issuer}で、{name}の中古マンションの成約報告は{dates}の順に{counts[0]:,}件、{counts[1]:,}件です。",
    ))
    signals = []
    if (prices[1] - prices[0]) * (volumes[1] - volumes[0]) < 0:
        signals.append("price_volume_opposite")
    if (volumes[1] - volumes[0]) * (counts[1] - counts[0]) < 0:
        signals.append("volume_reports_opposite")
    caution = ("価格指数は新築を含み得る原系列、販売量指数は個人が取得した既存住宅の登記を季節調整した値です。"
               "中古の成約報告とは対象と計上月が異なります。")
    if window is not None:
        trends = _trend_facts(facts, seasons, window)
        summary, templates = _trend_reading(name, seasons, trends)
        facts.extend(trends)
        caution += "同じ月の組み合わせで、指数は月平均、報告は合計を前年と比べました。"
    else:
        # Keep the published month verifiable. Do not infer direction over time from a single pair.
        month = f"{end[:4]}年{int(end[-2:])}月"
        price = f"価格指数は前年同月比{_rate(percentage(*prices))}"
        volume = f"販売量指数は同{_rate(percentage(*volumes))}"
        sold = f"中古マンションの成約報告は前年同月の{counts[0]:,}件から{counts[1]:,}件になりました。"
        summary = f"{name}の{month}の{price}、{volume}。{sold}"
        templates = {key: (f"{month}の公表値", f"{price}、{volume}。", sold) for key in ("buy", "sell")}
    return page("prefecture", facts, signals, summary, caution, templates)
