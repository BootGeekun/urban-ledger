"""Group project collectors by publisher domain without changing their stored IDs.

The domain is a reporting key, never permission to fetch links from a subdomain.
Collector IDs remain the unit of scheduling, history, retries and review.
"""

from dataclasses import dataclass
from types import MappingProxyType
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Collector:
    id: str
    phase: int  # Stagger the first check when no timing record exists.
    history: bool = False


@dataclass(frozen=True)
class ProjectSource:
    name: str
    targets: tuple[Collector, ...]

    @property
    def collectors(self):
        return tuple(target.id for target in self.targets)


# Use explicit administrative boundaries. In particular, lg.jp is shared by
# unrelated governments, and the Tokyo bureaus use separate web hosts.
PROJECT_SOURCES = MappingProxyType({
    "city.osaka.lg.jp": ProjectSource("大阪市", (
        Collector("osaka-city-eia", 1),
        Collector("osaka-city-planning-inspections", 0),
        Collector("osaka-city-retail-inspections", 7, history=True),
    )),
    "pref.osaka.lg.jp": ProjectSource("大阪府", (
        Collector("osaka-naniwasuji", 4, history=True),
        Collector("osaka-pref-eia", 0),
        Collector("osaka-retail-new-fy2026", 3, history=True),
    )),
    "city.nagoya.jp": ProjectSource("名古屋市", (
        Collector("nagoya-eia", 1),
        Collector("nagoya-planning-notices", 2),
    )),
    "pref.aichi.jp": ProjectSource("愛知県", (Collector("aichi-eia", 2),)),
    "metro.tokyo.lg.jp": ProjectSource("東京都", (
        Collector("tokyo-eia", 5),
        Collector("tokyo-planning-council", 4),
    )),
    "city.yokohama.lg.jp": ProjectSource("横浜市", (
        Collector("yokohama-eia", 6),
        Collector("yokohama-planning-inspections", 7),
    )),
    "city.koto.lg.jp": ProjectSource("江東区", (Collector("tokyo-yurakucho", 5, history=True),)),
    "tokyometro-newline.jp": ProjectSource("東京メトロ", (Collector("tokyo-yurakucho-progress", 6, history=True),)),
    "city.tokyo-nakano.lg.jp": ProjectSource("中野区", (Collector("nakano-north-experts", 8),)),
    "city.fukuoka.lg.jp": ProjectSource("福岡市", (Collector("fukuoka-jr-kaizuka", 9),)),
    "kr-railway.co.jp": ProjectSource("関西高速鉄道", (Collector("kr-nakanoshima", 8),)),
    "hakozaki-block.jp": ProjectSource("HAKOZAKI BLOCK", (Collector("hakozaki-block", 9),)),
    "mlit.go.jp": ProjectSource("国土交通省", (Collector("mlit-urban-certifications", 3),)),
})


def collector_domains(sources):
    domains = {}
    for domain, source in sources.items():
        for collector in source.collectors:
            if collector in domains:
                raise ValueError(f"Duplicate project collector: {collector}")
            domains[collector] = domain
    return MappingProxyType(domains)


COLLECTOR_DOMAINS = collector_domains(PROJECT_SOURCES)


def verify_collector_urls(specs):
    """Check the current adapters only. Historical entries may have former URLs."""
    if specs.keys() != COLLECTOR_DOMAINS.keys():
        raise ValueError("Project collectors differ from the registered sources")
    for collector, spec in specs.items():
        domain = COLLECTOR_DOMAINS[collector]
        host = urlsplit(spec["url"]).hostname or ""
        if host != domain and not host.endswith("." + domain):
            raise ValueError(f"Unexpected source domain for {collector}, expected {domain}")
