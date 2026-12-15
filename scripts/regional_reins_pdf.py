"""Read official market-watch tables, keeping distinct sampling frames separate."""
from decimal import Decimal, ROUND_HALF_UP
import re
import subprocess
from unicodedata import normalize

from kinki_reins import compact, shift
from publish_reins import PREFECTURE_CODES
from reins_listing import Links, MONTH
from source_update_errors import RetrySource

WEST_INDEX = "https://www.nishinihon-reins.or.jp/data/prefecture/"
WEST_PREFIX = "https://www.nishinihon-reins.or.jp/wp/wp-content/"
EAST = "https://www.reins.or.jp"
EAST_INDEX = EAST + "/library/"
WEST_NAMES = {
    **{name: code for name, code in PREFECTURE_CODES.items() if int(code) >= 31},
    "西日本": "west", "中国": "chugoku", "四国": "shikoku", "九州": "kyushu",
    "岡山市": "33100", "広島市": "34100", "北九州市": "40100", "福岡市": "40130", "熊本市": "43100",
}
METRO = {"首都圏": "shutoken", "東京都": "metro-13", "埼玉県": "metro-11",
         "千葉県": "metro-12", "神奈川県": "metro-14"}
LOCAL = {
    "東京都都心3区": "tokyo-central", "東京都城東地区": "tokyo-east", "東京都城南地区": "tokyo-south",
    "東京都城西地区": "tokyo-west", "東京都城北地区": "tokyo-north", "東京都多摩地区": "tokyo-tama",
    "埼玉県さいたま市": "11100", "埼玉県中央地区": "saitama-central", "埼玉県西部地区": "saitama-west",
    "埼玉県東部地区": "saitama-east", "千葉県総武地区": "chiba-sobu", "千葉県常磐地区": "chiba-joban",
    "千葉県千葉市": "12100", "神奈川県横浜市": "14100", "神奈川県川崎市": "14130",
    "神奈川県相模原市": "14150", "神奈川県県央地区": "kanagawa-central", "神奈川県湘南地区": "shonan",
}
STAGES = {"成約状況": "contract", "新規登録状況": "new", "在庫状況": "inventory"}
HEADERS = {"condo": "件数m2単価価格専有面積築年数", "house": "件数価格土地面積建物面積築年数",
           "land": "件数m2単価価格面積"}
METRICS = ("count", "priceManYen", "unitManYenM2", "ageYears")


def west_url(month, url):
    if not MONTH.fullmatch(month):
        return False
    path = r"(?:uploads/20\d\d/(?:0[1-9]|1[0-2])/|themes/rcnt/images/pdf/)"
    return bool(re.fullmatch(re.escape(WEST_PREFIX) + path +
                             r"(?:ken|report[-_]prefecture_)" + month.replace("-", "") + r"(?:-\d+)?\.pdf", url))


def west_links(body):
    links = {}
    for url, label in Links(body).entries:
        match = re.fullmatch(r"(20[2-9]\d)年(\d{1,2})月", label)
        if not match or int(match[1]) < 2021:
            continue
        key = f"{match[1]}-{int(match[2]):02}"
        if not url or not west_url(key, url) or key in links:
            raise ValueError(f"Unexpected West REINS publication: {key}")
        links[key] = url
    if not links:
        raise ValueError("No West REINS reports")
    return links


def east_url(doc):
    kind, month = doc.split(":", 1)
    if not MONTH.fullmatch(month) or kind not in ("MW", "ZMW"):
        raise ValueError("Invalid East REINS report")
    return f"{EAST}/pdf/trend/mw/{kind}_{month.replace('-', '')}data.pdf"


def east_year(body):
    years = [url for url, _ in Links(body).entries if url and re.fullmatch(r"/library/20[2-9]\d\.html", url)]
    if not years:
        raise ValueError("Missing East REINS monthly archive")
    return EAST + max(years)


