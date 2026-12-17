"""Select comparison families, preserving the geographic and temporal unit of each release."""

from calendar import monthrange
from datetime import date, timedelta, timezone
from hashlib import sha256
import json
from math import isfinite
import re
from urllib.parse import urlsplit

from .project_context import PROJECTIONS, daytime_context, paid_rent_context, population_context
from .project_housing_releases import housing_available
from .project_land_releases import release_land_comparisons
from .project_passengers import passenger_comparisons
from .project_sales import district_tables, validate_summaries
from .project_station_sales import station_comparisons
from .project_supply import supply_comparisons, supply_intensity
from .project_tenure import renter_comparisons
from .projects import instant, under


JST = timezone(timedelta(hours=9))
PROJECTION_TABLE = "population_projection"
PROJECTION_PUBLISHED = date(2023, 12, 22)
PROJECTION_YEARS = tuple(range(2020, 2051, 5))
PROJECTION_LABELS = ("2020年国勢調査 総人口", "2020年国勢調査 20代人口", "将来推計 総人口", "将来推計 20代人口")
# The editor chooses the type and pins places. Missing local measurements never change scope.
PROFILES = {
    "rail": ("鉄道・新駅", "passengers land station sales people daytime towns"),
    "precinct": ("駅前再開発", "land sales passengers station people daytime condo"),
    "residential": ("分譲・大規模住宅", "station sales condo people towns land"),
    "rental": ("賃貸住宅・寮", "rental towns rent people passengers land sales"),
    "retail": ("商業施設", "people daytime towns passengers station land sales"),
    "road": ("道路・交通", "land people daytime towns"),
    "logistics": ("物流施設", "land people daytime towns"),
    "public": ("公共施設", "people daytime towns passengers"),
}
PLACE_KEYS = {"station": "saleStations", "sales": "districtSales", "land": "landStation",
              "towns": "rentalTowns", "passengers": "passengerStations"}
LIMITS = {
    "station": "指定した路線と駅で成約の年報を照合できません。",
    "sales": "同じ期間の地区別成約を比較するには、四半期の収録範囲または件数が不足しています。",
    "land": "指定した範囲では比較に必要な継続標準地がそろいません。",
    "towns": "指定した町のうち、借家割合の分母と分子を独立して確認できる町が足りません。",
    "passengers": "対象駅と事業者を継続して区別できる乗降データが不足しています。",
}


def public_url(value):
    url = urlsplit(value)
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
            or "\\" in value or any(ord(c) <= 32 for c in value)):
        raise ValueError("A public HTTPS citation is required")
    return value


def comparison_table(table_id, dataset, title, unit, period_kind, periods, series, summary, method, caution, sources):
    return {"id": table_id, "dataset": dataset, "title": title, "unit": unit,
            "periodKind": period_kind, "periods": list(map(str, periods)),
            "series": [{"label": label, "values": values} for label, values in series],
            "summary": summary, "method": method, "caution": caution,
            "sources": list(dict.fromkeys(sources))}


def completed_xit001_quarters(year, acquired_at):
    """Count quarters whose last day has already passed in Japan."""
    acquired_on = acquired_at.astimezone(JST).date()
    return sum(date(year, month, monthrange(year, month)[1]) < acquired_on for month in (3, 6, 9, 12))


