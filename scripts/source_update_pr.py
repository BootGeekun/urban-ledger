"""Publish source data patches to a shared review branch per source."""

import argparse
from base64 import b64decode
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from time import sleep
from urllib.parse import quote, urlparse

from observatory.catalog import FEEDS
from observatory.views import EXPOSED
from annual_property_paths import permitted as annual_path
from land_sources import SERIES as LAND_SERIES
from table_sources import TABLES, table_path
from source_update_errors import ManualReview, RetryableUpdateError, UpdateError, review_message
from source_registry import (
    ANNUAL_PROPERTY, FAMILY_SOURCES, REGIONAL_REINS, REINS_REPORTS, SALE_OBSERVATION, SALE_OFFERS,
)


REINS = ("reins-monthly", "reins-activity")
VOLUME = "existing-home-sales-volume"
TRANSACTIONS = "condo-transactions"
LAND_COUNTS = "land-transaction-counts"
REGIONAL_MARKETS = (VOLUME, TRANSACTIONS)
MARKETS = (*REINS, *REGIONAL_MARKETS, LAND_COUNTS)
SOURCE_PATHS = {
    **{s: (f"data/raw/{s}/", f"data/published/{s}/") for s in FEEDS},
    **{s: (f"data/raw/{s}/", f"data/derived/{s}/") for s in FAMILY_SOURCES},
    **{source: (f"data/raw/{source}/", f"data/published/{source}/")
       for source in (*MARKETS, *ANNUAL_PROPERTY, *SALE_OFFERS, *REGIONAL_REINS, *REINS_REPORTS)},
    "resident-registry": ("data/raw/resident-registry/", "data/published/resident-registry/"),
    "resident-ages": ("data/raw/resident-ages/", "data/published/resident-ages/"),
    "residential-condo-price-index": (
        "data/raw/residential-condo-price-index/", "data/published/residential-condo-price-index/"),
    "census-small-areas": ("data/raw/census-small-areas/2025/", "data/published/census-small-areas/"),
    "station-passengers": ("data/raw/station-passengers/", "data/published/station-passengers/",
                           "data/published/land-station-context/", "data/published/station-directory/",
                           "data/published/station-land-areas/"),
    "housing-starts": ("data/raw/housing-starts/estat-table18/", "data/published/housing-starts/"),
    "land-prices": (
        "data/raw/land-prices/", "data/derived/land-prices/", "data/published/land-prices/",
        "data/published/land-rollups/", "data/published/land-points/", "data/published/land-station-context/",
        "data/published/station-land-areas/", "data/published/appraisal-roads/",
    ),
    "prefecture-land-price-survey": (
        "data/raw/prefecture-land-price-survey/", "data/published/prefecture-land-price-survey/",
        "data/published/prefecture-land-price-survey-history/",
    ),
    "retail-rent": (
        "data/raw/rent/retail-prices/", "data/derived/rent/retail-prices/",
        "data/published/retail-rent/",
    ),
}
# A pending patch can stay in review only while its inputs and outputs match its base.
# Keep the upload client and the approval code out of parser repair targets.
LAND_REVIEW_INPUTS = (
    "scripts/land_sources.py", "scripts/land_archive.py", "scripts/land_restore.py",
    "scripts/release_assets.py", "scripts/release_download.py", "scripts/land_updates.py", "scripts/land_redistribution.py",
)
SOURCE_INPUTS = {
    **dict.fromkeys(FEEDS, ("scripts/observatory/",)),
    # Helpers outside the package affect replay even though they are not repair targets.
    "osaka-city-store-trends": ("scripts/observatory/", "scripts/inspection_fields.py", "scripts/osaka_city_retail.py"),
    "osaka-nursery-attachments": ("scripts/observatory/", "scripts/family_school_pdfs.py", "scripts/family_school_sources.py"),
    **dict.fromkeys(FAMILY_SOURCES, ("data/published/resident-ages/catalog.json",)),
    "appraisal-roads": (
        *LAND_REVIEW_INPUTS, "data/raw/land-prices/manifest.json", "data/archive/L01.json", "data/archive/groups.json",
        "data/derived/land-prices/manifest.json", "data/derived/land-prices/points.csv",
    ),
    "housing-starts": (
        "data/published/resident-registry/current.json",
        "data/published/resident-registry/catalog.json",
    ),
    "land-prices": (
        *LAND_REVIEW_INPUTS, "data/archive/L01.json", "data/archive/groups.json", "docs/land-sources.md",
        "data/reference/land-prices/area-names.json", "data/raw/appraisal-roads/",
        "data/raw/station-passengers/manifest.json",
        "data/archive/tables/station-passengers.json", "scripts/station_archive.py",
        "data/published/station-directory/current.json",
        "data/published/station-directory/index.json",
    ),
    "prefecture-land-price-survey": (
        *LAND_REVIEW_INPUTS, "scripts/prepare_land_prices_update.py", "data/raw/resident-registry",
        "data/archive/L02.json", "data/archive/groups.json", "docs/land-sources.md",
    ),
    "station-passengers": ("data/published/land-points", *LAND_REVIEW_INPUTS),
}
TABLE_UPDATES = frozenset(TABLES).intersection(SOURCE_PATHS)
TABLE_REVIEW_INPUTS = (
    "scripts/table_sources.py", "scripts/table_archive.py", "scripts/table_restore.py",
    "scripts/road_archive.py", "scripts/station_archive.py",
    "scripts/table_updates.py", "scripts/table_proposal.py", "scripts/release_download.py",
    "scripts/market_download.py", "scripts/release_assets.py",
    "scripts/land_archive.py", "scripts/land_sources.py", "data/archive/groups.json",
    "docs/table-sources/",
)
for _source in TABLE_UPDATES:
    SOURCE_INPUTS[_source] = (*SOURCE_INPUTS.get(_source, ()), *TABLE_REVIEW_INPUTS,
                              f"data/archive/tables/{_source}.json")
SOURCE_INPUTS["prefecture-land-price-survey"] += (*TABLE_REVIEW_INPUTS, "data/archive/tables/resident-registry.json")

