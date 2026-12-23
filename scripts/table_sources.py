"""Map the adopted statistical tables to their original files, without opening the workbooks.

An observation of a link (e.g. census-archive-watch) does not select a version.
Only a dataset's own manifest may do so. Periods come from the table, not the date
of retrieval. Supported series and download origins are deliberately finite.
"""
from __future__ import annotations

from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

from land_sources import check


ESTAT = "https://www.e-stat.go.jp/terms-of-use"
MLIT = "https://www.mlit.go.jp/link.html"
MIC = "https://www.soumu.go.jp/menu_kyotsuu/policy/tyosaku.html"
IPSS = "https://www.ipss.go.jp/site-ad/link/anlink.html"
CFA = "https://www.cfa.go.jp/copyright-policy/"
# dataset -> short title, terms, subdirectories with an adopted manifest
TABLES = {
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

ORIGINS = {
    ESTAT: r"www\.e-stat\.go\.jp/stat-search/file-download\?statInfId=[0-9]{12}&fileKind=[01]",
    MLIT: r"www\.mlit\.go\.jp/(?:common|(?:report/press|totikensangyo|toshi/tosiko)/content)/[0-9]+\.xlsx?",
    MIC: r"www\.soumu\.go\.jp/main_content/[0-9]+\.xlsx",
    IPSS: r"www\.ipss\.go\.jp/pp-shicyoson/j/shicyoson23/3kekka/(?:suikei_kekka|sankou1)\.xlsx",
    CFA: (r"www\.cfa\.go\.jp/assets/contents/node/basic_page/field_ref_resources/"
          r"[0-9a-f-]{36}/[0-9a-f]{8}/[a-zA-Z0-9_%.-]+\.xlsx"),
}
EXTENSIONS = (".xls", ".xlsx", ".csv", ".csv.gz", ".xls.xz")
RAW = Path("data/raw")
# Their revision identifies a listing, not a hash of the proposed bytes.
CATALOGUE_ONLY = frozenset({"resident-registry", "resident-ages", "housing-starts",
                            "census-small-areas", "family-schools"})


def ledger(source):
    check(source in TABLES, "unreviewed table source")
    return Path("data/archive/tables") / (source + ".json")


def valid_origin(source, url):
    return bool(re.fullmatch("https://" + ORIGINS[TABLES[source][1]], url))


def table_path(path):
    parts = Path(path).parts
    return (len(parts) >= 4 and parts[:2] == RAW.parts and parts[2] in TABLES
            and (parts[2] != "rent" or parts[3] == "construction-period")
            and str(path).lower().endswith(EXTENSIONS))


def field(row, *names):
    """Different publishers use different schemas. An alias must not shadow the real field."""
    values = [row[name] for name in names if name in row]
    check(len(values) <= 1, "ambiguous source metadata")
    return values[0] if values else None


def family_entries(source, doc):
    listing = doc["discovery"]
    slots = {}
    if source == "family-childcare":
        for year, item in listing["actual"].items():
            slots[item["url"]] = (year, "利用実績", None)
        for year, item in listing["plans"].items():
            for area, url in item["workbooks"].items():
                slots[url] = (year, "計画・" + area, None)
    else:
        for item in listing["releases"]:
            slots[item["url"]] = (item["year"], item["key"], item["table"] + ".xlsx")
    dates = {r["url"]: r["publishedOrUpdated"] for r in listing.get("releases", [])}
    for item in doc["originals"]:
        check(item.keys() == {"url", "path", "sha256", "bytes"}
              and item["path"] == f"originals/{item['sha256']}.xlsx", "unexpected family workbook fields")
        if item["url"] in dates:
            item = dict(item, publishedOrUpdated=dates[item["url"]])
        period, part, name = slots[item["url"]]
        yield item, period, part, name


def entries(source, folder, doc):
    """Manifest row, reference period, logical part within the survey, optional display filename."""
    if source in ("family-childcare", "family-schools"):
        yield from family_entries(source, doc)
    elif source in ("urban-district-plans", "urban-redevelopment", "census-boundary-totals"):
        yield doc, field(doc, "asOf", "boundaryAsOf")[:4], "", None
    elif source in ("census-rental-tenure", "census-small-areas"):
        for item in doc["archives"]:
            yield item, doc["reference_date"][:4], item["prefecture_code"], None
    elif source == "population-projections":
        for key, item in doc["sourceFiles"].items():
            yield item, doc["releaseYear"], key, None
    elif source in ("resident-registry", "resident-ages", "housing-starts"):
        for item in doc["files"]:
            period = item["year"] if source == "housing-starts" else item["reference_date"][:4]
            yield item, period, "", None
    elif source in ("condo-transactions", "existing-home-sales-volume"):
        for item in [*doc["history"], doc]:
            yield item, item["through"], "", None
    elif source == "land-transaction-counts":
        if folder:
            for item in doc["sources"]:
                yield item, item["year"], "references/" + item["url"].rsplit("/", 1)[1], None
        else:
            for item in [*doc["history"], *doc["editions"]]:
                yield item, item["year"], "", None
    elif source == "property-assessments":
        for pair in doc["sources"]:
            for item in (pair, pair["buildings"]):
                yield item, item["year"], str(item["tableNumber"]), None
            if national := pair["buildings"].get("nationalVerification"):
                yield national, pair["year"], "22-national", None
    elif source == "property-tax-receipts":
        for entry in doc["sources"]:
            for item in entry.get("forms", []):
                yield item, entry["year"], "form-" + item["tableNumber"], None
            for item in entry["parts"]:
                yield item, entry["year"], item["tableNumber"] + "-" + str(item["part"]), None
    else:
        for item in field(doc, "archives", "sources"):
            period = item.get("year") or doc.get("year") or doc["referenceDate"][:4]
            # The file kind and download ID may change without creating a new statistical table.
            fields = (item.get("tableNumber", doc.get("tableNumber")), item.get("part"),
                      item.get("prefectureCode"), item.get("areaCode"))
            part = "/".join(str(field) for field in fields if field is not None)
            yield item, period, part, None


def manifest_paths(source):
    return [RAW / source / sub / "manifest.json" for sub in TABLES[source][2]]


def adopted(source, read):
    """Return the exact source receipts needed by current readers. No Git or network access."""
    result = {}
    for file, sub in zip(manifest_paths(source), TABLES[source][2], strict=True):
        doc = read(file)
        for item, year, part, display in entries(source, sub, doc):
            filename = field(item, "file", "archive", "filename", "path")
            base = RAW / source if source == "land-transaction-counts" else file.parent
            path = (base / filename).as_posix()
            url = field(item, "archiveSource", "downloadUrl", "source_url", "url")
            if not url and source in ("rent", "housing-stock") and year == 2013:
                url = "https://www.e-stat.go.jp/stat-search/file-download?statInfId=" + item["statInfId"] + "&fileKind=0"
            check(valid_origin(source, url), f"unreviewed source URL for {path}")
            check(path not in result and path.startswith(f"data/raw/{source}/") and table_path(path)
                  and ".." not in Path(path).parts, f"unexpected table path {path}")
            upstream = field(item, "originalFilename", "upstream_filename")
            if TABLES[source][1] != ESTAT:
                upstream = unquote(Path(urlsplit(url).path).name)
            name = upstream or display or Path(filename).name.removesuffix(".gz").removesuffix(".xz")
            fetched = field(item, "retrieved_at", "retrieved_date", "retrievedAt", "retrievedOn", "fetchedAt")
            date_fields = ("catalog_release_or_updated_date", "publishedOrUpdated", "releasedOn",
                           "publishedOn", "publicUpdateDate", "published", "correctedOn")
            notice = next(({"field": key, "date": metadata[key]} for metadata in (item, doc)
                           for key in date_fields if metadata.get(key)), None)
            result[path] = dict(
                period=str(year), part=part, path=path, name=name, originalName=upstream is not None,
                url=url, retrieved=fetched or doc.get("retrievedOn"),
                notice=notice,
                sourceBytes=field(item, "archiveBytes", "sourceBytes", "size_bytes", "bytes"),
                sourceSha256=field(item, "archiveSha256", "sourceSha256", "sha256"),
            )
    check(result, "empty table manifest")
    return result
