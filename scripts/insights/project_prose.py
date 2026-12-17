"""Resolve a reviewed reading against explicit claims and cells. Never evaluate free-form formulas."""

from decimal import Decimal, ROUND_HALF_UP
import re
from unicodedata import normalize


GOALS = ("sell", "buy", "move", "land")
TAG = re.compile(r"\{\{((?:named|forecast_pct):[a-z_0-9-]+:[^:{}]+:[0-9-]+|[a-z_0-9:-]+)\}\}")
NUMBER = re.compile(r"\d+(?:\.\d+)?")
QUANTITY = re.compile(r"(\d+(?:\.\d+)?)(万㎡|万円(?:/㎡)?|億円|円|%|ポイント|世帯|事業所|戸|人|件|地点|倍|㎡|km|m|ha|階|本)")
UNSUPPORTED = re.compile(
    r"(必ず|確実に|間違いなく).{0,8}(上が|下が|値上|値下|儲か|売れ|増え|減る)"
    r"|今が(買い時|売り時)|価格(上昇|下落)は.{0,18}の(効果|おかげ|せい)"
)


def plain(value):
    if not isinstance(value, str) or not value.strip() or any(ord(ch) < 32 for ch in value):
        raise ValueError("Expected non-empty, single-line text")
    return value


def numbers(text):
    return set(NUMBER.findall(normalize("NFKC", text.replace("㎡", "平方m").replace("㎥", "立方m")).replace(",", "")))


def quantities(text):
    text = normalize("NFKC", text.replace("㎡", "面積単位")).replace("面積単位", "㎡")
    return set(QUANTITY.findall("".join(text.split()).replace(",", "")))


def _expand(match, tables):
    """A percentage point, a percent and a raw observation are not interchangeable."""
    token = match[1]
    value = resolve(token, tables)
    operation, key = token.split(":")[:2]
    table = tables[key]
    unit = table["unit"]
    if operation == "n":
        unit = "地点" if table["dataset"] == "land-points" else "件"
    elif operation in ("pct", "forecast_pct"):
        unit = "%"
    elif operation == "gap" and unit == "%":
        unit = "ポイント"
    suffix = match.string[match.end():]
    if not suffix.startswith(unit) or (unit == "万円" and suffix.startswith("万円/")):
        raise ValueError(f"Expected unit {unit} after {token}")
    return value


def reference_list(ids, refs, *, required=True):
    if (not isinstance(ids, list) or (required and not ids) or len(set(ids)) != len(ids)
            or any(key not in refs for key in ids)):
        raise ValueError(f"Missing or duplicated reference in {ids}")
    return {key: refs[key] for key in ids}


def cell(table, series, period, field="values"):
    if (not series.isascii() or not series.isdigit() or int(series) >= len(table["series"])
            or period not in table["periods"]):
        raise ValueError(f"Unknown series or period: {table['id']}/{series}/{period}")
    row = table["series"][int(series)]
    index = table["periods"].index(period)
    if field not in row or row[field][index] is None:
        raise ValueError(f"Missing {field} in {table['id']}/{series}/{period}")
    return Decimal(str(row[field][index]))


def _series_index(table, label):
    matches = [i for i, row in enumerate(table["series"]) if row["label"] == label]
    if len(matches) != 1:
        raise ValueError(f"Missing or ambiguous series label in {table['id']}")
    return str(matches[0])


def _change_percent(start, end):
    if start <= 0 or end < 0:
        raise ValueError("Invalid calculation or base in percentage")
    change = ((end - start) * 100 / start).quantize(Decimal(".1"), rounding=ROUND_HALF_UP)
    return f"{change:+.1f}" if change else "0.0"