AREA_RELEASE_MODULES = ("historical_land_links", "ingest_land_prices", "publish_land_prices")
ESTAT_XLS_MODULES = (
    *AREA_RELEASE_MODULES, "check_housing_starts_update", "extract_housing_rent_2013",
    "housing_starts_source", "prepare_housing_starts_update", "publish_housing_starts",
)
REGISTRY_MODULES = (
    *ESTAT_XLS_MODULES, "check_resident_registry_update", "extract_housing_rent_2013_geographies",
    "prepare_resident_registry_update", "publish_housing_rent", "publish_resident_registry",
)
LAND_STATION_MODULES = (
    *AREA_RELEASE_MODULES, "check_land_prices_update", "prepare_land_prices_update", "publish_appraisal_roads",
    "publish_land_points", "publish_land_rollups", "publish_land_station_context",
    "publish_station_directory", "publish_station_land_areas", "publish_station_passengers",
)
MLIT_XLS_MODULES = (
    *ESTAT_XLS_MODULES, "check_urban_redevelopment_sources", "extract_housing_rent_2013_geographies",
    "publish_housing_rent", "publish_resident_registry", "publish_urban_district_plans",
    "publish_urban_district_plans_comparison", "publish_urban_redevelopment",
)
REINS_MODULES = (
    *ESTAT_XLS_MODULES, "import_reins_monthly", "reins_activity", "reins_contracts", "reins_listing",
    "publish_reins", "update_reins",
)
VOLUME_MODULES = (*MLIT_XLS_MODULES, "market_download", "market_region_files", "publish_existing_home_sales_volume",
                  "update_existing_home_sales_volume")
ANNUAL_MODULES = (
    *ESTAT_XLS_MODULES, "annual_property_paths", "update_annual_property",
    "prepare_retail_rent_update", "extract_retail_rent", "fetch_retail_rent",
)
CITY_TABLE_MODULES = (*ANNUAL_MODULES, "inspection_fields", "osaka_city_retail")
ASSESSMENT_MODULES = (*CITY_TABLE_MODULES, "extract_housing_rent_2013_geographies", "publish_housing_rent")
SALE_OFFER_MODULES = (*MLIT_XLS_MODULES, "market_download", "extract_retail_rent", "fetch_retail_rent",
                      "prepare_retail_rent_update", "update_sale_offers", "publish_sale_offers", "sale_offer_terms")
REGIONAL_REINS_MODULES = (
    *MLIT_XLS_MODULES, "chubu_reins", "collect_kinki_stations", "collect_sale_market", "extract_retail_rent",
    "fetch_retail_rent", "import_reins_monthly", "inspection_fields", "kinki_reins", "kinki_station_prices",
    "market_download", "observe_listing_prices", "osaka_city_retail", "prepare_retail_rent_update",
    "publish_regional_reins", "publish_reins", "regional_reins_pdf", "reins_activity", "reins_contracts",
    "reins_listing", "update_regional_reins",
)
REINS_REPORT_MODULES = (
    *REGIONAL_REINS_MODULES, "publish_reins_reports", "reins_report_activity", "reins_report_annual",
    "reins_report_archive", "reins_report_book_stats", "reins_report_books", "reins_report_chubu", "reins_report_kinki",
    "reins_report_market", "reins_report_pdf_year", "reins_report_sources", "reins_report_summaries",
    "reins_report_topics", "reins_report_values", "update_reins_reports",
)
FAMILY_MODULES = (
    *MLIT_XLS_MODULES, *REINS_MODULES, "market_download", "inspection_fields", "osaka_city_retail",
    "kinki_reins", "kinki_station_prices", "publish_population_projections", "family_catalog",
    "family_childcare", "family_childcare_sources", "family_childcare_xlsx", "family_school_pdfs",
    "family_school_sources", "family_school_tables", "family_schools", "update_family_source",
)
SOURCE_MODULES = {
    **dict.fromkeys(FEEDS, (*MLIT_XLS_MODULES,"publish_migration_by_age","publish_population_projections","update_observations")),
    "census-archive-watch": (*MLIT_XLS_MODULES, "collect_census_rental_tenure", "publish_census_rental_tenure",
                             "publish_census_small_areas", "check_census_small_areas_catalog",
                             "check_housing_starts_update", "update_observations"),

    **dict.fromkeys(FAMILY_SOURCES, FAMILY_MODULES),
    **dict.fromkeys(REINS_REPORTS, REINS_REPORT_MODULES),
    **dict.fromkeys(REGIONAL_REINS, REGIONAL_REINS_MODULES),
    "osaka-sale-offers": (*SALE_OFFER_MODULES, SALE_OFFERS["osaka-sale-offers"], "osaka_retail_notices"),
    "shinshiro-sale-offers": (*SALE_OFFER_MODULES, SALE_OFFERS["shinshiro-sale-offers"]),
    "property-assessments": (*ASSESSMENT_MODULES, "annual_property_assessments", "publish_property_assessments"),
    "property-tax-receipts": (*ASSESSMENT_MODULES, "annual_property_tax_receipts", "publish_property_tax_receipts"),
    "appraisal-roads": (*ANNUAL_MODULES, "annual_appraisal_roads", "fetch_appraisal_roads", "publish_appraisal_roads"),
    "osaka-standard-roads": (*CITY_TABLE_MODULES, "annual_osaka_standard_roads", "fetch_osaka_standard_roads",
                             "publish_osaka_standard_roads"),
    "nta-road-maps": (*ANNUAL_MODULES, "annual_nta_road_maps", "publish_nta_road_maps"),
    **dict.fromkeys(REINS, REINS_MODULES),
    VOLUME: VOLUME_MODULES,
    TRANSACTIONS: (*VOLUME_MODULES, "publish_residential_condo_price_index", "update_residential_condo_price_index",
                   "publish_condo_transactions", "update_condo_transactions"),
    LAND_COUNTS: (*MLIT_XLS_MODULES, "market_download", "publish_land_transaction_counts", "update_land_transaction_counts"),
    "resident-registry": REGISTRY_MODULES,
    "resident-ages": (*REGISTRY_MODULES, "check_resident_ages_update", "prepare_resident_ages_update",
                      "publish_resident_ages"),
    "residential-condo-price-index": (*MLIT_XLS_MODULES, "publish_residential_condo_price_index",
                                      "update_residential_condo_price_index"),
    "census-small-areas": (*ESTAT_XLS_MODULES, "check_census_small_areas_catalog",
                           "prepare_census_small_areas_update", "publish_census_small_areas"),
    "station-passengers": (*LAND_STATION_MODULES, "check_station_passengers_update",
                           "prepare_station_passengers_update"),
    "housing-starts": ESTAT_XLS_MODULES,
    "land-prices": LAND_STATION_MODULES,
    "prefecture-land-price-survey": (
        *MLIT_XLS_MODULES, "check_land_prices_update", "publish_land_points",
        "publish_prefecture_land_price_survey", "publish_prefecture_land_price_survey_history",
        "update_prefecture_land_price_survey",
    ),
    "retail-rent": ("check_retail_rent_update", "extract_retail_rent", "fetch_retail_rent",
                    "prepare_retail_rent_update"),
}
COMMON_REVIEW_INPUTS = (
    "scripts/table_registry.py", "scripts/table_sources.py", "scripts/land_sources.py",
    "scripts/release_calendar.py",
    ".github/workflows/update-source.yml",
    ".github/workflows/verify-public-data.yml",
    "requirements-housing-rent.txt",
    "scripts/publish_retail_rent.py",
    "scripts/source_pipeline.py",
    "scripts/source_registry.py",
    "scripts/source_update_errors.py",
    "scripts/source_update_pr.py",
    "scripts/verify_public_data.py",
)
TITLES = {
    **{s: feed.title+"を更新" for s,feed in FEEDS.items()},
    "family-childcare": "市区町村別の保育申込者・待機児童・定員計画を更新",
    "family-schools": "学校基本調査の児童・生徒・園児数を更新",
    "family-after-school": "放課後児童クラブの登録・待機児童数を更新",
    "family-medical-aid": "こども医療費助成の市区町村別要件を更新",
    "property-assessments": "全国の宅地と家屋の固定資産評価を更新",
    "property-tax-receipts": "全国の固定資産税・都市計画税の決算を更新",
    "appraisal-roads": "鑑定評価書の相続税路線価と同年の公示地価を更新",
    "osaka-standard-roads": "大阪市の固定資産税路線価と標準宅地の資料を更新",
    "nta-road-maps": "鳳周辺の国税庁路線価図の公表・改訂を確認",
    "osaka-sale-offers": "大阪市の市有物件売払価格を更新",
    "shinshiro-sale-offers": "新城市の市有地分譲価格を更新",
    "reins-monthly": "中古マンションと中古戸建ての全国・都道府県別の成約を更新",
    "reins-detail-east": "東日本レインズの月次市況と利用実績を更新",
    "reins-detail-chubu": "中部レインズの月次市況と利用実績を更新",
    "reins-detail-kinki": "近畿レインズの月次市況と利用実績を更新",
    "reins-detail-west": "西日本レインズの月次市況と利用実績を更新",
    "reins-periodic-east": "東日本レインズの季報・年報の統計を更新",
    "reins-periodic-chubu": "中部レインズの季報・年報の統計を更新",
    "reins-periodic-kinki": "近畿レインズの季報・年報の統計を更新",
    "reins-periodic-west": "西日本レインズの季報・年報の統計を更新",
    "reins-kinki": "近畿圏の中古マンション・土地の成約、新規登録、在庫を更新",
    "reins-kinki-stations": "近畿圏の駅別成約価格と平均築年数を更新",
    "reins-chubu": "中部圏の中古マンション・住宅地の成約と在庫を更新",
    "reins-east": "全国・首都圏の成約、新規登録、在庫の3か月平均を更新",
    "reins-west": "西日本の県・市別成約動向を更新",
    "reins-activity": "売買・賃貸の新規登録・成約報告・月末登録を更新",
    VOLUME: "既存住宅販売量指数の全国・地域別データを更新",
    TRANSACTIONS: "マンションの取引件数・取引面積を更新",
    LAND_COUNTS: "市区町村別の土地取引件数を更新",
    "resident-registry": "住民基本台帳の全国データを更新",
    "resident-ages": "住民基本台帳の年齢別人口を更新",
    "residential-condo-price-index": "マンション（区分所有）の住宅価格指数を更新",
    "census-small-areas": "国勢調査の町丁・字別人口と世帯数を更新",
    "station-passengers": "駅別乗降客数の公表状況を更新",
    "housing-starts": "新設共同住宅の全国着工データを更新",
    "land-prices": "地価公示の全国データを更新",
    "prefecture-land-price-survey": "都道府県地価調査の全国データを更新",
    "retail-rent": "民営家賃の全国データを更新",
}
BOT_NAME = "github-actions[bot]"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
SHA = re.compile(r"[0-9a-f]{40}")
HOUSING_STARTS_PATH = re.compile(
    r"data/(?:raw/housing-starts/estat-table18/(?:[0-9]{4}\.xls\.xz|manifest\.json|listing-observation\.json)"
    r"|published/housing-starts/(?:current\.json|areas/[0-9]{5}\.json))"
)


