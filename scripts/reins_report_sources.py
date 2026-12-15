"""Discover only the allowlisted statistical releases, never member or listing pages."""
from collections import defaultdict
from dataclasses import dataclass
import re
from urllib.parse import quote

import chubu_reins as chubu
import collect_kinki_stations as stations
import kinki_reins as kinki
from regional_reins_pdf import EAST, EAST_INDEX, WEST_INDEX, WEST_PREFIX, east_latest, east_year, west_links, west_url
from reins_listing import Links
from source_update_errors import RetrySource


CHUBU_INDEX = "https://www.chubu-reins.or.jp/report"
KINKI_INDEX = "https://www.kinkireins.or.jp/"
WEST_SITE = "https://www.nishinihon-reins.or.jp/data/"
USAGE = EAST + "/organization/info/report/"
NATIONAL = "東日本・中部圏・近畿圏・西日本の4不動産流通機構"
PUBLISHERS = {
    "E": ("公益財団法人東日本不動産流通機構", EAST + "/"),
    "K": ("公益社団法人近畿圏不動産流通機構", KINKI_INDEX + "trend/"),
    "C": (chubu.PUBLISHER, CHUBU_INDEX),
    "W": ("公益社団法人西日本不動産流通機構", WEST_SITE),
}
# Monthly editions and the less frequent releases run independently. IDs do
# not prefix one another: restore keys in the scheduler use prefix matching.
GROUPS = {
    "reins-detail-east": ("E01", "E02", "E03", "E12"),
    "reins-detail-chubu": ("C01", "C02", "C03", "C04"),
    "reins-detail-kinki": ("K01", "K05"),
    "reins-detail-west": ("W01", "W02", "W06"),
    "reins-periodic-east": ("E04", "E05", "E06", "E07", "E08", "E10", "E11"),
    "reins-periodic-chubu": ("C05", "C06"),
    "reins-periodic-kinki": ("K03", "K04"),
    "reins-periodic-west": ("W03", "W04"),
}
TITLES = {
    "E01": "月例速報マーケットウオッチ 全国版", "E02": "月例速報マーケットウオッチ 首都圏版",
    "E03": "月例速報サマリーレポート", "E04": "季報マーケットウォッチ",
    "E05": "年報マーケットウォッチ",
    "E06": "首都圏不動産流通市場の動向", "E07": "首都圏賃貸居住用物件の取引動向",
    "E08": "地域別・築年帯別成約状況", "E10": "首都圏中古マンションの管理費・修繕積立金",
    "E11": "築年数から見た首都圏の不動産流通市場", "E12": "利用実績報告",
    "K01": "マンスリーレポート 集計表", "K03": "年刊市況レポート",
    "K04": "季刊市況トレンド", "K05": "機構ニュース 利用実績",
    "C01": "県別 成約・在庫価格推移", "C02": "最新3か月の市況データ",
    "C03": "月例速報 マーケットウォッチ", "C04": "実績報告",
    "C05": "季刊サマリーレポート", "C06": "年刊市況レポート",
    "W01": "県別等レポート", "W02": "月別サマリー", "W03": "季刊サマリー",
    "W04": "年報市況レポート 年度版", "W06": "物件登録情報",
}
ANNUAL = {"E05", "E06", "E10", "E11", "K03", "C06", "W04"}
QUARTERLY = {"E04", "E07", "E08", "K04", "C05", "W03"}
# W04 groups PDF links by subject, then by year. Check the actual table
# numbers again inside the PDFs before accepting a release.
WEST_ORDER = (1, 5, 10, 12, 14, 16, 19, 2, 13, 15, 17, 20, 3, 21, 4, 7, 9, 22, 6, 8, 11, 18, 23)
CHUBU_TABLES = {
    f"{'C02' if suffix in (0, 5) else 'C01'}-{name}{suffix}": f"{chubu.ORIGIN}/pr_{name}{suffix}.pdf"
    for name in chubu.PREFECTURES for suffix in range(7 if name == "aichi" else 6)
}
EAST_LINKS = {
    "E03": r"/pdf/trend/mw/mw_(20[0-9]{4})_summary\.pdf",
    "E04": r"/(?:pdf/trend/sf/)?sf_(20[0-9]{2})(01-03|04-06|07-09|10-12)\.pdf",
    "E07": r"/(?:pdf/trend/sc/)?sc_(20[0-9]{2})(01-03|04-06|07-09|10-12)\.pdf",
    "E08": r"/(?:pdf/trend/rt/)?rt_(20[0-9]{2}(?:01|04|07|10))_2\.pdf",
    "E10": r"/(?:pdf/trend/rt/)?rt_(20[0-9]{2})05\.pdf",
    "E11": r"/(?:pdf/trend/rt/)?rt_(20[0-9]{2})02\.pdf",
    "E12": r"/pdf/info/nl/NL_(20[0-9]{4})\.pdf",
}
WEST_FOLDER = re.escape(WEST_PREFIX) + r"(?:uploads/20[0-9]{2}/(?:0[1-9]|1[0-2])/|themes/rcnt/images/pdf/)"
WEST_BODY = WEST_FOLDER + r"[a-zA-Z0-9_-]{1,96}\.pdf"


