#!/usr/bin/env python3
"""Rebuild and verify the retained public data offline without modifying it."""

import argparse
from dataclasses import dataclass
import filecmp
import json
import os
from pathlib import Path
from subprocess import CalledProcessError, run
import sys
from tempfile import TemporaryDirectory

from observatory.catalog import FEEDS
from insights.inputs import DATASETS as INSIGHT_INPUTS
from source_registry import FAMILY_SOURCES, REGIONAL_REINS, REINS_REPORTS, SALE_OFFERS
from table_registry import TABLES, ledger


REPO = Path(__file__).resolve().parents[1]
DATA = REPO / "data"
PUBLISHED = DATA / "published"
CENSUS = ("census-boundary-totals", "census-small-areas", "census-rental-tenure")
INSIGHTS = "regional-insights"
MONTHLY_OUTPUTS = (INSIGHTS, "family-services", "insight-comparisons")
PROJECT_REPORTS = "project-reports"
REGISTRY = "resident-registry"
LAND = "land-prices"
APPRAISAL = "appraisal-roads"
STATION = "station-passengers"
LAND_STATION = "land-station"
STATION_OUTPUTS = ("land-points", "land-station-context", STATION,
                   "station-directory", "station-land-areas")
REINS = ("reins-monthly", "reins-activity")
MARKET = (*REINS, "existing-home-sales-volume", "condo-transactions", "land-transaction-counts")
FIXED_ASSET = ("property-assessments", "osaka-standard-roads", "property-tax-receipts", "nta-road-maps")
CHECKS = (
    *FEEDS, "retail-rent", LAND, LAND_STATION, APPRAISAL, *FIXED_ASSET,
    "housing-rent", "construction-period-rent", "housing-stock", REGISTRY, "housing-starts", "resident-ages",
    "migration-by-age", *CENSUS, "census-consistency", "census-daytime",
    "population-projections", "economic-census",
    "urban-redevelopment", "urban-district-plans", "urban-district-plans-comparison",
    "residential-condo-price-index", *MARKET, *REGIONAL_REINS, *REINS_REPORTS, *SALE_OFFERS, "prefecture-land-price-survey",
    "prefecture-land-price-survey-history",
    "project-history", INSIGHTS, PROJECT_REPORTS, *FAMILY_SOURCES, "family-services", "insight-comparisons",
)
RETAINED_CHECKS = {
    **{s: ("update_observations","--source",s,"--offline") for s in FEEDS},
    **{name: ("update_family_source", "--source", name, "--offline") for name in FAMILY_SOURCES},
    "family-services": ("publish_family_services", "--verify-retained"),
    "insight-comparisons": ("publish_insight_comparisons", "--verify-retained"),
    "population-projections": ("publish_population_projections", "--verify"),
    "economic-census": ("publish_economic_census", "--verify"),
    "census-rental-tenure": ("publish_census_rental_tenure", "--verify"),
    "census-consistency": ("verify_census_consistency",),
    "project-history": ("verify_project_history",),
    INSIGHTS: ("publish_regional_insights", "--verify-retained"),
}


@dataclass(frozen=True)
class Route:
    family: str
    checks: tuple[str, ...]


