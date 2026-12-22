"""Primary publishing domains for scheduling and reporting, never for authorizing a URL."""

from urllib.parse import urlsplit

from observatory.catalog import FEEDS
from observatory.inputs import require
from source_registry import SOURCES


SHARED = ("mlit.go.jp", "stat.go.jp", "nta.go.jp", "city.yokohama.lg.jp", "metro.tokyo.lg.jp")


def domain(url):
    parsed = urlsplit(url)
    require(
        parsed.scheme == "https" and parsed.hostname and parsed.netloc == parsed.hostname,
        "Expected an official HTTPS URL",
    )
    host = parsed.hostname.removeprefix("www.")
    return next((d for d in SHARED if host == d or host.endswith("." + d)), host)


# These older collectors predate the feed catalogue. Their manifests are not
# available in the scheduler's scripts-only checkout. Tests compare the two.
LEGACY = {
    "e-stat.go.jp": ("family-schools", "housing-starts", "property-tax-receipts",
                     "resident-ages", "resident-registry", "retail-rent"),
    "mlit.go.jp": ("appraisal-roads", "condo-transactions", "existing-home-sales-volume",
                   "land-prices", "land-transaction-counts", "prefecture-land-price-survey",
                   "residential-condo-price-index", "station-passengers"),
    "city.osaka.lg.jp": ("osaka-sale-offers", "osaka-standard-roads"),
    "cfa.go.jp": ("family-after-school", "family-childcare", "family-medical-aid"),
    "retpc.jp": ("reins-activity", "reins-monthly"),
    "stat.go.jp": ("census-small-areas",),
    "nta.go.jp": ("nta-road-maps",),
    "opendata-east-mikawa.jp": ("shinshiro-sale-offers",),
    "soumu.go.jp": ("property-assessments",),
    "chubu-reins.or.jp": ("reins-chubu", "reins-detail-chubu", "reins-periodic-chubu"),
    "reins.or.jp": ("reins-detail-east", "reins-east", "reins-periodic-east"),
    "nishinihon-reins.or.jp": ("reins-detail-west", "reins-periodic-west", "reins-west"),
    "kinkireins.or.jp": ("reins-detail-kinki", "reins-kinki", "reins-kinki-stations", "reins-periodic-kinki"),
}
STAT_DOMAINS = {code: name for name, keys in LEGACY.items() for code in keys}
STAT_DOMAINS.update({code: domain(feed.index) for code, feed in FEEDS.items()})


# Use the file hosts declared for each adapter, not all the links in a source
# description (e.g. attribution and licence pages). The weekly census predates FEEDS.
DOWNLOAD_DOMAINS = {
    "census-small-areas": frozenset({"e-stat.go.jp"}),
    **{
        code: frozenset(domain(root) for root in feed.roots) - {STAT_DOMAINS[code]}
        for code, feed in FEEDS.items()
    },
}

# Independent of registration. Each key is the primary publisher followed by
# sorted additional file domains. A shared site is never a blanket approval.
# Adapters must still check individual HTTPS hosts and paths on every request.
RECURRING_SCOPES = {
    ("chubu-reins.or.jp",): ("reins-chubu", "reins-detail-chubu", "reins-periodic-chubu"),
    ("city.koto.lg.jp",): ("tokyo-yurakucho",),
    ("city.nagoya.jp",): ("nagoya-eia", "nagoya-planning-notices"),
    ("city.osaka.lg.jp",): (
        "osaka-childcare-guides", "osaka-city-eia", "osaka-city-planning-inspections",
        "osaka-city-retail-inspections", "osaka-city-store-trends", "osaka-nursery-attachments",
        "osaka-nursery-tables", "osaka-sale-offers", "osaka-standard-roads",
    ),
    ("city.yokohama.lg.jp",): (
        "yokohama-childcare", "yokohama-eia", "yokohama-nursery-cohort",
        "yokohama-planning-inspections",
    ),
    ("digital.go.jp",): ("address-format",),
    ("e-stat.go.jp",): (
        "business-archive-watch", "census-archive-watch", "census-prior-residence", "family-schools",
        "housing-archive-watch", "housing-starts", "migration-age-balance", "property-tax-receipts",
        "rental-stock-structure", "resident-ages", "resident-registry", "retail-rent",
    ),
    ("ipss.go.jp",): ("household-outlook", "projected-age-structure"),
    ("kinkireins.or.jp",): (
        "reins-detail-kinki", "reins-kinki", "reins-kinki-stations", "reins-periodic-kinki",
    ),
    ("metro.tokyo.lg.jp",): ("tokyo-eia", "tokyo-planning-council"),
    ("mlit.go.jp",): (
        "appraisal-roads", "condo-transactions", "district-plan-inventory",
        "existing-home-sales-volume", "land-prices", "land-transaction-counts",
        "mlit-urban-certifications", "prefecture-land-price-survey", "redevelopment-inventory",
        "residential-condo-price-index", "road-traffic-survey", "station-passengers",
    ),
    ("nishinihon-reins.or.jp",): ("reins-detail-west", "reins-periodic-west", "reins-west"),
    ("nta.go.jp",): ("nta-road-maps",),
    ("opendata-east-mikawa.jp",): ("shinshiro-sale-offers",),
    ("pref.aichi.jp",): ("aichi-eia",),
    ("pref.osaka.lg.jp",): (
        "osaka-naniwasuji", "osaka-pref-eia", "osaka-retail-filings", "osaka-retail-new-fy2026",
    ),
    ("reins.or.jp",): ("reins-detail-east", "reins-east", "reins-periodic-east"),
    ("retpc.jp",): ("reins-activity", "reins-monthly"),
    ("soumu.go.jp",): ("property-assessments",),
    ("stat.go.jp", "e-stat.go.jp"): (
        "business-table-calendar", "census-small-areas", "housing-table-calendar", "migration-origins",
        "population-table-calendar",
    ),
    ("tokyometro-newline.jp",): ("tokyo-metro-progress", "tokyo-yurakucho-progress"),
}
RECURRING_DOMAINS = frozenset(scope[0] for scope in RECURRING_SCOPES)


def pending(domains):
    held = set()
    for code, publisher in domains.items():
        scope = (publisher, *sorted(DOWNLOAD_DOMAINS.get(code, ())))
        if code not in RECURRING_SCOPES.get(scope, ()):
            held.add(code)
    return frozenset(held)


def pending_statistics():
    # A newly registered adapter without a publisher mapping is pending too.
    return pending({code: STAT_DOMAINS.get(code) for code in SOURCES})


PENDING_STATS = pending_statistics()