STATION_PATH = re.compile(
    r"data/(?:raw/station-passengers/(?:manifest\.json|source-observation\.json|S12-[0-9]{2}_GML\.zip"
    r"|revisions/[0-9]{4}/[0-9a-f]{64}/(?:manifest\.json|S12-[0-9]{2}_GML\.zip))"
    r"|published/station-passengers/(?:current\.json|areas/(?:01202|27144)\.json)"
    r"|published/land-station-context/(?:current\.json|areas/[0-9]{5}\.json)"
    r"|published/station-directory/(?:current\.json|index\.json|shards/[0-9]{4}\.json)"
    r"|published/station-land-areas/(?:current\.json|shards/[0-9]{4}\.json))"
)
STATION_SHARD = re.compile(r"data/published/(?:station-directory|station-land-areas)/shards/[0-9]{4}\.json")
STATION_LAND_PATH = re.compile(r"data/published/station-land-areas/(?:current\.json|shards/[0-9]{4}\.json)")
REGISTRY_PATH = re.compile(
    r"data/(?:raw/resident-registry/(?:manifest\.json|listing-observation\.json|juki[0-9]{4}\.xlsx?"
    r"|revisions/[0-9]{4}/[0-9a-f]{64}/(?:manifest\.json|juki[0-9]{4}\.xlsx?))"
    r"|published/resident-registry/(?:current\.json|catalog\.json|areas/[0-9]{5}\.json))"
)
AGES_PATH = re.compile(
    r"data/(?:raw/resident-ages/(?:manifest\.json|listing-observation\.json|age-[0-9]{4}\.xlsx?"
    r"|revisions/[0-9]{4}/[0-9a-f]{64}/(?:manifest\.json|age-[0-9]{4}\.xlsx?))"
    r"|published/resident-ages/(?:current\.json|catalog\.json|areas/[0-9]{5}\.json))"
)
CENSUS_SMALL_AREA_PATH = re.compile(
    r"data/(?:raw/census-small-areas/2025/(?:manifest\.json|revisions/"
    r"(?P<prefecture>0[1-9]|[1-3][0-9]|4[0-7])/[0-9a-f]{64}/2025-(?P=prefecture)\.csv)"
    r"|published/census-small-areas/(?:current\.json|areas/[0-9]{5}\.json))"
)
MARKET_MONTH = r"[0-9]{4}-(?:0[1-9]|1[0-2])"
MARKET_ARCHIVES = {
    VOLUME: re.compile(rf"volume-{MARKET_MONTH}-[0-9a-f]{{12}}\.xlsx"),
    TRANSACTIONS: re.compile(rf"transactions-{MARKET_MONTH}-[0-9a-f]{{12}}\.xlsx"),
    LAND_COUNTS: re.compile(r"workbooks/[0-9]{4}-[0-9a-f]{12}\.xls"),
}
REGIONAL_AREA = re.compile(r"areas/(?:1|2-[1-9]|[34]-[1-3])\.json")
MUNICIPAL_AREA = re.compile(r"(?:areas/[0-9]{5}|catalogs/(?:0[1-9]|[1-3][0-9]|4[0-7]))\.json")
REINS_TABLE = re.compile(rf"tables/{MARKET_MONTH}-[0-9a-f]{{12}}\.json")
REINS_SUMMARY = re.compile(rf"{MARKET_MONTH}\.json")
REINS_AREA = re.compile(r"areas/[a-z0-9-]+\.json")
RESIDENTIAL_INDEX_ARCHIVE = re.compile(
    r"data/raw/residential-condo-price-index/residential-[0-9]{4}-(?:0[1-9]|1[0-2])-[0-9a-f]{12}\.xlsx"
)
RESIDENTIAL_INDEX_METADATA = {
    "data/raw/residential-condo-price-index/manifest.json",
    "data/published/residential-condo-price-index/current.json",
}
LAND_SNAPSHOT_PATH = re.compile(r"data/published/(?:land-points|land-station-context)/(?:current\.json|areas/[0-9]{5}\.json)")
L02_METADATA = re.compile(
    r"data/(?:raw/prefecture-land-price-survey/(?:history-)?manifest\.json"
    r"|published/prefecture-land-price-survey(?:-history)?/(?:current\.json|areas/[0-9]{5}\.json))"
)