ROUTES = {
    f"data/{layer}/{name}/": Route(name, (name,))
    for name in (*FEEDS, *MARKET, *REGIONAL_REINS, *REINS_REPORTS, *SALE_OFFERS, *FIXED_ASSET, APPRAISAL, "housing-rent", "housing-stock",
                 "housing-starts", "resident-ages", "census-daytime", "migration-by-age",
                 "urban-redevelopment", "residential-condo-price-index",
                 "population-projections", "economic-census")
    for layer in ("raw", "published")
}
ROUTES.update({
    f"data/{layer}/{name}/": Route(name, (name, "census-consistency"))
    for name in CENSUS for layer in ("raw", "published")
})
ROUTES.update({
    f"data/{layer}/{name}/": Route(name, (name,))
    for name in FAMILY_SOURCES for layer in ("raw", "derived")
})
ROUTES.update({
    **{f"data/published/{name}/": Route(INSIGHTS, (name,)) for name in MONTHLY_OUTPUTS},
    "data/reference/insight-comparisons/": Route(INSIGHTS, ("insight-comparisons",)),
    # Both sets of readings use the same municipal withdrawal register.
    "data/reference/regional-insights/": Route(INSIGHTS, (INSIGHTS, "insight-comparisons")),
    "data/published/project-reports/": Route(PROJECT_REPORTS, (PROJECT_REPORTS,)),
    "data/raw/rent/retail-prices/": Route("retail-rent", ("retail-rent",)),
    "data/derived/rent/retail-prices/": Route("retail-rent", ("retail-rent",)),
    "data/published/retail-rent/": Route("retail-rent", ("retail-rent",)),
    "data/raw/rent/construction-period/": Route("construction-period-rent", ("construction-period-rent",)),
    "data/published/construction-period-rent/": Route("construction-period-rent", ("construction-period-rent",)),
    "data/raw/resident-registry/": Route(REGISTRY, (
        REGISTRY, "housing-starts", "urban-redevelopment", "urban-district-plans",
        "urban-district-plans-comparison", "prefecture-land-price-survey",
    )),
    "data/published/resident-registry/": Route(REGISTRY, (REGISTRY, "housing-starts")),
    "data/raw/urban-district-plans/": Route("urban-district-plans", (
        "urban-district-plans", "urban-district-plans-comparison",
    )),
    "data/published/urban-district-plans/": Route("urban-district-plans", (
        "urban-district-plans", "urban-district-plans-comparison",
    )),
    "data/published/urban-district-plans-comparison/": Route("urban-district-plans", ("urban-district-plans-comparison",)),
    "data/raw/prefecture-land-price-survey/": Route("prefecture-land-price-survey", (
        "prefecture-land-price-survey", "prefecture-land-price-survey-history",
    )),
    "data/published/prefecture-land-price-survey/": Route("prefecture-land-price-survey", ("prefecture-land-price-survey",)),
    "data/published/prefecture-land-price-survey-history/": Route("prefecture-land-price-survey", (
        "prefecture-land-price-survey-history",
    )),
    "data/archive/L01.json": Route(LAND, (LAND, LAND_STATION, APPRAISAL)),
    "data/archive/L02.json": Route("prefecture-land-price-survey", (
        "prefecture-land-price-survey", "prefecture-land-price-survey-history",
    )),
    "data/raw/land-prices/": Route(LAND, (LAND, LAND_STATION, APPRAISAL)),
    "data/derived/land-prices/": Route(LAND, (LAND, APPRAISAL)),
    "data/reference/land-prices/": Route(LAND, (LAND,)),
    "data/published/land-prices/": Route(LAND, (LAND,)),
    "data/published/land-rollups/": Route(LAND, (LAND,)),
    "data/raw/station-passengers/": Route(STATION, (LAND_STATION,)),
    "data/raw/development-discovery/": Route("project-history", ("project-history",)),
    "data/published/project-history/": Route("project-history", ("project-history",)),
    "data/published/project-history-index/": Route("project-history", ("project-history",)),
    **{f"data/published/{name}/": Route(LAND_STATION, (LAND_STATION,)) for name in STATION_OUTPUTS},
})
# Receipts have the same consumers as the adopted raw inputs, including
# cross-dataset checks. The rent ledger covers only the construction survey.
ROUTES.update({
    ledger(source).as_posix(): ROUTES["data/raw/rent/construction-period/" if source == "rent"
                                      else f"data/raw/{source}/"]
    for source in TABLES
})


def select_checks(paths):
    families, checks = set(), set()
    for path in paths:
        route = next((route for prefix, route in ROUTES.items()
                      if path.startswith(prefix) and (prefix.endswith("/") or path == prefix)), None)
        if route is None:
            return CHECKS, f"Full rebuild because {path!r} has no verification route"
        families.add(route.family)
        checks.update(route.checks)
    # Either source may update the shared land and station publications.
    if families & {LAND, STATION}:
        families.discard(LAND_STATION)
    if len(families) != 1:
        return CHECKS, "Full rebuild because the diff does not identify a single data family"
    return tuple(check for check in CHECKS if check in checks), f"Scoped rebuild for {families.pop()}"


def git(repo, *args):
    return run(["git", *args], cwd=repo, check=True, capture_output=True).stdout


@dataclass(frozen=True)
class Plan:
    checks: tuple[str, ...]
    reason: str
    base_commit: str | None = None


def verification_plan(repo, base, head):
    if base is None:
        return Plan(CHECKS, "Full rebuild requested")
    base_commit = None
    try:
        base_commit = git(repo, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}").strip().decode("ascii")
        head_commit = git(repo, "rev-parse", "--verify", "--end-of-options", f"{head}^{{commit}}").strip().decode("ascii")
        if head_commit != git(repo, "rev-parse", "HEAD").strip().decode("ascii"):
            return Plan(CHECKS, "Full rebuild because the requested head is not checked out", base_commit)
        diff = git(repo, "diff", "--name-only", "--no-renames", "--no-ext-diff", "-z", base_commit, head_commit, "--")
        if git(repo, "status", "--porcelain=v1", "-z"):
            return Plan(CHECKS, "Full rebuild because the checkout has local changes", base_commit)
    except (CalledProcessError, OSError):
        return Plan(CHECKS, "Full rebuild because Git could not read the complete diff", base_commit)
    # Without rename detection, both locations of a move are reported as changed paths.
    checks, reason = select_checks(os.fsdecode(path) for path in diff.split(b"\0") if path)
    return Plan(checks, reason, base_commit)


def script(name, *args):
    run([sys.executable, "-B", str(REPO / "scripts" / f"{name}.py"), *map(str, args)], cwd=REPO, check=True)