def _packet(spec, root, code, name, as_of, trace):
    """Only pre-aggregated XIT001 extracts. No key, network client, address or individual rows."""
    if set(spec) != {"path", "sha256", "district"}:
        raise ValueError("A pinned district extract is required")
    body = under(root, spec["path"]).read_bytes()
    if sha256(body).hexdigest() != spec["sha256"]:
        raise ValueError("Changed district extract")
    item = json.loads(body)
    if (set(item) != {"receipts", "series"} or not item["series"]
            or len(item["receipts"]) != len(item["series"])):
        raise ValueError("One receipt per annual extract is required")
    district = spec["district"]
    indexed = validate_summaries(item["series"], code, district)
    end = as_of.astimezone(JST).year
    for row, receipt in zip(item["series"], item["receipts"], strict=True):
        year = row["year"]
        url = (f"https://www.reinfolib.mlit.go.jp/ex-api/external/XIT001?year={year}"
               f"&city={code}&priceClassification=02")
        if not isinstance(receipt, dict) or set(receipt) != {"request", "hash", "at"}:
            raise ValueError("Wrong date or scope in XIT001 receipt")
        acquired_at = instant(receipt["at"])
        if (receipt["request"] != url
                or not re.fullmatch("[a-f0-9]{64}", receipt["hash"]) or year > end
                or year > acquired_at.astimezone(JST).year or acquired_at > as_of):
            raise ValueError("Wrong date or scope in XIT001 receipt")
        completed = completed_xit001_quarters(year, acquired_at)
        # Summary validation already checked that the first-half quarters are a subset of these.
        if any(quarter > completed for sample in row["annual"].values() for quarter in sample["quarters"]):
            raise ValueError("XIT001 receipt predates the end of a reported quarter in Japan")
    trace["mlit-xit001"] = {"sha256": spec["sha256"], "receipts": item["receipts"]}
    return indexed


def _districts(extracts, root, code, name, as_of, trace):
    if not isinstance(extracts, list) or not 1 <= len(extracts) <= 4:
        raise ValueError("Select one to four named districts")
    pins, selected = {}, {}
    for spec in extracts:
        if spec["district"] in selected:
            raise ValueError("Repeated sale district")
        records = {}
        indexed = _packet(spec, root, code, name, as_of, records)
        pin = records["mlit-xit001"]
        if pins and pin["receipts"] != next(iter(pins.values()))["receipts"]:
            raise ValueError("Do not mix different XIT001 samples")
        pins[spec["district"]] = pin
        selected[spec["district"]] = indexed
    trace["mlit-xit001"] = pins
    now = as_of.astimezone(JST)
    if now.year < 2026:
        return []
    dates = sorted({instant(r["at"]).astimezone(JST).date().isoformat()
                    for r in next(iter(pins.values()))["receipts"]})
    stamp = dates[0] if len(dates) == 1 else f"{dates[0]}〜{dates[-1]}"
    result = []
    for table in district_tables(selected, name, now.year):
        if table["id"] == "sales_half" and now.month <= 6:
            continue
        table["method"] += f"市区町村コード{code}、価格区分02。{stamp}（日本時間）に取得した公表分。"
        result.append(table)
    return result


def _period_end(kind, period, dataset):
    if kind == "date":
        day = date.fromisoformat(period)
        if period != day.isoformat():
            raise ValueError("Use YYYY-MM-DD")
        return day
    if kind == "month":
        start = date.fromisoformat(period + "-01")
        if period != start.isoformat()[:7]:
            raise ValueError("Use YYYY-MM")
        return date(start.year, start.month, monthrange(start.year, start.month)[1])
    if kind not in ("year", "fiscal_year") or not re.fullmatch("[0-9]{4}", period):
        raise ValueError("Use a four-digit year")
    year = int(period)
    if kind == "fiscal_year":
        return date(year + 1, 3, 31)
    if dataset in {"resident-registry", "land-points"}:
        return date(year, 1, 1)
    if dataset in {"census-rental-tenure", "census-daytime", "housing-rent"}:
        return date(year, 10, 1)
    return date(year, 12, 31)


