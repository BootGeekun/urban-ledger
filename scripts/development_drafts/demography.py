"""Read-only municipal context for a project, from the adopted January 1 series."""

from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

from insights.demography import REGISTRY, _annual, _registry, _signed, _year_row
from insights.inputs import CODE, Ledger, regions
from insights.model import Analysis
from project_history_index import DIGEST


ESTAT = "https://www.e-stat.go.jp/stat-search/"


def _sources(manifest, year):
    """Retain the workbook pins as citations, separate from the local figures."""
    sources = {}
    for y in (year - 1, year):
        row = _year_row(manifest["yearlyVerification"], y)
        url, table, pin = row["source"], row.get("statisticalTableId"), row.get("archiveSha256")
        query = parse_qs(urlsplit(url).query)
        if (not isinstance(table, str) or not re.fullmatch(r"[0-9]{12}", table)
                or not url.startswith(f"{ESTAT}files?") or query.get("stat_infid") != [table]
                or query.get("year") not in (None, [f"{y}0"])
                or row.get("archiveSource") != f"{ESTAT}file-download?statInfId={table}&fileKind=0"
                or not isinstance(pin, str) or not DIGEST.fullmatch(pin) or row.get("movementYear") != y - 1):
            return None
        sources[f"総務省 住民基本台帳{y}年"] = {"url": url, "sha256": pin}
    if len({ref["sha256"] for ref in sources.values()}) == 2:
        return sources


def _stock(values, unit):
    return f"{values['before']:,}{unit}から{values['after']:,}{unit}（{_signed(values['delta'])}{unit}）"


def inspect_area(root: Path, area_code: str) -> dict | None:
    """Use only the exact active city, town, village or ward and the latest two years.

    A missing comparison returns None. Integrity failures from Ledger propagate.
    No release-wide version, prior local history or retrieval time enters the result.
    """
    if not isinstance(area_code, str) or not CODE.fullmatch(area_code):
        return None
    ledger = Ledger(Path(root) / "data/published")
    area = regions(ledger, include_towns=True).get(area_code)
    if not area:
        return None
    manifest = ledger.manifest(REGISTRY)
    if manifest.get("units") != {"population": "人", "households": "世帯"}:
        raise ValueError("Unexpected resident registry units")
    # Reuse the regional report's same-scope, stock/flow and missing-value checks.
    analysis = Analysis(area, ledger)
    annual = _annual(ledger.area(REGISTRY, area_code), area_code)
    _registry(analysis, annual, manifest)
    facts = analysis.facts
    if not {"population", "households"} <= facts.keys():
        return None
    year = area["lastYear"]
    sources = _sources(manifest, year)
    weighted = sum(int(d) * w for d, w in zip(area_code, (6, 5, 4, 3, 2)))
    authority = area_code + str((11 - weighted % 11) % 10)
    if not sources or any(_year_row(annual, y)["authorityCode"] != authority for y in (year - 1, year)):
        return None
    name = area["prefectureName"] + area["areaName"]
    stocks = {key: {k: facts[key]["values"][k] for k in ("before", "after", "delta")}
              for key in ("population", "households")}
    text = (
        f"{name}全体の住民基本台帳では、{year - 1}年1月1日から{year}年1月1日にかけて、"
        f"人口は{_stock(stocks['population'], '人')}、世帯数は{_stock(stocks['households'], '世帯')}でした。"
    )
    movement = None
    if "movement" in facts:
        values = facts["movement"]["values"]
        movement = {"year": year - 1, **{k: values[k] for k in ("naturalChange", "socialChange", "netMigration")}}
        text += (
            f"{year - 1}年の自然増減は{_signed(values['naturalChange'])}人、社会増減は{_signed(values['socialChange'])}人"
            f"（転入と転出の差{_signed(values['netMigration'])}人、その他の記載・消除の差{_signed(values['otherChange'])}人）です。"
        )
    text += "この統計から事業地周辺の人通りや計画の効果は分かりません。"
    return {"areaCode": area_code, "area": name, "period": facts["population"]["period"],
            **stocks, "movement": movement, "text": text, "sources": sources}