def compare_output(retained, rebuilt):
    if retained.is_dir() and rebuilt.is_dir():
        expected_names = {path.name for path in retained.iterdir()}
        rebuilt_names = {path.name for path in rebuilt.iterdir()}
        if expected_names != rebuilt_names:
            missing = sorted(expected_names - rebuilt_names)
            extra = sorted(rebuilt_names - expected_names)
            raise ValueError(f"Rebuilt contents of {retained} differ. Missing {missing}, extra {extra}")
        for name in sorted(expected_names):
            compare_output(retained / name, rebuilt / name)
    elif not (retained.is_file() and rebuilt.is_file() and filecmp.cmp(retained, rebuilt, shallow=False)):
        raise ValueError(f"Rebuilt output differs from {retained}")


def verify_district_reader(current, comparison):
    """Guard the metadata contract of the current v1 district comparison reader."""
    if (comparison["districtPlansVersion"] != current["version"]
            or comparison["asOf"] != current["asOf"]):
        raise ValueError("District comparison does not reference the published survey")
    # Keep valid new facts in the source. They need a compatible reader before publication.
    if (comparison["previousEdition"]["correctedOn"] is not None
            or comparison["counts"]["currentOnlyDistrictCount"] != 0):
        raise ValueError("Update the v1 district comparison reader before publishing a corrected "
                         "earlier edition or a district present only in the new survey")


def rebuild_release(name, stage, *args):
    output = stage / name
    if name in REGIONAL_REINS:
        script("publish_regional_reins", "--source", name, "--output", output, *args)
    elif name in REINS_REPORTS:
        script("publish_reins_reports", "--source", name, "--output", output, *args)
    elif name in SALE_OFFERS:
        script("publish_sale_offers", "--source", name, "--output", output, *args)
    else:
        script(f"publish_{name.replace('-', '_')}", "--output", output, *args)
    compare_output(PUBLISHED / name, output)
    if name == "urban-district-plans-comparison":
        verify_district_reader(
            json.loads((PUBLISHED / "urban-district-plans" / "current.json").read_bytes()),
            json.loads((output / "current.json").read_bytes()),
        )


def verify_land_prices(stage):
    derived = stage / "derived-land-prices"
    script("ingest_land_prices", "--offline", "--output", derived)
    compare_output(DATA / "derived" / LAND, derived)
    manifest = json.loads((DATA / "raw" / LAND / "manifest.json").read_bytes())
    through = max(entry["year"] for entry in manifest["archives"])
    rebuild_release(LAND, stage, "--through", through)
    rebuild_release("land-rollups", stage, "--through", through)


def verify_land_station(stage):
    points, context, pilots, directory, areas = (stage / name for name in STATION_OUTPUTS)
    script("publish_land_points", "--output", points)
    script("publish_land_station_context", "--land", points, "--output", context,
           "--pilot-output", pilots, "--directory-output", directory)
    script("publish_station_land_areas", "--context", context, "--directory", directory, "--output", areas)
    for name in STATION_OUTPUTS:
        compare_output(PUBLISHED / name, stage / name)


def verify(checks, stage, *, base_commit=None):
    for name in checks:
        print(f"Verifying {name}", flush=True)
        if name == "retail-rent":
            from prepare_retail_rent_update import verify_retained_release

            verify_retained_release()
        elif name == LAND:
            verify_land_prices(stage)
        elif name == LAND_STATION:
            verify_land_station(stage)
        elif name == PROJECT_REPORTS:
            from insights.project_release import verify_release

            folder = PUBLISHED / name
            # Until the first editorial approval no public inventory exists.
            if folder.exists() or folder.is_symlink():
                verify_release(folder)
        elif name in RETAINED_CHECKS:
            uses_base = name == "project-history" or name in MONTHLY_OUTPUTS
            comparison = ("--base", base_commit) if base_commit and uses_base else ()
            script(*RETAINED_CHECKS[name], *comparison)
        elif name in REINS:
            script("publish_reins", "--source", name, "--output", stage / name)
            compare_output(PUBLISHED / name, stage / name)
        elif name == "residential-condo-price-index":
            output = stage / f"{name}.json"
            script("publish_residential_condo_price_index", "--output", output)
            compare_output(PUBLISHED / name / "current.json", output)
        elif name == "housing-starts" and (stage / REGISTRY).is_dir():
            rebuild_release(name, stage, "--registry", stage / REGISTRY)
        else:
            rebuild_release(name, stage)


def include_reading_guard(checks):
    # The source PR that would invalidate an already cited observation must
    # correct/withdraw the reading too. New months and years may proceed.
    related = {*INSIGHT_INPUTS, LAND, LAND_STATION}
    if INSIGHTS not in checks and related.intersection(checks):
        return (*checks, INSIGHTS)
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="Base Git revision for a scoped verification. Omit to verify everything.")
    parser.add_argument("--head", default="HEAD", help="Head Git revision, which must be checked out (default: HEAD).")
    parser.add_argument("--plan", action="store_true", help="Print the selected checks without running them.")
    args = parser.parse_args()
    plan = verification_plan(REPO, args.base, args.head)
    checks = include_reading_guard(plan.checks)
    print(f"{plan.reason}. Checks to run are {', '.join(checks)}.", flush=True)
    if args.plan:
        return
    try:
        with TemporaryDirectory(prefix="verify-public-data-") as folder:
            verify(checks, Path(folder), base_commit=plan.base_commit)
    except (CalledProcessError, OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