def check_table(row, as_of, area_code=None):
    if not all(row[k].strip() for k in ("id", "title", "dataset", "unit", "summary", "caution", "method", "credit")):
        raise ValueError("Incomplete comparison")
    if not row["sources"] or not all(public_url(url) for url in row["sources"]):
        raise ValueError("Missing statistical source")
    periods = row["periods"]
    if (not periods or periods != sorted(set(periods)) or not row["series"]
            or len({s["label"] for s in row["series"]}) != len(row["series"])):
        raise ValueError("Missing or duplicate series or periods")
    kind = row["periodKind"]
    today = as_of.astimezone(JST).date()
    if row["dataset"] == "housing-stock" or row["id"] == "rental_vacancies":
        if (row["dataset"] != "housing-stock" or row["id"] != "rental_vacancies" or kind != "date"
                or any(not re.fullmatch(r"[0-9]{4}-10-01", period)
                       or not housing_available(int(period[:4]), area_code, as_of) for period in periods)):
            raise ValueError("Housing survey was not released by the analysis date")
    is_projection = row["dataset"] == PROJECTIONS or row["id"] == PROJECTION_TABLE
    if not is_projection and any(_period_end(kind, p, row["dataset"]) > today for p in periods):
        raise ValueError("Unexpected statistical period")
    for series in row["series"]:
        if not series["label"].strip() or len(series["values"]) != len(periods) or any(
            v is not None and (type(v) not in (int, float) or not isfinite(v)) for v in series["values"]
        ):
            raise ValueError("Invalid observations")
        if "counts" in series and (len(series["counts"]) != len(periods) or any(
            v is not None and (type(v) is not int or v < 0) for v in series["counts"]
        )):
            raise ValueError("Invalid sample sizes")
    if is_projection:
        _check_projection(row, today)


def _check_projection(row, today):
    if (row["dataset"] != PROJECTIONS or row["id"] != PROJECTION_TABLE or row["periodKind"] != "year"
            or row["unit"] != "人" or today < PROJECTION_PUBLISHED
            or row["periods"] != list(map(str, PROJECTION_YEARS))
            or [series["label"] for series in row["series"]] != list(PROJECTION_LABELS)
            or any("counts" in series for series in row["series"])):
        raise ValueError("Invalid population projection periods or series")
    base, base_twenty, forecast, forecast_twenty = (series["values"] for series in row["series"])
    if (any(value is not None for value in [*base[1:], *base_twenty[1:], forecast[0], forecast_twenty[0]])
            or any(type(total) is not int or type(twenty) is not int or not 0 <= twenty <= total
                   for total, twenty in zip([base[0], *forecast[1:]], [base_twenty[0], *forecast_twenty[1:]], strict=True))):
        raise ValueError("Population projection must distinguish census counts from estimates")


def selected_tables(ledger, code, category, places, primary_root, as_of):
    _, families = PROFILES[category]
    name = ledger.cities[code]["areaName"]
    allowed = {PLACE_KEYS[k] for k in families.split() if k in PLACE_KEYS}
    if places.keys() - allowed or not all(places.values()):
        raise ValueError("Unknown or empty geographic selector for this type of project")
    build = {
        "people": lambda: population_context(ledger, code, name),
        "daytime": lambda: daytime_context(ledger, code, name),
        "rent": lambda: paid_rent_context(ledger, code, name),
        "land": lambda: release_land_comparisons(ledger, code, places.get("landStation")),
        "towns": lambda: renter_comparisons(ledger, code, places["rentalTowns"]),
        "station": lambda: station_comparisons(ledger, places["saleStations"]),
        "sales": lambda: _districts(places["districtSales"], primary_root, code, name, as_of, ledger.used),
        "condo": lambda: supply_comparisons(ledger, code, tenure="condo"),
        "rental": lambda: supply_comparisons(ledger, code, tenure="rental"),
    }
    if "passengerStations" in places:
        build["passengers"] = lambda: passenger_comparisons(ledger, code, places["passengerStations"])
    tables, unavailable = [], []
    for key in families.split():
        if key in PLACE_KEYS and key != "land" and PLACE_KEYS[key] not in places:
            continue
        results = build[key]()
        if key in ("condo", "rental") and results:
            results += supply_intensity(ledger, code, results)
        if not results and key in LIMITS:
            unavailable.append(LIMITS[key])
        for row in results:
            if not row.get("credit"):
                row["credit"] = ledger.manifest(row["dataset"])["credit"]
            check_table(row, as_of)
            if any(r["id"] == row["id"] for r in tables):
                raise ValueError("Duplicate comparison identifier")
            tables.append(row)
    return tables, unavailable