def annual_url(year, nested):
    filename = quote(f"年報マーケットウォッチ{year}（一括）.zip")
    return EAST + "/pdf/trend/nmw/" + (f"NMW_{year}/" if nested else "") + filename


def east_annual_summary(year, fiscal):
    stamp = f"{year}04-{int(year)+1}03" if fiscal else str(year)
    return (f"/sf_{stamp}.pdf", f"/pdf/trend/sf/sf_{stamp}.pdf")


def period_of_east(ref, match):
    if ref in ("E10", "E11"):
        return str(int(match[1]) - 1)
    if ref in ("E04", "E07"):
        return match[1] + "-" + match[2][-2:]
    period = match[1][:4] + "-" + match[1][4:]
    return kinki.shift(period, -1) if ref == "E08" else period


def number_at(period, start):
    return (int(period[:4]) - int(start[:4])) * 12 + int(period[-2:]) - int(start[-2:])


@dataclass(frozen=True, order=True)
class Document:
    slot: str
    period: str
    url: str

    @property
    def ref(self):
        return self.slot[:3]

    @property
    def pdf_archive(self):
        return self.slot == "E05" and self.period in {"2016", "2017", "2018", "2019"}

    def valid(self):
        ref, url, period = self.ref, self.url, self.period
        if ref == "C01" or ref == "C02":
            if self.slot not in CHUBU_TABLES or url != CHUBU_TABLES[self.slot]:
                return False
        elif ref == "E06":
            if self.slot not in ("E06-cal", "E06-fy"):
                return False
        elif ref == "W04":
            if self.slot not in {f"W04-{i:02}" for i in WEST_ORDER}:
                return False
        elif self.slot != ref:
            return False
        if ref in ANNUAL:
            if not re.fullmatch(r"20[0-9]{2}", period):
                return False
        elif (not re.fullmatch(r"20[0-9]{2}-(?:0[1-9]|1[0-2])", period)
              or (ref in QUARTERLY and period[5:] not in ("03", "06", "09", "12"))):
            return False
        if ref in ("E01", "E02"):
            prefix = "ZMW" if ref == "E01" else "MW"
            return url == EAST + f"/pdf/trend/mw/{prefix}_{period.replace('-', '')}data.pdf"
        if ref in EAST_LINKS:
            m = re.fullmatch(re.escape(EAST) + EAST_LINKS[ref], url)
            return bool(m and period_of_east(ref, m) == period)
        if ref == "E06":
            return url in {EAST + p for p in east_annual_summary(period, self.slot == "E06-fy")}
        if self.pdf_archive:
            return url == EAST_INDEX + period + ".html"
        if ref == "E05":
            return url in (annual_url(period, False), annual_url(period, True))
        if ref == "K01":
            return kinki.valid_url(kinki.shift(period, 1), url)
        if ref == "K03":
            return stations.valid_zip_url(int(period), url)
        if ref in ("K04", "K05"):
            posted = kinki.shift(period, 1).replace("-", "/")
            pattern = r"[a-fA-F0-9_-]{6,64}" if ref == "K04" else r"No\.[0-9]{2,5}(?:-[0-9]+)?"
            return bool(re.fullmatch(re.escape(kinki.UPLOAD + posted + "/") + pattern + r"\.pdf", url))
        if ref in ("C01", "C02"):
            return True
        if ref in ("C03", "C04"):
            n = number_at(period, "2009-11")
            return url == f"{chubu.ORIGIN}/{'mw' if ref == 'C03' else 'nl'}{n}.pdf"
        if ref == "C05":
            return url == f"{chubu.ORIGIN}/ks{number_at(period, '2018-09') // 3}.pdf"
        if ref == "C06":
            return url == f"{chubu.ORIGIN}/annual_report_{period}_PDF_files.zip"
        if ref == "W01":
            return west_url(period, url)
        if ref in ("W02", "W06"):
            stem = "summary" if ref == "W02" else "property"
            return bool(re.fullmatch(WEST_FOLDER + stem + period.replace("-", "") + r"(?:-[0-9]+)?\.pdf", url))
        return bool(ref in ("W03", "W04") and re.fullmatch(WEST_BODY, url))