def east_links(body):
    links = {}
    for url, label in Links(body).entries:
        match = re.fullmatch(r"/pdf/trend/mw/(Z?MW)_(20\d\d)(\d\d)data\.pdf", url or "")
        if match:
            kind, year, month = match.groups()
            doc = f"{kind}:{year}-{month}"
            if doc in links or EAST + url != east_url(doc):
                raise ValueError("Ambiguous East REINS report")
            links[doc] = EAST + url
        elif label in ("データ", "全国版") and url and "mw/" in url:
            raise ValueError("Unexpected East REINS archive link")
    if not links:
        raise ValueError("No East REINS reports")
    return links


def east_latest(index, listing):
    page = east_year(index)
    links = east_links(listing(page))
    latest = max(key.split(":")[1] for key in links)
    if not page.endswith(latest[:4] + ".html") or any(f"{k}:{latest}" not in links for k in ("MW", "ZMW")):
        raise RetrySource("East REINS editions are not aligned")
    return {doc: url for doc, url in links.items() if doc.endswith(latest)}


def pdf_text(body):
    if not body.startswith(b"%PDF-") or not 0 < len(body) <= 16 * 1024 ** 2:
        raise ValueError("Invalid regional report")
    result = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", "-", "-"], input=body,
                            capture_output=True, timeout=60, check=True)
    if len(result.stdout) > 10_000_000:
        raise ValueError("Oversized regional table")
    return normalize("NFKC", result.stdout.decode("utf8")).replace("−", "-")


def values(kind, fields, *, counts_only=False):
    if not fields or not re.fullmatch(r"\d{1,3}(?:,\d{3})*|\d+", fields[0]):
        raise ValueError("Invalid regional count")
    count = int(fields[0].replace(",", ""))
    result = dict.fromkeys(METRICS)
    result["count"] = count
    if count == 0 or counts_only or (count == 1 and not "".join(fields[2:]).strip("-")):
        return result
    # The source omits year-on-year / month-on-month cells following a zero.
    # Never shift a price into an adjacent percentage column.
    size = 11 if kind == "land" else 12
    if len(fields) == size - 4:  # no year-on-year values throughout the row
        fields = [fields[0], "-", fields[1], "-", fields[2], fields[3], "-",
                  fields[4], fields[5], "-", *fields[6:]]
    elif len(fields) == size - 3:  # no month-on-month values
        fields = [*fields[:4], "-", *fields[4:6], "-", *fields[6:8], "-", *fields[8:]]
    if len(fields) != size:
        raise ValueError(f"Unrecognized {kind} market columns: {len(fields)}")

    def number(index):
        text = fields[index]
        if text in {"-", "–", "―"}:
            return None
        if not re.fullmatch(r"(?:\d{1,3}(?:,\d{3})*|\d+)(?:\.\d+)?", text):
            raise ValueError("Invalid market number")
        return float(text.replace(",", ""))
    result["priceManYen"] = number(2 if kind == "house" else 5)
    if kind != "house":
        result["unitManYenM2"] = number(2)
    if kind != "land":
        result["ageYears"] = number(-1)
    return result


def block_rows(block, through, kind, *, east, counts_only=False):
    lines = [line.strip() for line in block.splitlines() if line.strip()]
    heading = compact("".join(lines[1:4])).replace("年/月", "").replace("年月", "")
    expected = HEADERS["house" if counts_only else kind]
    if not heading.startswith(expected) or "(万円)" not in heading:
        raise ValueError(f"{through}: unexpected {kind} metric heading at {lines[0]}")
    matches = [line.split() for line in lines[1:] if re.match(
        r"^(?:\d{2}/)?\d{2}\s+" if east else r"^\d{4}年\d{2}月\s+", line)]
    if len(matches) != 13:
        raise ValueError(f"{through}: {len(matches)} rows at {lines[0]}")
    result = []
    for i, (label, *fields) in enumerate(matches):
        month = shift(through, i - 12)
        expected = month.replace("-", "年") + "月"
        if east:
            expected = month[2:].replace("-", "/") if i == 0 or month.endswith("-01") else month[-2:]
        if label != expected:
            raise ValueError(f"Expected {expected}, found {label}")
        result.append({"month": month, **values(kind, fields, counts_only=counts_only)})
    return result


