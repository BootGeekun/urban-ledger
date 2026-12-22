"""Read a reviewer's explicit station or municipal comparison from local releases."""

from datetime import date, datetime, time
from pathlib import Path
import re

from insights.inputs import CODE
from insights.project_context import MIGRATION, ProjectLedger
from insights.project_local_context import _migration_source, add_context_tables
from insights.project_passengers import CONTEXT, DATASET as DIRECTORY, STATION_CODE, passenger_comparisons
from insights.project_tables import JST, check_table


STATION = "station_passengers"
IDENTITY = ("stationCode", "station", "operator", "line")


def _selection(signal):
    if not isinstance(signal, dict) or signal.get("kind") not in (STATION, "daytime", "domestic_migration"):
        raise ValueError("Choose a reviewed demand indicator")
    fields = IDENTITY if signal["kind"] == STATION else ()
    if (signal.keys() - {"asOf"} != {"kind", *fields}
            or any(not isinstance(v, str) or not v.isprintable() or not v.strip() or v != v.strip()
                   for v in signal.values())
            or fields and not STATION_CODE.fullmatch(signal["stationCode"])):
        raise ValueError("Invalid demand indicator selection")
    day = date.fromisoformat(signal["asOf"]) if "asOf" in signal else datetime.now(JST).date()
    if "asOf" in signal and signal["asOf"] != day.isoformat():
        raise ValueError("Use a Japanese date in YYYY-MM-DD")
    return {k: signal[k] for k in fields}, datetime.combine(day, time.min, JST)


def _station(ledger, code, identity, as_of):
    # S12's release date belongs to the archive, not to an individual fiscal year.
    release = ledger.manifest("station-passengers")
    directory, context = ledger.manifest(DIRECTORY), ledger.manifest(CONTEXT)
    if any(manifest[key] != release[key] for manifest in (directory, context)
           for key in ("source", "archiveSource", "archiveSha256", "through", "years", "unit")):
        raise ValueError("Station releases disagree")
    if max(date.fromisoformat(release["releasedOn"]), date.fromisoformat(context["landAsOf"])) > as_of.date():
        return None
    tables = passenger_comparisons(ledger, code, [identity])
    if not tables:
        return None
    # passenger_comparisons validates the code, name, operator and local/directory
    # agreement. Also bind the actual line to the one chosen by the reviewer.
    local = ledger.area(CONTEXT, code)
    station = identity["stationCode"]
    if local["profiles"][station]["line"] != identity["line"]:
        return None
    distances = [candidate["straightLineDistanceM"] for point in local["points"].values()
                 for candidate in point["candidates"] if candidate["stationCode"] == station]
    if not distances or any(type(d) is not int or not 0 <= d <= context["radiusM"] for d in distances):
        raise ValueError("Station lacks a valid local reference point")
    table, = tables
    check_table(table, as_of, code)
    table["sourcePins"] = {"S12": {"url": release["archiveSource"], "sha256": release["archiveSha256"]}}
    table["caution"] += "標準地からの距離は事業地からの距離とは異なります。駅の乗降から個別の出入口の混雑や事業地の通行量は分かりません。"
    return table


def _municipal(ledger, code, kind, as_of):
    tables = []
    add_context_tables(ledger, code, [kind], tables, [], as_of)
    if not tables:
        return None
    table, = tables
    dataset = table["dataset"]
    releases = {str(r["year"]): r for r in ledger.manifest(dataset)["yearlyVerification"]}
    pins = {}
    for i, year in enumerate(table["periods"]):
        if all(row["values"][i] is None for row in table["series"]):
            continue
        source = releases[year]
        if dataset == MIGRATION:
            source = _migration_source(source, code)
        table_id, pin = source.get("statisticalTableId"), source.get("archiveSha256")
        if (not isinstance(table_id, str) or not re.fullmatch("[0-9]{12}", table_id)
                or source["source"] != f"https://www.e-stat.go.jp/stat-search/files?stat_infid={table_id}"
                or not isinstance(pin, str) or not re.fullmatch("[a-f0-9]{64}", pin)):
            raise ValueError("Invalid annual statistical source")
        pins[year] = {"url": source["source"], "sha256": pin}
    if ([ref["url"] for ref in pins.values()] != table["sources"]
            or len({ref["sha256"] for ref in pins.values()}) != len(pins)):
        raise ValueError("Annual statistical sources disagree")
    table["sourcePins"] = pins
    if dataset == MIGRATION:
        table["caution"] += "住民基本台帳の社会増減とは集計範囲が異なります。移動の理由や就業先は分かりません。"
    return table


def _change(table):
    """Use the two terminal periods together, never bridge a gap or backfill a missing value."""
    periods = table["periods"]
    interval = 5 if table["id"] == "daytime" else 1
    if len(periods) < 2 or int(periods[-1]) - int(periods[-2]) != interval:
        return None
    deltas = []
    for series in table["series"]:
        before, after = series["values"][-2:]
        if before is None or after is None:
            return None
        deltas.append(after - before)
    return {"from": periods[-2], "to": periods[-1], "delta": deltas}


def inspect_signal(root: Path, area_code: str, signal: dict) -> dict | None:
    """Inspect one named series without inferring a station or substituting a parent area.

    kind is station_passengers (requires all IDENTITY fields), domestic_migration
    or daytime. Optional asOf limits release dates, not an archive reconstruction.
    change.delta follows series order. Missing matches return None. Bad releases
    and invalid selectors fail visibly. Versions describe provenance, not billing.
    """
    identity, as_of = _selection(signal)
    if not isinstance(area_code, str) or not CODE.fullmatch(area_code):
        return None
    ledger = ProjectLedger(Path(root) / "data/published")
    area = ledger.cities.get(area_code)
    if not area:
        return None
    kind = signal["kind"]
    table = (_station(ledger, area_code, identity, as_of) if kind == STATION
             else _municipal(ledger, area_code, kind, as_of))
    if table is None:
        return None
    versions = {key: item["version"] for key, item in ledger.used.items()}
    return {
        **table, "kind": kind, **identity, "areaCode": area_code, "areaName": area["areaName"],
        "area": area["prefectureName"] + area["areaName"], "change": _change(table),
        "version": versions[table["dataset"]], "versions": versions,
    }
