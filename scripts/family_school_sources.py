"""Discover the municipal School Basic Survey tables and Children and Families Agency releases."""

from collections import defaultdict
from datetime import date
from html.parser import HTMLParser
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from check_housing_starts_update import normalized, row_reference


ESTAT = "https://www.e-stat.go.jp"
SCHOOL_INDEX = ESTAT + "/stat-search/files?page=1&toukei=00400001&tstat=000001011528"
CFA = "https://www.cfa.go.jp"
MEDICAL_INDEX = CFA + "/policies/boshihoken/"
CLUB_INDEX = CFA + "/policies/kosodateshien/houkago-jidou/"
FIRST_YEAR = {"school": 2024, "medical": 2024, "club": 2026}
# Key, Japanese school category, statistical table title, number of school grades.
TABLES = {
    "primary": ("小学校", "市町村別学年別児童数", 6),
    "juniorHigh": ("中学校", "市町村別学年別生徒数", 3),
    "kindergarten": ("幼稚園", "市町村別在園者数及び入園者数", 0),
    "integratedCenter": ("幼保連携型認定こども園", "市町村別在園者数及び入園者数", 0),
    "compulsory": ("義務教育学校", "学年別児童生徒数", 9),
}


class Listing(HTMLParser):
    """Keep each download and its revision metadata inside its own e-Stat article."""

    def __init__(self, body):
        super().__init__()
        self.title = ""
        self.links = []
        self.groups = {}
        self.articles = []
        self.article = self.capture = None
        self.feed(body.decode("utf-8"))
        self.close()

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "article" and "stat-dataset_list-item" in attrs.get("class", "").split():
            self.article = {"details": [], "excel": [], "text": []}
        if self.capture is None and (tag in ("title", "a") or (
                tag == "div" and attrs.get("data-matter") == "1" and attrs.get("data-key1") == "tclass1")):
            self.capture = tag, attrs, []

    def handle_data(self, value):
        if self.capture:
            self.capture[2].append(value)
        if self.article:
            self.article["text"].append(value)

    def handle_endtag(self, tag):
        if tag == "article" and self.article:
            self.article["text"] = normalized("".join(self.article["text"]))
            self.articles.append(self.article)
            self.article = None
        if not self.capture or self.capture[0] != tag:
            return
        _, attrs, parts = self.capture
        self.capture = None
        label = normalized("".join(parts))
        if tag == "title":
            self.title = label
        elif tag == "div":
            # Public release dates may be later than the survey year after a correction.
            if match := re.search(r"■令和([0-9]+)年度", label):
                self.groups[attrs["data-value1"]] = 2018 + int(match[1])
        elif attrs.get("href"):
            self.links.append((label, attrs["href"]))
            if self.article:
                if attrs.get("data-key") == "uid":
                    self.article["details"].append(attrs)
                    self.article["label"] = label
                if attrs.get("data-file_type") == "EXCEL":
                    self.article["excel"].append(attrs)


def _unique(items, message):
    if len(items) != 1:
        raise ValueError(f"{message}: found {len(items)}")
    return items[0]


def _school_query(url):
    parts = urlsplit(url)
    query = parse_qs(parts.query, keep_blank_values=True)
    if ((parts.scheme, parts.netloc, parts.path, parts.fragment) !=
            ("https", "www.e-stat.go.jp", "/stat-search/files", "")
            or any(query.get(k) != [v] for k, v in {
                "toukei": "00400001", "tstat": "000001011528", "cycle": "0", "layout": "datalist",
            }.items()) or any(len(v) != 1 for v in query.values())
            or any(not re.fullmatch(r"[0-9]{12}", query.get(f"tclass{i}", [""])[0]) for i in range(1, 5))):
        raise ValueError(f"Unexpected School Basic Survey listing: {url}")
    return {k: v[0] for k, v in query.items()}


def _school_lists(body):
    page = Listing(body)
    result = defaultdict(dict)
    labels = {f"学校調査票({name})": key for key, (name, _, _) in TABLES.items()}
    for label, href in page.links:
        category = label.removeprefix("新着").split("[")[0]
        if category not in labels:
            continue
        url = urljoin(ESTAT, href)
        year = page.groups.get(_school_query(url)["tclass1"])
        if not year or year < FIRST_YEAR["school"]:
            continue
        key = labels[category]
        if key in result[year]:
            raise ValueError(f"Repeated {year} {key} school listing")
        result[year][key] = url
    return result


