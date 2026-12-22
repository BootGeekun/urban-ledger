"""Offline reconciliation of earlier manual series with the latest independent observations."""

import json
import re
from .inputs import require
from .retained import BOOKS, CENSUS, HOUSING, HOUSING_TABLES, BUSINESS, TENURE, workbook_url

LINKS = {
    "migration-by-age": "migration-age-balance",
    "population-projections": "projected-age-structure",
    "urban-district-plans": "district-plan-inventory",
    "urban-redevelopment": "redevelopment-inventory",
    "census-daytime": CENSUS,
    "census-boundary-totals": CENSUS,
    TENURE: CENSUS,
    "economic-census": BUSINESS,
    "housing-rent": HOUSING,
    "housing-stock": HOUSING,
    "construction-period-rent": HOUSING,
}


def adopted(root, dataset):
    folder = "rent/construction-period" if dataset == "construction-period-rent" else dataset
    base = root / "data/raw" / folder
    manifest = base / "manifest.json"
    if not manifest.exists():
        periods = sorted(
            p
            for p in base.iterdir()
            if p.is_dir() and re.fullmatch(r"20[0-9]{2}(-[0-9]{2}-[0-9]{2})?", p.name)
        )
        require(periods, "Missing approved year")
        manifest = periods[-1] / "manifest.json"
    data = json.loads(manifest.read_bytes())
    require(data.get("dataset", dataset) == dataset, "Unexpected retained series")
    return data


def inventory(data, code):
    if code == "population-projections":
        books = data["sourceFiles"]
        require(
            set(books) == {"national", "hamamatsu"} and len({r["url"] for r in books.values()}) == 2,
            "Incomplete approved projection workbook set",
        )
        return str(data["releaseYear"]), {
            r["url"]: (r["sha256"], r["bytes"]) for r in books.values()
        }
    if code == TENURE:
        rows = data["archives"]
        require(
            len(rows) == 47
            and {r["prefecture_code"] for r in rows} == {f"{n:02}" for n in range(1, 48)}
            and all(len({r[k] for r in rows}) == 47 for k in ("statistical_table_id", "catalog_file_id")),
            "Incomplete approved rental catalogue",
        )
        return data["reference_date"], {
            r["prefecture_code"]: (
                r["statistical_table_id"],
                r["catalog_file_id"],
                r["catalog_release_or_updated_date"],
                r["catalog_release_count"],
            )
            for r in rows
        }
    rows = data.get("sources") or data.get("archives") or [data]
    label = data.get("asOf", data.get("referenceDate", ""))
    if code == "economic-census":
        require(
            len(rows) == 3
            and {r["tableNumber"] for r in rows} == {"1-1", "9-1A", "9-1B"}
            and {r["statisticalTableId"] for r in rows} == BOOKS[BUSINESS].keys()
            and all(r["archiveSource"] == workbook_url(r["statisticalTableId"]) for r in rows),
            "Incomplete approved Economic Census table set",
        )
    if code == "census-boundary-totals":
        label = data["boundaryAsOf"]
    if "year" in rows[0]:
        year = max(r["year"] for r in rows)
        rows = [r for r in rows if r["year"] == year]
        label = str(year)
    if LINKS.get(code) == HOUSING:
        # A newly adopted workbook can await review. A known ID cannot cover a different table/year.
        key = rows[0].get("statInfId")
        require(
            len(rows) == 1
            and isinstance(key, str)
            and re.fullmatch(r"[0-9]{12}", key)
            and rows[0]["archiveSource"] == workbook_url(key)
            and (key not in HOUSING_TABLES or HOUSING_TABLES[key] == (code, label, rows[0].get("tableNumber"))),
            "Unexpected adopted housing table",
        )
    require(
        label and len({r["archiveSource"] for r in rows}) == len(rows),
        "Unexpected adopted archive identity",
    )
    return label, {r["archiveSource"]: (r["archiveSha256"], r["archiveBytes"]) for r in rows}


def compare(expected, seen):
    require(expected, "Missing adopted identities")
    common = expected.keys() & seen.keys()
    same = sum(expected[k] == seen[k] for k in common)
    return {
        "expected": len(expected),
        "matched": same,
        "revised": len(common) - same,
        "unmatched": len(expected) - len(common),
        "state": "matches" if same == len(expected) else "review",
    }


def reconcile(root):
    from .editions import verify

    observations = {}
    for code, source in LINKS.items():
        if source not in observations:
            state = verify(root, source)
            observations[source] = {
                i["url"]: (i["sha256"], i["bytes"]) for i in state["history"][state["current"]]["inputs"]
            }
        period, expected = inventory(adopted(root, code), code)
        basis = "ファイルと取得元"
        seen = observations[source]
        if code == TENURE:
            basis = "掲載版と表ID"
            current = json.loads((root / "data/published" / source / "current.json").read_bytes())
            seen = {
                r["area"][:2]: (r["table"], r["file"], r["released"], r["edition"])
                for r in current["rows"]
                if r["key"] == TENURE
            }
        yield dict(dataset=code, source=source, period=period, basis=basis, **compare(expected, seen))