def retryable_remote_error(command, detail):
    if command == "gh":
        if re.search(r"^gh: .*\(HTTP (?:408|429|500|502|503|504)\)$", detail, re.M):
            return True
        if re.search(r"^gh: (?:API rate limit exceeded|You have exceeded a secondary rate limit)\b.*"
                     r"\(HTTP 403\)$", detail, re.M):
            return True
        return bool(re.search(r'^(?:Get|Post) "https?://[^"]+": .*'
                              r"(?:i/o timeout|TLS handshake timeout|context deadline exceeded|"
                              r"connection (?:reset by peer|refused)|temporary failure in name resolution|"
                              r"no such host|(?:unexpected )?EOF)"
                              r"(?: \(Client.Timeout exceeded while awaiting headers\))?$", detail, re.M))
    return bool(re.search(
        r"^(?:"
        r"fatal: unable to access '[^']+': (?:The requested URL returned error: (?:408|429|500|502|503|504)|"
        r"Could not resolve (?:host|proxy): .+|Failed to connect to .+|"
        r"Connection timed out.*|Operation timed out.*|"
        r"(?:Recv|Send) failure: Connection reset by peer)"
        r"|error: RPC failed; curl (?:6|7|18|28|52|55|56) .+"
        r"|error: RPC failed; HTTP (?:408|429|500|502|503|504) curl 22 .+"
        r")$", detail, re.M))


def run(*args, env=None, input=None, remote=False):
    result = subprocess.run(args, input=input, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    if result.returncode:
        detail = result.stderr.decode(errors="replace").strip()
        error_type = RetryableUpdateError if remote and retryable_remote_error(args[0], detail) else UpdateError
        raise error_type(detail or f"{args[0]} exited with status {result.returncode}")
    return result.stdout


def git(*args, env=None, input=None, remote=False):
    return run("git", *args, env=env, input=input, remote=remote)


def sha(output):
    value = output.decode().strip()
    if not SHA.fullmatch(value):
        raise UpdateError("Expected a Git commit or tree SHA")
    return value


def review_commit(base, tree, message, pending_tip=None):
    """Merge main into the pending review, preserving the PR's first-parent history."""
    # Reversing the parents can leave GitHub comparing against an older base.
    parents = ["-p", pending_tip, "-p", base] if pending_tip else ["-p", base]
    env = {**os.environ, "GIT_AUTHOR_NAME": BOT_NAME, "GIT_AUTHOR_EMAIL": BOT_EMAIL,
           "GIT_COMMITTER_NAME": BOT_NAME, "GIT_COMMITTER_EMAIL": BOT_EMAIL}
    return sha(git("commit-tree", tree, *parents, env=env, input=message.encode()))


def patch_tree(source, base, patch):
    """Apply the binary-capable patch to a disposable index rooted at base."""
    with TemporaryDirectory() as temp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(temp) / "index")}
        git("read-tree", base, env=env)
        git("apply", "--cached", "--binary", "--", str(patch.resolve()), env=env)
        tree = sha(git("write-tree", env=env))
    return tree, validate_paths(source, base, tree)


