"""Primary publishing domains for scheduling and reporting, never for authorizing a URL."""

from urllib.parse import urlsplit

from observatory.catalog import FEEDS
from observatory.inputs import require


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


# Registration and repeat access are distinct. A new publisher does not enter
# the Actions loop when a trial snapshot or an adapter is added. URL and path
# allowlists for each adapter still apply independently of this reporting key.
RECURRING_DOMAINS = frozenset({
    "chubu-reins.or.jp", "city.koto.lg.jp", "city.nagoya.jp", "city.osaka.lg.jp",
    "city.yokohama.lg.jp", "digital.go.jp", "e-stat.go.jp", "ipss.go.jp",
    "kinkireins.or.jp", "metro.tokyo.lg.jp", "mlit.go.jp", "nishinihon-reins.or.jp",
    "nta.go.jp", "opendata-east-mikawa.jp", "pref.aichi.jp", "pref.osaka.lg.jp",
    "reins.or.jp", "retpc.jp", "soumu.go.jp", "stat.go.jp", "tokyometro-newline.jp",
})


def pending(domains):
    return frozenset(code for code, publisher in domains.items() if publisher not in RECURRING_DOMAINS)


# Some indexes refer to a second host for their official files. Both must
# be eligible before the first contact, even though the inventory counts one publisher.
PENDING_STATS = pending(STAT_DOMAINS) | frozenset(
    code for code, feed in FEEDS.items()
    if any(domain(root) not in RECURRING_DOMAINS for root in feed.roots)
)