def links(body):
    return [(url, label) for url, label in Links(body).entries if url]


def latest(documents):
    items = {}
    for doc in documents:
        if not doc.valid():
            raise ValueError(f"{doc.slot}: unexpected official report link")
        previous = items.get(doc.slot)
        if previous and previous.period == doc.period and previous != doc:
            raise ValueError(f"{doc.slot}: ambiguous report")
        if previous is None or doc.period > previous.period:
            items[doc.slot] = doc
    return items


def slots(source):
    expected = set(GROUPS[source])
    if "C01" in expected:
        expected = (expected - {"C01", "C02"}) | CHUBU_TABLES.keys()
    if "E06" in expected:
        expected = (expected - {"E06"}) | {"E06-cal", "E06-fy"}
    if "W04" in expected:
        expected = (expected - {"W04"}) | {f"W04-{n:02}" for n in WEST_ORDER}
    return expected


def east_reports(monthly, get):
    index = get(EAST_INDEX)
    newest = int(east_year(index).split("/")[-1][:4])
    if monthly:
        for doc, url in east_latest(index, get).items():
            kind, month = doc.split(":")
            yield Document("E01" if kind == "ZMW" else "E02", month, url)
    # Annual releases and Q4 are attached to the year covered, not always
    # the year in which the report was issued.
    for year in range(newest, newest - (1 if monthly else 3), -1):
        for path, label in links(get(EAST_INDEX + str(year) + ".html")):
            if not monthly and "一括ダウンロード" in label and path.endswith(".zip"):
                yield Document("E05", str(year), EAST + path)
            if not monthly:
                for fiscal in (False, True):
                    if path in east_annual_summary(year, fiscal):
                        yield Document("E06-fy" if fiscal else "E06-cal", str(year), EAST + path)
            for ref in (("E03",) if monthly else ("E04", "E07", "E08", "E10", "E11")):
                match = re.fullmatch(EAST_LINKS[ref], path)
                if match:
                    if ref == "E10" and "管理費" not in label or ref == "E11" and "築年数" not in label:
                        continue
                    yield Document(ref, period_of_east(ref, match), EAST + path)
    if monthly:
        pages = sorted({path for path, _ in links(get(USAGE))
                        if re.fullmatch(r"/organization/info/report/20[0-9]{2}\.html", path)})
        for page in pages[-2:]:
            for path, _ in links(get(EAST + page)):
                match = re.fullmatch(EAST_LINKS["E12"], path)
                if match:
                    yield Document("E12", period_of_east("E12", match), EAST + path)