def validate_paths(source, base, tree, *, allow_receipt=False):
    raw = git("diff-tree", "--raw", "--no-abbrev", "--no-commit-id", "--no-renames", "-r", "-z", base, tree)
    if not raw:
        raise UpdateError("The data patch is empty")
    entries = iter(raw.rstrip(b"\0").split(b"\0"))
    paths = []
    originals, outputs = set(), set()
    for info, path in zip(entries, entries):
        old_mode, new_mode, _, blob, _ = info.removeprefix(b":").split()
        decoded = os.fsdecode(path)
        if source in TABLE_UPDATES and new_mode == b"100644":
            # Compare Git objects, including a binary also staged under a JSON filename.
            (originals if table_path(decoded) else outputs).add(blob)
        if source in TABLE_UPDATES and allow_receipt:
            if table_path(decoded):
                raise UpdateError(f"Raw workbooks must not enter a review branch: {decoded!r}")
            if decoded == f"data/archive/tables/{source}.json" and old_mode == new_mode == b"100644":
                paths.append(decoded)
                continue
        if source in LAND_SERIES:
            if decoded.lower().endswith(".zip"):
                raise UpdateError(f"Unexpected {LAND_SERIES[source]} update path: {decoded!r}")
            if (allow_receipt and decoded == f"data/archive/{LAND_SERIES[source]}.json"
                    and old_mode == new_mode == b"100644"):
                paths.append(decoded)
                continue
            if decoded.startswith(f"data/raw/{source}/") and (new_mode != b"100644"
                    or decoded not in {f"data/raw/{source}/manifest.json",
                                       ("data/raw/land-prices/historical/manifest.json" if source == "land-prices"
                                        else "data/raw/prefecture-land-price-survey/history-manifest.json")}):
                raise UpdateError(f"Unexpected {LAND_SERIES[source]} update path: {decoded!r}")
        if (not decoded.startswith(SOURCE_PATHS[source]) or
                {old_mode, new_mode} - {b"000000", b"100644"}):
            raise UpdateError(f"Unexpected path or file mode in the {source} update: {decoded!r}")
        if source in FEEDS:
            raw, published = SOURCE_PATHS[source]
            archive = FEEDS[source].archive and decoded.startswith(raw) and re.fullmatch(
                r"objects/[a-f0-9]{64}\.json", decoded[len(raw):])
            view = source in EXPOSED and decoded.startswith(published) and re.fullmatch(
                r"views/(?:index|0[1-9]|[1-3][0-9]|4[0-7])\.json",decoded[len(published):])
            if new_mode != b"100644" or not (view or (archive and old_mode==b"000000") or
                    decoded in (raw+"manifest.json",published+"current.json")):
                raise UpdateError(f"Unexpected observation update path: {decoded!r}")
        if source in FAMILY_SOURCES:
            raw, derived = SOURCE_PATHS[source]
            ext = "pdf" if source in ("family-medical-aid", "family-after-school") else "xlsx"
            original = decoded.startswith(raw) and re.fullmatch(rf"originals/[0-9a-f]{{64}}\.{ext}", decoded[len(raw):])
            if new_mode != b"100644" or not (
                    decoded in (raw + "manifest.json", derived + "series.json")
                    or (original and old_mode == b"000000")):
                raise UpdateError(f"Unexpected family survey path: {decoded!r}")
        if source == "housing-starts" and (new_mode == b"000000" or not HOUSING_STARTS_PATH.fullmatch(decoded)):
            raise UpdateError(f"Unexpected housing starts update path: {decoded!r}")
        if source == "station-passengers":
            can_delete = STATION_SHARD.fullmatch(decoded)
            retained = decoded.startswith("data/raw/station-passengers/revisions/")
            if (not STATION_PATH.fullmatch(decoded) or (new_mode == b"000000" and not can_delete)
                    or (retained and old_mode != b"000000")):
                raise UpdateError(f"Unexpected S12 update path: {decoded!r}")
        if source == "resident-registry" and (new_mode == b"000000" or not REGISTRY_PATH.fullmatch(decoded)):
            raise UpdateError(f"Unexpected resident registry update path: {decoded!r}")
        if source == "resident-ages":
            archive = decoded.startswith("data/raw/resident-ages/revisions/")
            if (not AGES_PATH.fullmatch(decoded) or new_mode == b"000000"
                    or (archive and old_mode != b"000000")):
                raise UpdateError(f"Unexpected resident ages update path: {decoded!r}")
        if source == "census-small-areas":
            archive = decoded.startswith("data/raw/census-small-areas/2025/revisions/")
            if (not CENSUS_SMALL_AREA_PATH.fullmatch(decoded) or new_mode == b"000000"
                    or (archive and old_mode != b"000000")):
                raise UpdateError(f"Unexpected census small-area update path: {decoded!r}")
        if source in ANNUAL_PROPERTY and (new_mode == b"000000" or not annual_path(
                source, decoded, added=old_mode == b"000000")):
            raise UpdateError(f"Unexpected annual property update path: {decoded!r}")
        if source in SALE_OFFERS:
            raw, published = SOURCE_PATHS[source]
            if (old_mode, new_mode) != (b"100644", b"100644") or decoded not in (
                    raw + "manifest.json", published + "current.json"):
                raise UpdateError(f"Unexpected sale offers update path: {decoded!r}")
        if source == "land-prices" and decoded.startswith("data/published/appraisal-roads/") and (
                old_mode != b"100644" or new_mode != b"100644"
                or not annual_path("appraisal-roads", decoded, added=False)):
            raise UpdateError(f"Unexpected appraisal correction path: {decoded!r}")
        if source in REGIONAL_REINS or source in REINS_REPORTS:
            raw, published = SOURCE_PATHS[source]
            archive = decoded.startswith(raw) and re.fullmatch(r"tables/[0-9a-f]{64}\.json", decoded[len(raw):])
            if new_mode == b"000000" or not (
                    (archive and old_mode == b"000000") or decoded in (raw + "manifest.json", published + "current.json")
                    or (source in REGIONAL_REINS and decoded.startswith(published)
                        and REINS_AREA.fullmatch(decoded[len(published):]))):
                raise UpdateError(f"Unexpected regional REINS path: {decoded!r}")
        if source in MARKETS:
            raw, published = SOURCE_PATHS[source]
            if decoded.startswith(raw):
                name = decoded.removeprefix(raw)
                archive = MARKET_ARCHIVES.get(source, REINS_TABLE)
                valid = name == "manifest.json" or (archive.fullmatch(name) and old_mode == b"000000")
            else:
                name = decoded.removeprefix(published)
                valid = (name == "current.json" or (source in REINS and REINS_AREA.fullmatch(name))
                         or (source == "reins-monthly" and REINS_SUMMARY.fullmatch(name))
                         or (source in REGIONAL_MARKETS and (name == "catalog.json" or REGIONAL_AREA.fullmatch(name)))
                         or (source == LAND_COUNTS and MUNICIPAL_AREA.fullmatch(name)))
            if new_mode == b"000000" or not valid:
                raise UpdateError(f"Unexpected market update path: {decoded!r}")
        if source == "residential-condo-price-index":
            archive = decoded not in RESIDENTIAL_INDEX_METADATA
            if new_mode == b"000000" or (archive and (
                    not RESIDENTIAL_INDEX_ARCHIVE.fullmatch(decoded) or old_mode != b"000000")):
                raise UpdateError(f"Unexpected residential index update path: {decoded!r}")
        if source == "prefecture-land-price-survey" and (new_mode == b"000000" or not L02_METADATA.fullmatch(decoded)):
            raise UpdateError(f"Unexpected L02 update path: {decoded!r}")
        if (decoded.startswith(("data/published/land-points/", "data/published/land-station-context/"))
                and not LAND_SNAPSHOT_PATH.fullmatch(decoded)):
            raise UpdateError(f"Unexpected land snapshot update path: {decoded!r}")
        if source == "land-prices" and decoded.startswith("data/published/station-land-areas/") and (
                not STATION_LAND_PATH.fullmatch(decoded)
                or (new_mode == b"000000" and not STATION_SHARD.fullmatch(decoded))):
            raise UpdateError(f"Unexpected station land areas update path: {decoded!r}")
        paths.append(decoded)
    if originals & outputs:
        raise UpdateError("A raw original was also copied into a non-archive path")
    return paths


