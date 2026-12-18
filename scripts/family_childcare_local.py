"""Attach reviewed local observations only to the corresponding April survey."""

from pathlib import Path

from insights.inputs import read_checked


DIRECTORY = Path("data/reference/family-services")
# Manually reviewed facts, not a mirror of a municipality's documents. The URL
# and checksum of the original report are kept separately in its attribution.
REPORTS = {
    ("13112", 2026): "0c5cb0ff895f73c763ba0add4ee689137e60ba03d3073abc91120124bb819759",
}


def attach_local_childcare(root, geo):
    for (code, year), expected in REPORTS.items():
        area = geo[code]
        annual = area["childcare"]["annual"]
        as_of = f"{year}-04-01"
        if annual[-1]["asOf"] != as_of:
            continue
        reference = read_checked(root / DIRECTORY / f"childcare-{code}-{year}.json", expected)
        attribution, report = reference["attribution"], reference["report"]
        ids = [report[key] for key in ("sourceId", "aprilSelectionSourceId", "monthlySelectionSourceId")]
        if (reference["areaCode"] != code or attribution["publisher"] != area["areaName"]
                or ids[0] != f"local-childcare-{code}-{year}" or report["asOf"] != as_of
                or len(set(ids)) != 3 or ids != [source["id"] for source in reference["sources"]]
                or [row["month"] for row in report["monthlySelection"]] != [f"{year}-05", f"{year}-10"]
                or [row["year"] for row in report["annual"]] != [year - 1, year]):
            raise ValueError(f"Wrong local childcare report for {code} in {year}")

        # A revision to the national survey should not prevent other areas
        # from updating. Omit the local context if its totals no longer match.
        national = {row["year"]: row["byAge"]["1"]["waiting"] for row in annual}
        if any(sum(d["waiting"] for d in row["oneYearWaitingByDistrict"]) != national.get(row["year"])
               for row in report["annual"]):
            continue
        # Keep municipal attribution local. Older consumers only accept CFA
        # and e-Stat links in the nationwide release's shared source list.
        sources = [{**attribution, **entry} for entry in reference["sources"]]
        area["localChildcare"] = {**report, "sources": sources}