def resolve(token, tables):
    parts = token.split(":")
    if len(parts) not in (4, 5) or parts[1] not in tables:
        raise ValueError(f"Uncited statistic: {token}")
    op, key, series, a, *rest = parts
    table = tables[key]
    # Towns and the municipality total share one table. Refer to the label,
    # and emit it with the value, so a row cannot silently stand in for the total.
    if table["id"] == "town_renters" and op != "named":
        raise ValueError("Census geography must be emitted with its value")
    if op == "forecast_pct":
        if (key != "population_projection" or table["id"] != key or rest
                or series not in ("総人口", "20代人口") or a <= "2020"):
            raise ValueError("Expected an identified projection and its 2020 census baseline")
        base = cell(table, _series_index(table, "2020年国勢調査 " + series), "2020")
        estimate = cell(table, _series_index(table, "将来推計 " + series), a)
        return f"{a}年推計の{series}は2020年国勢調査比で{_change_percent(base, estimate)}"
    if table["id"] == "population_projection" and op != "named":
        raise ValueError("Name the census or projection series when citing population")
    prefix = ""
    if op == "named" and not rest:
        prefix = series + "は"
        series = _series_index(table, series)
    if op in ("v", "n", "named") and not rest:
        value = cell(table, series, a, "counts" if op == "n" else "values")
        rendered = format(value.quantize(Decimal(".01"), rounding=ROUND_HALF_UP), ",.2f")
        return prefix + rendered.rstrip("0").rstrip(".")
    if op == "pct" and rest and a < rest[0] and table["unit"] != "%":
        start, end = cell(table, series, a), cell(table, series, rest[0])
        return _change_percent(start, end)
    if op == "gap" and rest and series != a:
        change = cell(table, series, rest[0]) - cell(table, a, rest[0])
        change = change.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        return f"{change:+,.2f}" if change else "0.00"
    raise ValueError(f"Invalid calculation or base in {token}")


def render(text, claims, tables):
    """Literal figures need a claim or period. Derived numbers must name their cells.

    Syntactic consistency cannot establish whether the interpretation is warranted.
    """
    raw = TAG.sub(" ", plain(text))
    if "{" in raw or "}" in raw or UNSUPPORTED.search(raw):
        raise ValueError(f"Unsupported narrative or placeholder: {text}")
    permitted, measures = set(), set()
    for claim in claims.values():
        permitted.update(numbers(claim["asOf"] + " " + claim["text"]))
        measures.update(quantities(claim["text"]))
    for t in tables.values():
        for series in t["series"]:
            permitted.update(numbers(series["label"]))
            measures.update(quantities(series["label"]))
        if t["dataset"] in {"land-points", "station-directory", "resident-registry"}:
            permitted.add("1")
        for p in t["periods"]:
            permitted.add(p[:4])
    unknown = numbers(raw) - permitted
    if unknown:
        raise ValueError(f"Unattributed number(s) {sorted(unknown)} in {text}")
    if quantities(raw) - measures:
        raise ValueError(f"Literal quantity or unit is not supported by the cited evidence: {text}")
    return TAG.sub(lambda match: _expand(match, tables), text)


def reading(content, claims, tables, *, lead=False):
    used_claims = reference_list(content["claimIds"], claims)
    used_tables = reference_list(content["tableIds"], tables, required=False)
    keys = ("headline", "reading") if lead else ("headline", "reading", "changesIf")
    return {
        **{k: render(content[k], used_claims, used_tables) for k in keys},
        "claimIds": list(used_claims), "tableIds": list(used_tables),
    }


def changes(items, claims):
    order = list(claims)
    seen = set()
    out = []
    for item in items:
        before, after = item["before"], item["after"]
        pair = reference_list([before, after], claims)
        first, last = pair[before].get("eventDate"), pair[after].get("eventDate")
        if ((before, after) in seen or order.index(before) >= order.index(after)
                or first and last and first > last):
            raise ValueError("Repeated or inverted change in the source timeline")
        seen.add((before, after))
        out.append({"before": before, "after": after, "note": render(item["note"], pair, {})})
    return out


def relate(report, link, reports):
    other_id = link["id"]
    if report["id"] == other_id or other_id not in reports:
        raise ValueError("A link requires a distinct, identified project")
    other = reports[other_id]
    here, there = link["here"], link["there"]
    anchor = reference_list([here], {c["id"]: c for c in report["timeline"]})[here]
    target = reference_list([there], {c["id"]: c for c in other["timeline"]})[there]
    return {"id": other_id, "title": other["title"], "here": here, "there": there,
            "note": render(link["note"], {"here": anchor, "there": target}, {})}
