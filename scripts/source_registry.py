"""Routing and capabilities for the maintained public statistics sources."""

from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
import re
from types import MappingProxyType

from observatory.catalog import FEEDS
from release_calendar import ANNUAL, LIVE, MONTHLY, QUARTERLY


SCRIPTS = Path(__file__).resolve().parent
XLS_REQUIREMENTS = "requirements-housing-rent.txt"
EXCEL_OBSERVATION = "residential-excel-observation.json"
SALE_OBSERVATION = "pending-sale-offers.json"
# The adapter name is a closed mapping. A source ID or plan never selects an arbitrary module.
ANNUAL_PROPERTY = MappingProxyType({
    "property-assessments": "annual_property_assessments",
    "property-tax-receipts": "annual_property_tax_receipts",
    "appraisal-roads": "annual_appraisal_roads",
    "osaka-standard-roads": "annual_osaka_standard_roads",
    "nta-road-maps": "annual_nta_road_maps",
})
FAMILY_SOURCES = MappingProxyType({
    "family-childcare": ("childcare", "childcare"),
    "family-schools": ("school", "schools"),
    "family-after-school": ("club", "afterSchool"),
    "family-medical-aid": ("medical", "medicalAid"),
})
REGIONAL_REINS = ("reins-kinki", "reins-kinki-stations", "reins-chubu", "reins-west", "reins-east")
REINS_REPORTS = (
    "reins-detail-east", "reins-detail-chubu", "reins-detail-kinki", "reins-detail-west",
    "reins-periodic-east", "reins-periodic-chubu", "reins-periodic-kinki", "reins-periodic-west",
)
SALE_OFFERS = MappingProxyType({
    "osaka-sale-offers": "osaka_sale_offers",
    "shinshiro-sale-offers": "shinshiro_sale_offers",
})


def timing_source(source):
    """Keep Actions restore prefixes disjoint, including the two Kinki series."""
    return "reins-kinki-monthly" if source == "reins-kinki" else source


def sale_offer_application_through(source):
    """Use the adapter deadline for the offer currently being observed."""
    return import_module(SALE_OFFERS[source]).END if source in SALE_OFFERS else None


@dataclass(frozen=True)
class Source:
    id: str
    check_script: str
    prepare_script: str
    check_args: tuple[str, ...] = ()
    uses_plan: bool = True
    scheduled: bool = True
    requirements: str | None = None
    observation: str | None = None
    offline: bool = False
    pass_source: bool = False
    interval_hours: int = MONTHLY


def build_registry(entries):
    sources = {}
    for source in entries:
        if not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", source.id) or source.id in sources:
            raise ValueError(f"Invalid or duplicate source ID: {source.id!r}")
        for script in (source.check_script, source.prepare_script):
            if not re.fullmatch(r"[a-z][a-z0-9_]*\.py", script):
                raise ValueError(f"Invalid source script for {source.id}: {script!r}")
        if source.check_args not in ((), ("--check",)):
            raise ValueError(f"Invalid check arguments for {source.id}")
        if source.requirements not in (None, XLS_REQUIREMENTS):
            raise ValueError(f"Invalid requirements for {source.id}")
        if source.observation not in (None, EXCEL_OBSERVATION, SALE_OBSERVATION):
            raise ValueError(f"Invalid observation file for {source.id}")
        if type(source.interval_hours) is not int or source.interval_hours <= 0:
            raise ValueError(f"Invalid check interval for {source.id}")
        sources[source.id] = source
    return MappingProxyType(sources)


SOURCES = build_registry((
    Source("retail-rent", "check_retail_rent_update.py", "prepare_retail_rent_update.py",
           uses_plan=False, offline=True),
    Source("land-prices", "check_land_prices_update.py", "prepare_land_prices_update.py", interval_hours=ANNUAL),
    Source("housing-starts", "check_housing_starts_update.py", "prepare_housing_starts_update.py",
           requirements=XLS_REQUIREMENTS, interval_hours=ANNUAL),
    Source("station-passengers", "check_station_passengers_update.py", "prepare_station_passengers_update.py", interval_hours=ANNUAL),
    Source("resident-registry", "check_resident_registry_update.py", "prepare_resident_registry_update.py",
           requirements=XLS_REQUIREMENTS, interval_hours=ANNUAL),
    Source("resident-ages", "check_resident_ages_update.py", "prepare_resident_ages_update.py",
           requirements=XLS_REQUIREMENTS, interval_hours=ANNUAL),
    Source("residential-condo-price-index", "update_residential_condo_price_index.py",
           "update_residential_condo_price_index.py", check_args=("--check",), observation=EXCEL_OBSERVATION),
    Source("prefecture-land-price-survey", "update_prefecture_land_price_survey.py",
           "update_prefecture_land_price_survey.py", check_args=("--check",), requirements=XLS_REQUIREMENTS, interval_hours=ANNUAL),
    Source("reins-monthly", "update_reins.py", "update_reins.py", check_args=("--check",), pass_source=True),
    Source("reins-activity", "update_reins.py", "update_reins.py", check_args=("--check",), pass_source=True),
    Source("existing-home-sales-volume", "update_existing_home_sales_volume.py",
           "update_existing_home_sales_volume.py", check_args=("--check",), offline=True),
    Source("condo-transactions", "update_condo_transactions.py",
           "update_condo_transactions.py", check_args=("--check",), offline=True),
    Source("land-transaction-counts", "update_land_transaction_counts.py",
           "update_land_transaction_counts.py", check_args=("--check",), requirements=XLS_REQUIREMENTS, offline=True),
    *(Source(name, "update_annual_property.py", "update_annual_property.py", check_args=("--check",),
             offline=True, pass_source=True, interval_hours=ANNUAL) for name in ANNUAL_PROPERTY),
    *(Source(name, "update_sale_offers.py", "update_sale_offers.py", check_args=("--check",),
             observation=SALE_OBSERVATION, offline=True, pass_source=True, interval_hours=LIVE) for name in SALE_OFFERS),
    *(Source(name, "update_regional_reins.py", "update_regional_reins.py", check_args=("--check",),
             offline=True, pass_source=True, interval_hours=ANNUAL if name == "reins-kinki-stations" else MONTHLY,
             requirements=XLS_REQUIREMENTS if name == "reins-kinki-stations" else None) for name in REGIONAL_REINS),
    *(Source(name, "update_reins_reports.py", "update_reins_reports.py", check_args=("--check",),
             offline=True, pass_source=True, interval_hours=QUARTERLY if name.startswith("reins-periodic-") else MONTHLY,
             requirements=XLS_REQUIREMENTS if name in ("reins-periodic-east", "reins-periodic-kinki") else None)
      for name in REINS_REPORTS),
    *(Source(name, "update_family_source.py", "update_family_source.py", check_args=("--check",),
             offline=True, pass_source=True, interval_hours=ANNUAL) for name in FAMILY_SOURCES),
    *(Source(code, "update_observations.py", "update_observations.py", check_args=("--check",),
             requirements=XLS_REQUIREMENTS if feed.uses_legacy_xls else None,
             offline=True, pass_source=True, interval_hours=feed.hours) for code,feed in FEEDS.items()),
    Source("census-small-areas", "prepare_census_small_areas_update.py", "prepare_census_small_areas_update.py",
           check_args=("--check",), scheduled=False),
))

SCHEDULED_SOURCE_IDS = tuple(source.id for source in SOURCES.values() if source.scheduled)
# Weekly sources retain their own normal trigger. Only an active failed
# request may join a retry batch on the common timer.
RETRY_ONLY_IDS = tuple(source.id for source in SOURCES.values() if not source.scheduled)