def chubu_reports(monthly, get):
    current = {}
    prefixes = {"mw": "C03", "nl": "C04"} if monthly else {"ks": "C05", "annual_report_": "C06"}
    for url, label in links(get(CHUBU_INDEX)):
        if label != "最新版をダウンロードする":
            continue
        match = re.fullmatch(re.escape(chubu.ORIGIN) + r"/(mw|nl|ks|annual_report_)([0-9]{1,5})(?:\.pdf|_PDF_files\.zip)", url)
        if not match or match[1] not in prefixes:
            continue
        ref = prefixes[match[1]]
        if ref in current:
            raise ValueError(f"{ref}: more than one current report")
        if ref == "C06":
            period = match[2]
        elif ref == "C05":
            period = kinki.shift("2018-09", int(match[2]) * 3)
        else:
            period = kinki.shift("2009-11", int(match[2]))
        current[ref] = period
        yield Document(ref, period, url)
    if monthly:
        if "C03" not in current:
            raise ValueError("Chubu monthly edition missing")
        for slot, url in CHUBU_TABLES.items():
            yield Document(slot, current["C03"], url)


def west_reports(monthly, get):
    if monthly:
        existing = west_links(get(WEST_INDEX))
        yield Document("W01", max(existing), existing[max(existing)])
        for ref, page in (("W02", "summary/"), ("W06", "property/")):
            for url, label in links(get(WEST_SITE + page)):
                m = re.fullmatch(r"(20[2-9][0-9])年([0-9]{1,2})月", label)
                if m and int(m[1]) >= 2025:
                    yield Document(ref, f"{m[1]}-{int(m[2]):02}", url)
        return
    editions = set()
    parts = defaultdict(list)
    for url, label in links(get(WEST_SITE + "summary/")):
        quarter = re.fullmatch(r"(20[0-9]{2})年([1-9]|10)~([1-9]|12)月", label)
        if quarter and int(quarter[1]) >= 2025:
            if int(quarter[3]) != int(quarter[2]) + 2:
                raise ValueError("Unexpected West report quarter")
            yield Document("W03", f"{quarter[1]}-{int(quarter[3]):02}", url)
        annual = re.fullmatch(r"(20[0-9]{2})年度版", label)
        if annual:
            editions.add(annual[1])
        year = re.fullmatch(r"(20[0-9]{2})年", label)
        if year and url.endswith(".pdf"):
            parts[year[1]].append("https:" + url if url.startswith("//") else url)
    if not editions:
        raise ValueError("West yearbook not found")
    year = max(editions)
    if len(parts[year]) != len(WEST_ORDER):
        raise RetrySource("Incomplete West yearbook")
    for number, url in zip(WEST_ORDER, parts[year], strict=True):
        yield Document(f"W04-{number:02}", year, url)


def kinki_reports(monthly, get):
    if monthly:
        for issue, url in kinki.documents(get(kinki.ARCHIVE)).items():
            yield Document("K01", kinki.shift(issue, -1), url)
        for url, label in links(get(KINKI_INDEX + "kikounews/")):
            m = re.fullmatch(r"No\.[0-9]+(20[0-9]{2})年([0-9]{1,2})月度", label)
            if m and int(m[1]) >= 2026:
                yield Document("K05", f"{m[1]}-{int(m[2]):02}", url)
    else:
        pages = stations.year_pages(get(stations.INDEX_URL))
        year = max(pages)
        yield Document("K03", str(year), stations.archive_url(get(pages[year]), year))
        for url, label in links(get(KINKI_INDEX + "rte/")):
            m = re.fullmatch(re.escape(kinki.UPLOAD) + r"(20[0-9]{2})/([0-9]{2})/[^/]+\.pdf", url)
            if label == "PDFダウンロード" and m and int(m[1]) >= 2026:
                yield Document("K04", kinki.shift(f"{m[1]}-{m[2]}", -1), url)


def discover(source, listing):
    cache = {}

    def get(url):
        if url not in cache:
            cache[url] = listing(url)
        return cache[url]
    provider = GROUPS[source][0][0]
    fetch = {"E": east_reports, "W": west_reports, "C": chubu_reports, "K": kinki_reports}[provider]
    docs = latest(fetch(source.startswith("reins-detail-"), get))
    if docs.keys() != slots(source) or len(set(d.url for d in docs.values())) != len(docs):
        raise ValueError(f"{source}: missing, duplicated or unexpected report")
    return docs
