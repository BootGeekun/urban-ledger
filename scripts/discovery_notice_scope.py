"""Approved project pages, retrievable document paths and their public fact format.

Display links can be narrower than the registered inputs. A source's domain is
not permission to fetch siblings, even when a notice links to them.
"""

from datetime import date, datetime
from hashlib import sha256
import re
from urllib.parse import quote, unquote

from discovery_fetch import MAX_PDF_BYTES, PDF_HEADER, validators
from inspection_fields import load_inspection


NAKANO = "nakano-north-experts"
KAIZUKA = "fukuoka-jr-kaizuka"
NAKANOSHIMA = "kr-nakanoshima"
HAKOZAKI = "hakozaki-block"

NAKANO_DIR = "https://www.city.tokyo-nakano.lg.jp/kusei/kousou/seido/toshikeikaku/kuyakusyo-sunplaza/"
FUKUOKA = "https://www.city.fukuoka.lg.jp/"
STATION = FUKUOKA + "jutaku-toshi/k_seibi/machi/jrkaizuka.html"
RAIL = "https://www.kr-railway.co.jp/"
BLOCK = "https://hakozaki-block.jp/"
CONSTRUCTION = BLOCK + "news/construction/"

SOURCES = {
    NAKANO: {
        "url": NAKANO_DIR + "yushiki.html",
        "project": "中野駅新北口の拠点施設に関する有識者会議",
        "publisher": "中野区", "areaCodes": ["13114"],
    },
    KAIZUKA: {
        # The city asks publishers to consult it before linking to internal pages.
        "url": FUKUOKA, "project": "JR貝塚駅についての市の発表",
        "publisher": "福岡市", "areaCodes": ["40131"],
    },
    NAKANOSHIMA: {
        "url": RAIL + "naniwa/nakanoshima/", "project": "なにわ筋線の中之島駅部に関する工事案内",
        "publisher": "関西高速鉄道", "areaCodes": ["27127"],
    },
    HAKOZAKI: {
        "url": BLOCK + "news/", "project": "九州大学箱崎キャンパス跡地の事業者発表と工事情報",
        "publisher": "HAKOZAKI BLOCK", "areaCodes": ["40131"],
    },
}
START_PAGES = {
    NAKANO: (SOURCES[NAKANO]["url"],),
    KAIZUKA: (STATION,),
    NAKANOSHIMA: (SOURCES[NAKANOSHIMA]["url"],),
    HAKOZAKI: (SOURCES[HAKOZAKI]["url"], CONSTRUCTION),
}
ARTICLE = re.compile(re.escape(BLOCK) + r"news/([1-9][0-9]{0,8})/")
PLAN = re.compile(re.escape(BLOCK) + r"assets/business-plan\.pdf(?:\?[0-9]{8})?")
MONTH = r"20[0-9]{2}/(?:0[1-9]|1[0-2])/"
FILENAME = r"[A-Za-z0-9_\-ぁ-んァ-ヶー一-龠々（）()]{1,126}\.pdf"
RAIL_ARCHIVE = r"2024/12/(?:240910|240318|231212|230425|230328|220408|20220318|20220106|20211026)\.pdf"
PDFS = {
    NAKANO: re.compile(re.escape(NAKANO_DIR) + r"yushiki\.files/[A-Za-z0-9_-]{1,100}\.pdf"),
    NAKANOSHIMA: re.compile(re.escape(RAIL) + "wordpress/wp-content/uploads/"
                          + rf"(?:{RAIL_ARCHIVE}|{MONTH}(?=[^/]*中之島駅部){FILENAME})"),
    HAKOZAKI: re.compile(re.escape(BLOCK) + "manager/wp-content/uploads/" + MONTH + FILENAME),
}
SHA = re.compile("[0-9a-f]{64}")
LABELS = {
    KAIZUKA: {"naming": "駅名の案内", "opening": "開業に関する案内", "other": "駅に関する案内"},
    HAKOZAKI: {"construction": "工事情報", "certification": "事業認定に関する発表",
               "operator": "事業者に関する発表", "name": "名称に関する発表",
               "housing": "住宅に関する発表", "schedule": "日程に関する発表",
               "trial": "実証実験の案内", "ceremony": "工事に関する式典の案内",
               "retail": "商業施設に関する発表",
               "release": "事業者の発表", "plan": "事業基本計画の概要"},
}


def require(condition):
    if not condition:
        raise ValueError("Unexpected registered notice or evidence")


def pdf_allowed(source, url):
    if source == HAKOZAKI and PLAN.fullmatch(url):
        return True
    if source not in PDFS or not url.isascii():
        return False
    decoded = unquote(url, errors="strict")
    return bool(PDFS[source].fullmatch(decoded) and quote(decoded, safe="/:()") == url)


def approved(source, url):
    return source in START_PAGES and (url in START_PAGES[source] or
                                      (source == HAKOZAKI and bool(ARTICLE.fullmatch(url))) or
                                      pdf_allowed(source, url))


def document_id(url):
    return "pdf-" + sha256(url.encode()).hexdigest()[:24]


