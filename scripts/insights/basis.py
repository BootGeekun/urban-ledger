"""Compare the evidence cited by readers' purposes, even when page counts are stable."""
import json

from .inputs import CODE, check_manifest, read_checked


# These are independent questions, not a score. A city can appear on several rows.
BASIS = {
    "people": ("地域共通　人口と世帯", "common", {"population", "households"}),
    "condo": ("売却　中古マンションの成約単価", "sell", {"condo_contract"}),
    "land": ("売却　住宅地の成約単価", "sell", {"land_contract"}),
    "points": ("売却　公示地価と継続地点の比較", "sell", {"land_price", "land_sites"}),
    "level": ("売却　住宅地の公示地価の水準", "sell", {"land_level"}),
    "stock": ("売却　空き家の参考値", "sell", {"vacancy"}),
    "buyCondo": ("購入　中古マンションの成約総額と単価", "buy", {"condo_contract"}),
    "buyLand": ("購入　住宅地の成約総額と単価", "buy", {"land_contract"}),
    "starts": ("購入　分譲共同住宅の着工", "buy", {"condo_starts"}),
    "buyTrend": ("購入　住宅地の公示地価の5年間の変化", "buy", {"land_price_5y"}),
    "buyLevel": ("購入　住宅地の公示地価の水準", "buy", {"land_level"}),
    "rent": ("転居　30〜49㎡の支払家賃", "move", {"housing_rent"}),
    "rent50": ("転居　50〜69㎡の支払家賃", "move", {"housing_rent_50_69"}),
    "rentMonthly": ("転居　調査地区の月次家賃の前年比", "move", {"rent_change"}),
    "rentals": ("土地活用　貸家共同住宅の着工", "land", {"rental_starts"}),
    "tenure": ("土地活用　民営の借家に住む世帯の割合", "land", {"renter_share"}),
    "vacancy": ("土地活用　空き家の割合の変化", "land", {"vacancy_change"}),
}


def usable_rent(fact, signals):
    # A published zero means below the reporting unit, not a rent of zero yen.
    amount = fact["values"].get("value")
    return type(amount) is int and amount > 0 and "housing_rent_small_base" not in signals


def cited(page):
    """A number present only in the annex or belonging to another city does not count."""
    local = {f["id"] for f in page["evidence"] if f["areaCode"] == page["areaCode"]
             and (f["id"] not in {"housing_rent", "housing_rent_50_69"} or usable_rent(f, page["signals"]))}
    result = set()
    for key, (_, purpose, required) in BASIS.items():
        reading = page["readings"][purpose]
        if reading and required <= local.intersection(reading["evidence"]):
            result.add(key)
    return result


def previous_index(current, paths):
    header = json.loads(current.read_bytes())
    check_manifest("regional-insights", header)
    if (header["schemaVersion"] != 1 or header["method"] != "template"
            or header["sha256"].keys() != paths.keys()):
        raise ValueError("Incorrect prior regional publication")
    index = {}
    for code, checksum in header["sha256"].items():
        page = read_checked(paths[code], checksum)
        if page["areaCode"] != code or page["method"] != "template" or page["schemaVersion"] != 1:
            raise ValueError("Prior regional identity mismatch")
        index[code] = cited(page)
    return index


def summarize(payloads, current, paths):
    """Read the verified prior files before the publisher writes any replacements."""
    after = {code: cited(json.loads(body)) for code, body in payloads.items()}
    if not current.exists() and not paths:
        status, before = "initial", {}
    else:
        try:
            before = previous_index(current, paths)
            status = "compared"
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            # Do not prevent repair of a corrupt prior edition or call its counts zero.
            status, before = "unavailable", {}
    shared = before.keys() & after.keys()
    rows = {}
    for key in BASIS:
        old = {code for code, selected in before.items() if key in selected}
        new = {code for code, selected in after.items() if key in selected}
        rows[key] = {"current": len(new)}
        if status == "compared":
            rows[key].update(previous=len(old), lost=sorted((old - new) & shared))
    return {"status": status, "rows": rows}


def markdown(report):
    """The public summary contains only predefined labels, counts and checked area codes."""
    mode = report["status"]
    if mode not in ("initial", "unavailable", "compared"):
        raise ValueError("Unknown regional comparison status")
    lines = ["### 解説で地元の統計を引用した市区数", ""]
    if mode != "compared":
        lines += ["初版のため前回比較はありません。" if mode == "initial" else
                  "前回の根拠を検証できず、増減は未確認です。", ""]
    lines += ["| 解説の目的と引用した統計 | 前回 | 今回 | 引用しなくなった市区 |", "| --- | ---: | ---: | --- |"]
    for key, (label, _, _) in BASIS.items():
        values = report["rows"][key]
        current = values["current"]
        old = removed = "—"
        if type(current) is not int or current < 0:
            raise ValueError("Invalid regional count")
        if mode == "compared":
            previous, codes = values["previous"], values["lost"]
            if (type(previous) is not int or not isinstance(codes, list) or len(codes) > previous
                    or not all(isinstance(c, str) and CODE.fullmatch(c) for c in codes)
                    or sorted(set(codes)) != codes):
                raise ValueError("Invalid regional comparison")
            old = f"{previous:,}"
            removed = f"{len(codes):,}"
            if codes:
                removed += "（" + "、".join(codes[:5]) + (" ほか" if len(codes) > 5 else "") + "）"
        lines.append(f"| {label} | {old} | {current:,} | {removed} |")
    lines.extend(["", "前回も今回も掲載した市区のうち、引用をやめた市区の数とコードを最大5件示します。"
                  "別の指標への切り替えも含みます。地域の削除・撤回は別集計です。",
                  "上位地域の家賃、推計戸数が少ない家賃、表章単位未満の家賃は除外します。各行には重複があります。"])
    return "\n".join(lines)