def report(message):
    print(message)
    if target := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(target, "a", encoding="utf-8") as summary:
            summary.write(f"{message}\n")


class Review:
    def __init__(self, source, revision):
        self.source = source
        self.revision = revision
        self.digest = hashlib.sha256(revision.encode()).hexdigest()
        self.repo = os.environ["GITHUB_REPOSITORY"]
        self.base = os.environ["BASE_BRANCH"]
        self.branch = f"automation/{source}-review"
        self.ref = f"refs/heads/{self.branch}"
        self.server = os.environ.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
        self.repository = f"{self.server}/{self.repo}.git"
        self.hostname = urlparse(self.server).netloc
        git("check-ref-format", f"refs/heads/{self.base}")

    def api(self, endpoint, *fields, method="GET", paginate=False):
        args = ["gh", "api", "--hostname", self.hostname, "--method", method,
                f"repos/{self.repo}/{endpoint}"]
        if paginate:
            args.extend(("--paginate", "-f", "per_page=100"))
        for field in fields:
            args.extend(("-f", field))
        raw = run(*args, remote=True).decode()
        if not paginate:
            return json.loads(raw)
        items = []
        decoder = json.JSONDecoder()
        while raw := raw.lstrip():
            page, end = decoder.raw_decode(raw)
            items.extend(page)
            raw = raw[end:]
        return items

    def same_repo(self, pr):
        return ((pr["head"]["repo"] or {}).get("full_name", "").casefold() == self.repo.casefold())

    def open_pr(self):
        prs = self.api("pulls", "state=open", paginate=True)
        candidates = []
        for pr in prs:
            if not self.same_repo(pr):
                continue
            branch = pr["head"]["ref"]
            if branch == self.branch:
                candidates.append(pr)
            elif self.source == "retail-rent" and branch.startswith("automation/retail-rent-"):
                raise UpdateError(f"Resolve the legacy retail-rent review before publishing: {pr['html_url']}")
        if len(candidates) > 1:
            raise UpdateError(f"Multiple open pull requests use {self.branch}")
        if candidates:
            pr = candidates[0]
            if pr["base"]["ref"] != self.base:
                raise UpdateError(f"The review branch targets a different base: {pr['html_url']}")
            return pr
        return None

    def details(self, base, tree, paths):
        directory = f"data/published/{self.source}"
        index = f"{directory}/current.json"
        revision = json.dumps(self.revision)[1:-1].replace("`", r"\u0060")
        details = [f"Revision: `{revision}`"]
        changed = sum(path.startswith(f"{directory}/areas/") and path.endswith(".json")
                      for path in paths)
        areas = f"Changed area files: {changed}"
        if git("ls-tree", "--name-only", tree, "--", index):
            current = json.loads(git("show", f"{tree}:{index}"))
            through = str(current["years"][-1] if self.source in {"resident-registry", "resident-ages"} else current.get("through"))
            if re.fullmatch(r"[0-9]{4}(?:-(?:0[1-9]|1[0-2]))?", through):
                details.append(f"Published through: {through}")
            if isinstance(current.get("areas"), (dict, list)):
                areas += f" ({len(current['areas'])} total in the updated release)"
        if self.source in FEEDS:
            from observatory.quality import describe_change
            previous = json.loads(git("show", f"{base}:{index}"))
            proposal = json.loads(git("show", f"{tree}:{index}"))
            details = [details[0], *describe_change(self.source, previous, proposal)]
        elif self.source in FAMILY_SOURCES:
            series = json.loads(git("show", f"{tree}:data/derived/{self.source}/series.json"))
            details.append(f"対象地域 {len(series['areas']):,}。採用後、月次の地域解説更新で他の資料と照合して配信します。")
        elif self.source == "nta-road-maps":
            details.append("図の出典とハッシュのみ。国税庁の原図で西区役所前の道路区間、矢印、金額と借地権割合を確認し、"
                           "街模様の該当区間の表示は別途更新してください。")
        elif self.source in SALE_OFFERS:
            details.append("市が公表した物件ごとの価格です。原資料で物件と価格を照合してください。")
        elif self.source in ("residential-condo-price-index", *REGIONAL_MARKETS):
            if self.source in REGIONAL_MARKETS:
                from update_existing_home_sales_volume import compare_series
            else:
                from publish_residential_condo_price_index import compare_series
            previous = json.loads(git("show", f"{base}:{index}"))
            diff = compare_series(previous["series"], current["series"])
            details.append(f"Monthly rows added: {diff['addedRows']}; revised: {diff['revisedRows']}")
        else:
            details.append(areas)
        details.append(f"Base commit: `{base}`")
        return details

    def marker(self, message, parents, author):
        lines = message.rstrip("\n").split("\n")
        pattern = rf"Source-Update: {self.source} ([0-9a-f]{{64}}) ([0-9a-f]{{40}})(?: ([0-9a-f]{{40}}))?"
        match = re.fullmatch(pattern, lines[-1]) if lines[:2] == [TITLES[self.source], ""] else None
        if not match or author != BOT_EMAIL:
            return None
        digest, base, previous = match.groups()
        if previous:
            return (digest, base) if parents == [previous, base] and previous != base else None
        # Initial submissions and older merges put the base first.
        return (digest, base) if 1 <= len(parents) <= 2 and parents[0] == base else None

    def remote_marker(self, commit):
        info = self.api(f"git/commits/{commit}")
        return self.marker(info["message"], [parent["sha"] for parent in info["parents"]],
                           info["author"]["email"])

    def offer_history_tip(self, pr, tip):
        if pr and pr["head"]["sha"] != tip:
            raise RetryableUpdateError("The pending sale review changed while checking it")
        if tip and not pr:
            # A push can succeed before PR creation fails. Only a closed/merged PR
            # at this exact tip means the saved observations have been decided.
            closed = self.latest_closed_review()
            if closed and closed["head"]["sha"] == tip:
                return None
        return tip

    def proposed_offers(self):
        """Read only the pinned manifest. Never check out a review's code or pass tokens to a collector."""
        pr = self.open_pr()
        tip = self.offer_history_tip(pr, self.branch_tip())
        if not tip:
            return None
        if not SHA.fullmatch(tip):
            raise UpdateError("Invalid pending sale review commit")
        self.review_marker(tip)
        path = f"data/raw/{self.source}/manifest.json"
        content = self.api(f"contents/{path}", f"ref={tip}")
        if content["type"] != "file" or content["encoding"] != "base64" or content["path"] != path:
            raise UpdateError("Missing or oversized pending sale manifest")
        manifest = json.loads(b64decode(content["content"].replace("\n", ""), validate=True))
        return {"manifest": manifest, "unsubmitted": pr is None}

    def check_sale_append(self, base, pr, tip, tree):
        # A closed or replaced review between check and submission must not silently
        # revive a rejected price or drop a previously recorded price.
        tip = self.offer_history_tip(pr, tip)
        path = f"data/raw/{self.source}/manifest.json"
        accepted = json.loads(git("show", f"{base}:{path}"))["editions"]
        previous = json.loads(git("show", f"{tip}:{path}"))["editions"] if tip else accepted
        candidate = json.loads(git("show", f"{tree}:{path}"))["editions"]
        if previous[:len(accepted)] != accepted:
            raise UpdateError("The sale proposal diverges from the accepted history")
        if tip and not pr and candidate == previous and len(previous) > len(accepted):
            return  # Retry the exact observations of an unsubmitted branch.
        if candidate[:-1] != previous or len(candidate) != len(previous) + 1:
            raise UpdateError("The sale proposal must append one observation to the current review history")

    def status(self, *, unchanged=False):
        pr = self.open_pr()
        if unchanged and not pr:
            return {"pending": False, "held": False, "url": None}
        tip = pr["head"]["sha"] if pr else self.branch_tip()
        marker = self.review_marker(tip)
        if pr:
            pending = False
            if (self.source in LAND_SERIES or self.source in TABLE_UPDATES) and marker[0] != self.digest:
                return {"pending": False, "held": True, "changedDuringReview": True, "url": pr["html_url"]}
            if marker[0] == self.digest:
                base = sha(git("rev-parse", "HEAD"))
                previous_base = marker[1]
                if previous_base != base and git(
                        "cat-file", "--batch-check=%(objecttype)",
                        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
                        input=f"{previous_base}\n".encode()) != b"commit\n":
                    # The check job has a shallow, sparse checkout. Fetch only committed trees.
                    self.remote_git("fetch", "--no-tags", "--no-write-fetch-head", "--depth=1",
                                    "--filter=blob:none", self.repository, previous_base)
                pending = self.same_inputs(previous_base, base)
                self.verify_base(base)
            return {"pending": pending, "held": False, "url": pr["html_url"] if pending else None}
        url = self.held_review()
        return {"pending": False, "held": bool(url), "url": url}

    def latest_closed_review(self):
        owner = self.repo.split("/", 1)[0]
        prs = self.api("pulls", "state=closed", f"head={owner}:{self.branch}",
                       f"base={self.base}", "sort=created", "direction=desc", "per_page=1")
        return prs[0] if prs and self.same_repo(prs[0]) else None

    def held_review(self):
        pr = self.latest_closed_review()
        if pr and not pr["merged_at"]:
            marker = self.remote_marker(pr["head"]["sha"])
            if marker and marker[0] == self.digest:
                return pr["html_url"]
        return None

    def verify_base(self, base):
        ref = quote(self.base, safe="/")
        tip = self.api(f"git/ref/heads/{ref}")["object"]["sha"]
        if tip != base:
            raise RetryableUpdateError("The default branch advanced. The next check can use its current tip.")

    def branch_tip(self):
        ref = quote(self.branch, safe="/")
        matches = self.api(f"git/matching-refs/heads/{ref}")
        return next((item["object"]["sha"] for item in matches if item["ref"] == self.ref), None)

    def review_marker(self, tip):
        if tip:
            marker = self.remote_marker(tip)
            if not marker:
                raise UpdateError(f"The review branch contains edits outside the automation: {self.branch}")
            return marker
        return None

    def remote_git(self, action, *args):
        return git("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
                   "-c", "credential.interactive=false", action, *args, remote=True)

    def same_inputs(self, previous_base, base):
        if previous_base == base:
            return True
        paths = (*SOURCE_PATHS[self.source], *SOURCE_INPUTS.get(self.source, ()), *COMMON_REVIEW_INPUTS,
                 *(f"scripts/{module}.py" for module in SOURCE_MODULES[self.source]))
        return not git("diff-tree", "--name-only", "--no-commit-id", "--no-renames", "-r", "-z",
                       previous_base, base, "--", *paths)

    def commit(self, base, tree, details, tip=None):
        if tip and sha(git("merge-base", base, tip)) == tip:
            tip = None
        marker = f"Source-Update: {self.source} {self.digest} {base}"
        if tip:
            marker += f" {tip}"
        message = "\n".join((TITLES[self.source], "", *details, "", marker, ""))
        return review_commit(base, tree, message, tip)

    def create_pr(self, commit):
        change = "追加・訂正された月次行数" if self.source in ("residential-condo-price-index", VOLUME) else "変更地域数"
        summary = "公式統計の原本、集計データ、配信用JSONの更新案です。"
        comparison = "原本・加工値"
        if self.source in FEEDS:
            summary = "登録済みの出典から取得した集計・資料情報の更新案です。"
            if FEEDS[self.source].kind == "archive-check":
                summary = "採用済みの統計に関する変更です。元の統計値と別に、配布ファイルと目録の版を照合します。"
            elif FEEDS[self.source].kind == "discovery":
                summary = "事業者等の発表を候補として記録します。事業数や着工実績には加えません。"
            change = "追加・変更・掲載外の内訳"
            comparison = "公表元のリンク・照合記録・集計結果"
        body = (f"{summary}"
                f"最新版の収録期間、{change}、起点コミットは最新のコミットメッセージに記載しています。"
                "\n\n**Verify public data** を実行し、自動採用が有効な場合は対象かどうかを判定します。"
                "PRのマージ欄に **Approve workflows to run** が表示されたら選んでください。"
                "\n\n手動確認が必要な場合は、**Checks** と **Files changed** で検証結果、収録期間、"
                f"対象地域、{comparison}の差分を確認し、採用する場合はマージしてください。")
        try:
            return self.api("pulls", f"head={self.branch}", f"base={self.base}",
                            f"title={TITLES[self.source]}", f"body={body}", method="POST")
        except UpdateError as creation_error:
            # The server may have opened the PR even if the response was lost.
            try:
                pr = self.open_pr()
            except RetryableUpdateError:
                raise creation_error
            if pr and pr["head"]["sha"] == commit:
                return pr
            raise

    def await_pushed_tip(self, previous, commit, base):
        """A successful push can precede visibility in matching-refs. Never push again here."""
        for pause in (0, 1, 2, 4, 8):
            if pause:
                sleep(pause)
                self.verify_base(base)
            tip = self.branch_tip()
            if tip == commit:
                return
            # None is a possible stale read only when creating a new branch.
            if tip != previous:
                raise UpdateError("The review branch changed after publication. Run the workflow again.")
        raise RetryableUpdateError("GitHub has not updated the review branch yet.")

    def await_updated_pr(self, original, commit, base):
        """The PR API can still show the previous head just after a successful push."""
        for pause in (0, 1, 2, 4, 8):
            if pause:
                sleep(pause)
                self.verify_base(base)
            current = self.open_pr()
            if not current or current["number"] != original["number"]:
                raise UpdateError("The pull request changed after publication. Run the workflow again.")
            if pause and self.branch_tip() != commit:
                raise UpdateError("The review branch changed while waiting for the pull request.")
            if current["head"]["sha"] == commit:
                return current
            if current["head"]["sha"] != original["head"]["sha"]:
                raise UpdateError("The pull request head changed after publication.")
        raise RetryableUpdateError("GitHub has not updated the pull request head yet.")

    def publish(self, base, patch):
        if not SHA.fullmatch(base) or sha(git("rev-parse", "HEAD")) != base:
            raise UpdateError("The patch base must match the review checkout's HEAD")
        pr = self.open_pr()
        tip = self.branch_tip()
        if pr and pr["head"]["sha"] != tip:
            raise UpdateError("The review branch changed during discovery. Run the workflow again.")
        marker = self.review_marker(tip)
        if not pr and (url := self.held_review()):
            report(f"This revision's review was closed without merging: {url}")
            return

        self.verify_base(base)
        if tip:
            self.remote_git("fetch", "--no-tags", "--no-write-fetch-head", self.repository, tip)
            previous_base = marker[1]
            if sha(git("merge-base", base, previous_base)) != previous_base:
                raise UpdateError("The default branch history diverged from the review branch")
            validate_paths(self.source, previous_base, tip, allow_receipt=True)
            if pr and marker[0] == self.digest and self.same_inputs(previous_base, base):
                self.verify_base(base)
                report(f"This revision is already awaiting review: {pr['html_url']}")
                return

        tree, paths = patch_tree(self.source, base, patch)
        if self.source in LAND_SERIES and any(p.startswith(f"data/raw/{self.source}/") for p in paths):
            if pr and marker[0] != self.digest:
                raise UpdateError("Resolve the pending land review before replacing a proposal")
            from land_updates import finalize
            self.verify_base(base)
            tree = finalize(self.source, tree, git, sha)
            paths = validate_paths(self.source, base, tree, allow_receipt=True)
        if self.source in TABLE_UPDATES:
            if pr and marker[0] != self.digest:
                raise ManualReview("Resolve the pending table review before replacing an edition")
            from table_updates import finalize
            self.verify_base(base)
            tree = finalize(self.source, tree, paths, git, sha)
            paths = validate_paths(self.source, base, tree, allow_receipt=True)
        if self.source in SALE_OFFERS:
            self.check_sale_append(base, pr, tip, tree)
        details = self.details(base, tree, paths)
        commit = None
        if marker == (self.digest, base) and sha(git("rev-parse", f"{tip}^{{tree}}")) == tree:
            commit = tip

        current = self.open_pr()
        if (current and (current["number"], current["head"]["sha"])) != (
                pr and (pr["number"], pr["head"]["sha"])):
            raise UpdateError("Pull request state changed during publication. Run the workflow again.")
        self.verify_base(base)
        if commit is None:
            commit = self.commit(base, tree, details, tip)
            # The lease also covers creation. Each new commit contains the previous tip.
            self.remote_git("push", f"--force-with-lease={self.ref}:{tip or ''}",
                            self.repository, f"{commit}:{self.ref}")
        self.await_pushed_tip(tip, commit, base)
        self.verify_base(base)
        if pr:
            current = self.await_updated_pr(pr, commit, base)
            report(f"Updated the existing review pull request: {current['html_url']}")
        else:
            created = self.create_pr(commit)
            if created["head"]["sha"] != commit:
                raise UpdateError("The review branch changed while opening the pull request.")
            report(f"Opened a pull request for review: {created['html_url']}")
        report("\n" + "\n".join(f"- {detail}" for detail in details))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    proposed = subparsers.add_parser("proposed-offers")
    proposed.add_argument("--source", choices=SALE_OFFERS, required=True)
    proposed.add_argument("--observation-dir", type=Path, required=True)
    for command in ("check", "publish"):
        sub = subparsers.add_parser(command)
        sub.add_argument("--source", choices=SOURCE_PATHS, required=True)
        sub.add_argument("--revision", required=True)
        if command == "check":
            sub.add_argument("--unchanged", action="store_true", help="only check for a stale open proposal")
        if command == "publish":
            sub.add_argument("--base", required=True)
            sub.add_argument("--patch", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "proposed-offers":
            value = Review(args.source, "").proposed_offers()
            (args.observation_dir / SALE_OBSERVATION).write_text(json.dumps(value), encoding="utf-8")
            return
        review = Review(args.source, args.revision)
        if args.command == "check":
            print(json.dumps(review.status(unchanged=args.unchanged)))
        else:
            review.publish(args.base, args.patch)
    except ManualReview as error:
        parser.exit(65, f"Source update review failed: {review_message(error)}\n")
    except RetryableUpdateError as error:
        parser.exit(75, f"Source update review can be retried: {error}\n")
    except (KeyError, OSError, UpdateError, ValueError) as error:
        parser.exit(1, f"Source update review failed: {error}\n")


if __name__ == "__main__":
    main()