def check_reference(row, fields):
    fields.add("linkNeedsReview")
    require(row["linkNeedsReview"] is True and re.fullmatch("reference-[0-9a-f]{24}", row["id"]))


def title(source, row):
    if source == NAKANO:
        return f"新北口の有識者会議 第{row['meeting']}回"
    if source == NAKANOSHIMA:
        return "中之島駅部の工事案内"
    return ("JR貝塚駅・" if source == KAIZUKA else "箱崎・") + LABELS[source][row["kind"]]


def check_date(value):
    require(date.fromisoformat(value).isoformat() == value)


def check_documents(source, docs):
    require(isinstance(docs, list) and len(docs) <= 80)
    seen = set()
    for doc in docs:
        url = doc["url"]
        require(doc.keys() == {"url"} and url not in seen and pdf_allowed(source, url))
        seen.add(url)


def check_row(source, row, observed, baseline):
    fields = {"id", "title", "listed", "firstObservedAt", "recordSha256"}
    key = row["id"]
    require(type(row["listed"]) is bool and SHA.fullmatch(row["recordSha256"]))
    require(baseline <= timestamp(row["firstObservedAt"]) <= observed)
    require(row["title"] == title(source, row))
    if source == NAKANO:
        fields.update(("meeting", "meetingOn", "documents"))
        require(type(row["meeting"]) is int and 0 < row["meeting"] <= 999 and key == f"meeting-{row['meeting']}")
        check_date(row["meetingOn"])
        check_documents(source, row["documents"])
    elif source == KAIZUKA:
        fields.update(("announcedOn", "kind"))
        check_date(row["announcedOn"])
        require(key == row["kind"] + "-" + row["announcedOn"])
        if "plannedOpeningOn" in row:
            fields.add("plannedOpeningOn")
            check_date(row["plannedOpeningOn"])
            require(row["kind"] == "opening" and row["plannedOpeningOn"] >= row["announcedOn"])
    elif source == NAKANOSHIMA:
        fields.add("announcedOn")
        check_date(row["announcedOn"])
        if "linkNeedsReview" in row:
            check_reference(row, fields)
        else:
            fields.add("documents")
            check_documents(source, row["documents"])
            require(len(row["documents"]) == 1 and key == document_id(row["documents"][0]["url"]))
    else:
        fields.add("kind")
        if row["kind"] != "plan":
            fields.add("announcedOn")
            check_date(row["announcedOn"])
        if "linkNeedsReview" in row:
            require(row["kind"] != "plan")
            check_reference(row, fields)
        elif "trackUrl" in row:
            fields.add("trackUrl")
            match = ARTICLE.fullmatch(row["trackUrl"])
            require(row["kind"] != "plan" and match and key == "news-" + match.group(1))
            if "detail" in row:
                fields.add("detail")
                detail = row["detail"]
                require(detail.keys() == {"url", "factsObservedAt", "facts"} and detail["url"] == row["trackUrl"])
                require(row["firstObservedAt"] <= timestamp(detail["factsObservedAt"]) <= observed)
                facts = detail["facts"]
                require(facts.keys() == {"textSha256", "publishedOn", "documents"}
                        and SHA.fullmatch(facts["textSha256"]))
                require(facts["publishedOn"] == row["announcedOn"])
                check_documents(source, facts["documents"])
        else:
            fields.add("documents")
            check_documents(source, row["documents"])
            require(len(row["documents"]) == 1)
            url = row["documents"][0]["url"]
            if row["kind"] == "plan":
                require(key == "business-plan" and PLAN.fullmatch(url))
            else:
                require(not PLAN.fullmatch(url) and key == document_id(url))
    require(row.keys() == fields)


def timestamp(value):
    require(datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").strftime("%Y-%m-%dT%H:%M:%SZ") == value)
    return value


def validate_candidate(source, content, name):
    """Validate both stored and pending input before carrying over any URLs."""
    try:
        data = load_inspection(content, name)
        spec = SOURCES[source]
        require(data.keys() == {"schemaVersion", "source", "baselineObservedAt", "observedAt",
                                "projects", "pdfFingerprints", "originals", *spec})
        require(type(data["schemaVersion"]) is int and data["schemaVersion"] == 1
                and data["source"] == source and all(data[key] == value for key, value in spec.items()))
        observed = timestamp(data["observedAt"])
        baseline = timestamp(data["baselineObservedAt"])
        require(baseline <= observed and data["originals"] == [])
        rows = data["projects"]
        require(isinstance(rows, list) and rows and len({row["id"] for row in rows}) == len(rows))
        require(any(row["listed"] for row in rows))
        for row in rows:
            check_row(source, row, observed, baseline)
        for url, proof in data["pdfFingerprints"].items():
            require(pdf_allowed(source, url))
            metadata = validators(proof.get("etag"), proof.get("lastModified"))
            require(proof.keys() == {"sha256", "bytes", *metadata} and SHA.fullmatch(proof["sha256"])
                    and type(proof["bytes"]) is int and len(PDF_HEADER) <= proof["bytes"] <= MAX_PDF_BYTES)
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError, OverflowError):
        raise ValueError("Invalid registered project observation") from None
