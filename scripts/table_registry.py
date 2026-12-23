"""Archive membership and ledger location shared with the build planner.

Keep this import lightweight: deciding which public data to check should
not make every publisher depend on each original's acquisition code.
"""
from pathlib import Path

from land_sources import check


ESTAT = "https://www.e-stat.go.jp/terms-of-use"
MLIT = "https://www.mlit.go.jp/link.html"
MIC = "https://www.soumu.go.jp/menu_kyotsuu/policy/tyosaku.html"
IPSS = "https://www.ipss.go.jp/site-ad/link/anlink.html"
CFA = "https://www.cfa.go.jp/copyright-policy/"
PRICE = "residential-condo-price-index"
MEDICAL = "family-medical-aid"
STATIONS = "station-passengers"
ROADS = "osaka-standard-roads"


# dataset -> short title, terms, subdirectories with an adopted manifest
TABLES = {
    PRICE: ("不動産価格指数（住宅）", MLIT, ("",)),
    MEDICAL: ("こどもの医療費助成", CFA, ("",)),
    STATIONS: ("駅別乗降客数", "https://nlftp.mlit.go.jp/ksj/other/agreement_01.html", ("",)),
    ROADS: ("大阪市の固定資産税路線価・標準宅地", "https://creativecommons.org/licenses/by/4.0/deed.ja", ("",)),
    "census-boundary-totals": ("人口等基本集計", ESTAT, ("2025",)),
    "census-daytime": ("昼夜間人口", ESTAT, ("",)),
    "census-rental-tenure": ("町丁・字別住宅の所有関係", ESTAT, ("2025",)),
    "census-small-areas": ("町丁・字別人口と世帯数", ESTAT, ("2025",)),
    "housing-stock": ("住宅数", ESTAT, ("2013", "")),
    "housing-rent": ("月額家賃", ESTAT, ("2013", "2013-geographies", "")),
    "rent": ("建築時期別の畳当たり家賃", ESTAT, ("construction-period/2013", "construction-period")),
    "resident-registry": ("住民基本台帳の人口・世帯数", ESTAT, ("",)),
    "resident-ages": ("住民基本台帳の年齢別人口", ESTAT, ("",)),
    "migration-by-age": ("年齢別の人口移動", ESTAT, ("",)),
    "population-projections": ("地域別将来推計人口", IPSS, ("2023",)),
    "family-childcare": ("保育利用実績と提供体制の計画", CFA, ("",)),
    "family-schools": ("学校基本調査", ESTAT, ("",)),
    "property-assessments": ("固定資産の評価", MIC, ("",)),
    "property-tax-receipts": ("固定資産税・都市計画税の決算", ESTAT, ("",)),
    "condo-transactions": ("マンションの取引件数・面積", MLIT, ("",)),
    "existing-home-sales-volume": ("既存住宅販売量指数", MLIT, ("",)),
    "land-transaction-counts": ("土地取引件数", MLIT, ("references", "")),
    "housing-starts": ("住宅着工統計", ESTAT, ("estat-table18",)),
    "urban-district-plans": ("地区計画", MLIT, ("2024-03-31", "2025-03-31")),
    "urban-redevelopment": ("市街地再開発", MLIT, ("2024-03-31", "2025-03-31")),
    "economic-census": ("事業所数・従業者数", ESTAT, ("2021",)),
}


def ledger(source):
    check(source in TABLES, "unreviewed table source")
    return Path("data/archive/tables") / (source + ".json")