def _school_table(body, url, year, key):
    page = Listing(body)
    name, title, _ = TABLES[key]
    if (not page.title.startswith(f"学校基本調査令和{year - 2018}年度")
            or f"学校調査票({name})" not in page.title):
        raise ValueError(f"Wrong year or school type on {url}")
    article = _unique([a for a in page.articles if a.get("label") == title + "計"],
                      f"{year} {name}: expected one all-operators municipal table")
    metadata = re.fullmatch(
        rf"表番号(eyx-[0-9]+){title}計調査年月{year}年公開\(更新\)日([0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})EXCEL",
        article["text"])
    if not metadata or date.fromisoformat(metadata[2]) < date(year, 5, 1):
        raise ValueError(f"Invalid {year} {name} municipal table metadata")
    query = _school_query(url)
    revision = row_reference(article, query)
    ref = parse_qs(urlsplit(article["details"][0]["href"]).query)
    if any(ref.get(k) != [query[k]] for k in ("tclass3", "tclass4")):
        raise ValueError(f"Mismatched {year} {name} classification")
    return {"year": year, "key": key, "table": metadata[1], "publishedOrUpdated": metadata[2],
            **revision, "listingUrl": url, "url": ESTAT + article["excel"][0]["href"]}


def _medical_lists(body):
    result = {}
    for label, href in Listing(body).links:
        path = urljoin(MEDICAL_INDEX, href).rstrip("/")
        match = re.fullmatch(re.escape(MEDICAL_INDEX) + r"kodomoiryouhityousa-r([0-9]+)", path)
        if not match:
            continue
        year = 2018 + int(match[1])
        if label != f"令和{match[1]}年度" or year in result:
            raise ValueError(f"Ambiguous medical aid listing for {year}")
        if year >= FIRST_YEAR["medical"]:
            result[year] = path
    return result


def _cfa_pdf(href):
    url = urljoin(CFA, href)
    if not re.fullmatch(re.escape(CFA) + r"/assets/contents/node/basic_page/field_ref_resources/"
                        r"[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+\.pdf", url):
        raise ValueError(f"Unexpected Children and Families Agency document: {url}")
    return url


def _medical_table(body, url, year):
    page = Listing(body)
    if not page.title.startswith(f"令和{year - 2018}年度「こどもに係る医療費の助成についての調査」"):
        raise ValueError(f"Wrong medical aid listing for {year}")
    href = _unique([href for text, href in page.links if text.startswith("別紙3(PDF")],
                   f"{year}: expected one municipal medical aid appendix")
    return {"year": year, "listingUrl": url, "url": _cfa_pdf(href)}


def _club_period(label):
    match = re.match(r"令和([0-9]+)年度放課後児童クラブの実施状況(?:について)?\(速報値\)", label)
    if match:
        return "bulletin", 2018 + int(match[1])
    match = re.match(r"令和([0-9]+)年\(([0-9]{4})年\)放課後児童健全育成事業\(放課後児童クラブ\)の実施状況", label)
    if match and "速報" not in label:
        if 2018 + int(match[1]) != int(match[2]):
            raise ValueError("Inconsistent calendar years in annual after-school club report")
        return "annual", int(match[2])
    return None, None


def _club_lists(body):
    prelim, confirmed = {}, {}
    for label, href in Listing(body).links:
        kind, year = _club_period(label)
        if not kind:
            continue
        entries = prelim if kind == "bulletin" else confirmed
        if year < (FIRST_YEAR["club"] - 1 if kind == "annual" else FIRST_YEAR["club"]):
            continue
        if year in entries:
            raise ValueError(f"Ambiguous after-school club release for {year}")
        entries[year] = {"year": year, "listingUrl": CLUB_INDEX, "url": _cfa_pdf(href), "title": label}
    # These are distinct surveys: the annual report names only selected municipalities.
    return prelim, confirmed


def _club_report_links(result):
    # The original bulletin-only archive recorded report titles and URLs, but not their PDFs.
    return [row["url"] for row in result["annualReports"]] if "reportYears" in result else []


def _check_club_reports(result):
    annual = result["annualReports"]
    years = [r["year"] for r in annual]
    retained = result.get("retainedPreliminaryYears", [])
    if (years != sorted(set(years)) or result.get("reportYears", years) != years
            or any(type(y) is not int or y < FIRST_YEAR["club"] - 1 for y in years)
            or retained != sorted(set(retained))
            or not set(retained).issubset(set(years).intersection(result["years"]))):
        raise ValueError("Invalid after-school club annual report or retained years")
    links = {r["url"] for r in result["releases"]}
    for row in result["releases"]:
        if _club_period(row["title"]) != ("bulletin", row["year"]):
            raise ValueError("Expected an after-school club preliminary bulletin")
    for report in annual:
        if (report["listingUrl"] != CLUB_INDEX or _club_period(report["title"]) != ("annual", report["year"])
                or _cfa_pdf(report["url"]) != report["url"] or report["url"] in links):
            raise ValueError("Invalid after-school club annual report reference")
        links.add(report["url"])