def parse_west(through, body):
    text = pdf_text(body)
    groups = re.split(r"(?m)^(?=(?:中古戸建住宅\(土地面積50m2以上500m2未満\)|中古マンション\(専有面積350m2未満\)|土地\(面積50m2以上500m2未満\))レポート)",
                      text.replace("\f", "\n"))
    if len(groups) != 4:
        raise ValueError("Missing West REINS report sections")
    rows = []
    for group, kind, title in zip(groups[1:], ("house", "condo", "land"), ("中古戸建住宅", "中古マンション", "土地"), strict=True):
        heading, *blocks = group.split("○")
        if not heading.startswith(title) or "成約状況" not in heading:
            raise ValueError("Unexpected West REINS section")
        seen = set()
        for block in blocks:
            name = block.splitlines()[0].strip()
            if name in seen or name not in WEST_NAMES:
                raise ValueError("Unknown or duplicate West REINS area")
            seen.add(name)
            # The Miyazaki condominium heading in the source lists detached-house
            # columns. Only the count is unambiguous until the heading is corrected.
            only_count = (kind == "condo" and name == "宮崎県"
                          and HEADERS["house"] in compact(block.splitlines()[1]))
            for row in block_rows(block, through, kind, east=False, counts_only=only_count):
                rows.append({"areaCode": WEST_NAMES[name], "areaName": name, "propertyType": kind,
                             "stage": "contract", **row})
        if seen != WEST_NAMES.keys():
            raise ValueError("Missing West REINS areas")
    return rows


def rolling(rows):
    """Emit independent three-month means. Keep no individual monthly source rows."""
    for i in range(2, len(rows)):
        window = rows[i-2:i+1]
        record = {"month": rows[i]["month"]}
        for metric in METRICS:
            nums = [r[metric] for r in window]
            precision = Decimal("0.1" if metric == "count" else "0.01")
            record[metric] = None if None in nums else float(
                (sum(Decimal(str(n)) for n in nums) / 3).quantize(precision, rounding=ROUND_HALF_UP))
        yield record


def parse_east(doc, body):
    kind, month = doc.split(":")
    nation = kind == "ZMW"
    pages = pdf_text(body).split("\f")
    if ("全国版" in pages[0]) != nation or "Market Watch" not in pages[0]:
        raise ValueError("Unexpected East REINS edition")
    tables = {}
    active = None
    for page in pages[1:]:
        title = compact(page[:180]).split("○")[0]
        if "レポート" in title:
            active = None
            group = next((key for key, marker in (("condo", "中古マンションレポート"),
                         ("house", "中古戸建住宅レポート"), ("land", "土地レポート" if nation
                          else "土地(面積100~200m2)レポート")) if marker in title), None)
            district = "3.地域別概況" in title and not nation
            if group and (district or ("1.都道府県別概況" if nation else "1.首都圏・都県別概況") in title):
                stage = next((value for label, value in STAGES.items() if label in title), None)
                if not stage or (group, stage, district) in tables:
                    raise ValueError("Ambiguous East REINS section")
                active = tables[group, stage, district] = []
        if active is not None:
            active.append(page)
    expected = {(g, s, False) for g in ("condo", "house", "land") for s in STAGES.values()}
    if not nation:
        expected.update((g, s, True) for g in ("condo", "house") for s in STAGES.values())
    if tables.keys() != expected:
        raise ValueError(f"East REINS section mismatch: {expected ^ tables.keys()}")
    result = []
    for (group, stage, district), pages in tables.items():
        names = PREFECTURE_CODES if nation else LOCAL if district else METRO
        seen = set()
        for block in "\n".join(pages).split("○")[1:]:
            label = compact(block.splitlines()[0]).split("(")[0]
            if label in seen or label not in names:
                raise ValueError(f"Unknown or duplicate East REINS market: {label}")
            seen.add(label)
            rows = block_rows(block, month, group, east=True)
            result.extend({"areaCode": names[label], "areaName": label, "propertyType": group,
                           "stage": stage, **row} for row in rolling(rows))
        skip = {"東京都都心3区"} if district and group == "house" else set()
        if seen != names.keys() - skip:
            raise ValueError(f"Unexpected East REINS coverage for {group} {stage}: {seen ^ (names.keys() - skip)}")
    return result
