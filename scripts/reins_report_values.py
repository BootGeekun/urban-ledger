"""Common units and integrity checks for derived, attributed public statistics."""
from decimal import Decimal, ROUND_HALF_UP
import math
import re
from unicodedata import normalize


KINDS = ("condo", "house", "newHouse", "land")
PRICE_FIELDS = "count priceManYen unitManYenM2 landM2 floorM2 ageYears"
LOCATION_FIELDS = "table group location kind " + PRICE_FIELDS
MONTH_FIELDS = "month area kind stage " + PRICE_FIELDS
BAND_FIELDS = "quarter area kind stage ceilingManYen count total sharePct"
ATTRIBUTES = {"condo": ("unit", "price", "floor", "age"),
              "house": ("price", "land", "floor", "age"),
              "houseAll": ("price", "land", "floor", "age"),
              "newHouse": ("price", "land", "floor"),
              "land": ("unit", "price", "land"), "land100to200": ("unit", "price", "land")}
MISSING = {None, "", "-", "--", "―", "ー", "–", "…", "－", "－.－", "―.―", "−"}
INTEGER = re.compile(r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)")
NUMBER = re.compile(rf"[+-]?{INTEGER.pattern}(?:\.[0-9]+)?")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text(value):
    return " ".join(normalize("NFKC", str(value)).replace("−", "-").split())


def number(value):
    if value in MISSING:
        return None
    if isinstance(value, str):
        value = text(value).replace("▲", "-").replace("△", "-")
        if value in MISSING:
            return None
        require(NUMBER.fullmatch(value), "Invalid report value")
        value = value.replace(",", "")
    n = Decimal(str(value))
    require(n.is_finite() and abs(n) < 10**12, "Non-finite or oversized value")
    if n == n.to_integral():
        return int(n)
    return float(n.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def count(value):
    n = number(value)
    require(type(n) is int and 0 <= n < 10**9, "Invalid observation count")
    return n


def prices(n, *, price=None, unit=None, land=None, floor=None, age=None, suppress=False):
    n = count(n)
    raw = (price, unit, land, floor, age)
    # Never reproduce residual cells on suppressed rows, or infer blanks from totals.
    values = [number(v) for v in raw] if n and not (suppress and n == 1) else [None] * 5
    require(all(v is None or v >= 0 for v in values), "Negative price, age or area")
    return [n, *values]


def location(table, group, place, kind, n, fields):
    n = count(n)
    if n > 1:
        expected = ATTRIBUTES[kind]
        require(len(fields) == len(expected), f"Table {table}: unexpected location columns")
        values = prices(n, **dict(zip(expected, fields, strict=True)))
        require(values[1] is not None, f"Table {table}: missing location price")
    else:
        values = prices(n)
    return [table, group, place, kind, *values]


def bands(quarter, area, kind, stage, ceilings, values):
    counts = [count(v) for v in values]
    total = counts.pop()
    require(len(counts) == len(ceilings) and sum(counts) == total, "Price bands do not reconcile")
    return [[quarter, area, kind, stage, limit, n, total, number(Decimal(n * 100) / total) if total else None]
            for limit, n in zip(ceilings, counts, strict=True)]


def series(name, fields, rows, *, hold=""):
    return {"name": name, "columns": fields.split(), "rows": rows, "hold": hold}


def safe_label(value):
    return (isinstance(value, str) and 0 < len(value) <= 145 and not value.startswith(("=", "@"))
            and not any(ord(ch) < 32 or ch in "<>" for ch in value))


LABEL_COLUMNS = frozenset(("area group location kind stage ageBand category scope market agency type calendar "
                           "dimension asset band code event").split())
DATE_COLUMNS = {"month", "quarter", "period", "year", "fiscalYear"}
COUNT_COLUMNS = {"count", "total", "previousInventory", "registered", "closed", "removed", "inventory",
                 "previous", "fiscalYtd", "priorFiscalYtd"}
PERIOD = re.compile(r"20[0-9]{2}-(?:0[1-9]|1[0-2])")
YEAR = re.compile(r"(?:19|20)[0-9]{2}")
CATEGORIES = {
    "stage": {"contract", "new", "inventory"}, "market": {"sale", "rent"},
    "calendar": {"calendar", "fiscal"},
    "kind": set(ATTRIBUTES) | {"land50to350", "residentialLand", "whole", "part"},
}


def validate_series(items):
    require(isinstance(items, list) and items, "No extracted indicators")
    names = set()
    for group in items:
        require(isinstance(group, dict) and set(group) == {"name", "columns", "rows", "hold"},
                "Bad indicator group")
        name, fields, rows = group["name"], group["columns"], group["rows"]
        require(safe_label(name) and name not in names and (group["hold"] == "" or safe_label(group["hold"])),
                "Duplicate or invalid indicator group")
        names.add(name)
        require(isinstance(fields, list) and 1 <= len(set(fields)) == len(fields) <= 40
                and all(re.fullmatch("[A-Za-z][A-Za-z0-9]+", col) for col in fields), "Bad indicator columns")
        require(isinstance(rows, list) and 0 < len(rows) <= 200000, "Missing or oversized indicator rows")
        numeric = 0
        labels = [i for i, f in enumerate(fields) if f in LABEL_COLUMNS]
        dates = [(i, f, YEAR if f in ("year", "fiscalYear") else PERIOD)
                 for i, f in enumerate(fields) if f in DATE_COLUMNS]
        choices = [(i, CATEGORIES[f]) for i, f in enumerate(fields) if f in CATEGORIES]
        stats = [(i, f, f in COUNT_COLUMNS, f.endswith("Pct"))
                 for i, f in enumerate(fields) if f not in LABEL_COLUMNS | DATE_COLUMNS | {"table"}]
        table = fields.index("table") if "table" in fields else None
        is_location = fields == LOCATION_FIELDS.split()
        for row in rows:
            require(isinstance(row, list) and len(row) == len(fields), "Wrong indicator column count")
            require(all(safe_label(row[i]) for i in labels), "Unexpected indicator label")
            require(all(row[i] in allowed for i, allowed in choices), "Unknown REINS category")
            for i, field, pattern in dates:
                require(isinstance(row[i], str) and pattern.fullmatch(row[i]) and
                        (field != "quarter" or row[i][-2:] in ("03", "06", "09", "12")), "Invalid edition")
            if table is not None:
                v = row[table]
                require((type(v) is int and 0 < v < 100) or safe_label(v), "Invalid table number")
            for i, field, integral, signed in stats:
                v = row[i]
                # The West report has no stock count on the closed-event rows.
                if name == "registration" and field in ("inventory", "previousInventory") and row[1] == "closed":
                    require(v is None, "Closed transactions cannot have an inventory count")
                    continue
                if integral:
                    require(type(v) is int and 0 <= v < 10**9, "Invalid number of observations")
                if v is not None:
                    numeric += 1
                    require(type(v) in (int, float) and math.isfinite(v) and abs(v) < 10**12 and
                            (signed or v >= 0) and (field != "sharePct" or 0 <= v <= 100),
                            "Invalid indicator value")
            if is_location:
                require(row[3] in ATTRIBUTES and type(row[4]) is int and row[4] >= 0
                        and (row[4] > 1 or all(value is None for value in row[5:])), "Suppressed location")
        require(numeric > 0, "No statistics in report")