def retain_club_bulletins(observed, adopted):
    """A listed annual report permits retaining, never replacing, that year's saved bulletin."""
    validate_discovery("club", observed)
    validate_discovery("club", adopted)
    missing = set(adopted["years"]) - set(observed["years"])
    if not missing:
        return observed
    if missing - {r["year"] for r in observed["annualReports"]}:
        raise ValueError("After-school club bulletin removed without a corresponding annual report")
    saved = [r for r in adopted["releases"] if r["year"] in missing]
    rows = sorted([*observed["releases"], *saved], key=lambda r: r["year"])
    result = {**observed, "years": [r["year"] for r in rows], "releases": rows,
              "links": [r["url"] for r in rows] + _club_report_links(observed),
              "retainedPreliminaryYears": sorted(missing.union(observed.get("retainedPreliminaryYears", [])))}
    validate_discovery("club", result)
    return result


def validate_discovery(kind, result):
    """Recheck saved source identities before replaying an offline or network fetch."""
    rows, years = result["releases"], result["years"]
    downloads = [r["url"] for r in rows]
    if kind == "club":
        downloads.extend(_club_report_links(result))
    if (not years and kind != "club" or years != sorted(set(years))
            or any(type(year) is not int or year < FIRST_YEAR[kind] for year in years)
            or result["links"] != downloads or len(set(downloads)) != len(downloads)):
        raise ValueError(f"Inconsistent {kind} survey years or links")
    keys = TABLES if kind == "school" else [None]
    if [(r["year"], r.get("key")) for r in rows] != [(y, k) for y in years for k in keys]:
        raise ValueError(f"Unexpected or missing {kind} release")
    for row in rows:
        year, url, page = row["year"], row["url"], row["listingUrl"]
        if kind == "school":
            _school_query(page)
            table_id = row["statisticalTableId"]
            if (not re.fullmatch(r"[0-9]{12}", table_id) or not re.fullmatch(r"[0-9]{12}", row["fileId"])
                    or url != f"{ESTAT}/stat-search/file-download?statInfId={table_id}&fileKind=0"
                    or type(row["releaseCount"]) is not int or row["releaseCount"] < 1
                    or date.fromisoformat(row["publishedOrUpdated"]) < date(year, 5, 1)
                    or not re.fullmatch(r"eyx-[0-9]+", row["table"])):
                raise ValueError(f"Invalid {year} school table or revision")
        else:
            expected = CLUB_INDEX if kind == "club" else MEDICAL_INDEX + f"kodomoiryouhityousa-r{year - 2018}"
            if page != expected or url != _cfa_pdf(url):
                raise ValueError(f"Wrong {year} {kind} source")
    if kind == "club":
        _check_club_reports(result)


def releases_for(fetch, kind, requested=None):
    """Collect only selected listings. Discovery reads metadata without downloading assets."""
    confirmed = {}
    if kind == "school":
        listings = _school_lists(fetch(SCHOOL_INDEX))
    elif kind == "medical":
        listings = _medical_lists(fetch(MEDICAL_INDEX))
    elif kind == "club":
        listings, confirmed = _club_lists(fetch(CLUB_INDEX))
    else:
        raise ValueError(f"Unknown family source: {kind}")
    years = sorted(listings if requested is None else requested)
    if (not years and not confirmed or len(years) != len(set(years))
            or any(year not in listings for year in years)):
        raise ValueError(f"Missing or repeated {kind} survey years: {years}")
    rows = []
    for year in years:
        entry = listings[year]
        if kind == "school":
            if set(entry) != set(TABLES):
                raise ValueError(f"{year}: incomplete School Basic Survey listings")
            rows.extend(_school_table(fetch(entry[k]), entry[k], year, k) for k in TABLES)
        elif kind == "medical":
            rows.append(_medical_table(fetch(entry), entry, year))
        else:
            rows.append(entry)
    links = [row["url"] for row in rows]
    result = {"years": years, "links": links, "releases": rows}
    if kind == "club":
        result["reportYears"] = sorted(confirmed)
        result["annualReports"] = [confirmed[y] for y in result["reportYears"]]
        links.extend(_club_report_links(result))
    validate_discovery(kind, result)
    return result
