"""Read the MLIT index of certified private urban regeneration plans."""

from datetime import date
import re
import unicodedata
from urllib.parse import urljoin, urlsplit

from lxml import etree, html

SOURCE = "mlit-urban-certifications"
INDEX_URL = "https://www.mlit.go.jp/toshi/crd_machi_tk_000016.html"
SOURCES = {
    SOURCE: {
        "url": INDEX_URL,
        "project": "認定民間都市再生事業計画一覧",
        "publisher": "国土交通省",
        "areaCodes": [],
    }
}

_PREFECTURE_CODES = {
    "北海道": "01000", "青森県": "02000", "岩手県": "03000", "宮城県": "04000", "秋田県": "05000",
    "山形県": "06000", "福島県": "07000", "茨城県": "08000", "栃木県": "09000", "群馬県": "10000",
    "埼玉県": "11000", "千葉県": "12000", "東京都": "13000", "神奈川県": "14000", "新潟県": "15000",
    "富山県": "16000", "石川県": "17000", "福井県": "18000", "山梨県": "19000", "長野県": "20000",
    "岐阜県": "21000", "静岡県": "22000", "愛知県": "23000", "三重県": "24000", "滋賀県": "25000",
    "京都府": "26000", "大阪府": "27000", "兵庫県": "28000", "奈良県": "29000", "和歌山県": "30000",
    "鳥取県": "31000", "島根県": "32000", "岡山県": "33000", "広島県": "34000", "山口県": "35000",
    "徳島県": "36000", "香川県": "37000", "愛媛県": "38000", "高知県": "39000", "福岡県": "40000",
    "佐賀県": "41000", "長崎県": "42000", "熊本県": "43000", "大分県": "44000", "宮崎県": "45000",
    "鹿児島県": "46000", "沖縄県": "47000",
}
_ERA_OFFSETS = {"令和": 2018, "平成": 1988, "昭和": 1925}
_DATE = re.compile(r"(令和|平成|昭和)(元|[0-9０-９]+)年\s*([0-9０-９]+)月\s*([0-9０-９]+)日")
_HEADERS = ["認定番号", "認定民間都市再生事業の名称", "ビル名・愛称等", "都市再生緊急整備地域", "認定日"]


def _text(element):
    return " ".join(" ".join(element.itertext()).split())


def _date(value):
    match = _DATE.fullmatch(unicodedata.normalize("NFKC", value).strip())
    if match is None:
        raise ValueError(f"認定日を確認できません: {value}")
    era, year, month, day = match.groups()
    return date(_ERA_OFFSETS[era] + (1 if year == "元" else int(year)), int(month), int(day)).isoformat()


def _dates(cell):
    # Keep line breaks semantically separate: the later date rows are explicitly marked as changes.
    pieces = [" ".join(unicodedata.normalize("NFKC", part).split()) for part in cell.xpath(".//text()")]
    text = " ".join(part for part in pieces if part)
    matches = list(_DATE.finditer(text))
    if not matches:
        raise ValueError("認定日の記載がありません")
    certified = _date(matches[0].group(0))
    changed = []
    for match in matches[1:]:
        after = text[match.end():]
        if not re.match(r"\s*変更", after):
            raise ValueError("認定日欄の複数日付の意味を確認できません")
        changed.append(_date(match.group(0)))
    return certified, changed


def _official_link(href):
    joined = urlsplit(urljoin(INDEX_URL, href))
    # The legacy MLIT register contains HTTP links. Upgrade only the exact official host.
    if joined.scheme == "http" and joined.netloc in {"www.mlit.go.jp", "mlit.go.jp"}:
        joined = joined._replace(scheme="https")
    url = joined
    if url.scheme != "https" or url.netloc not in {"www.mlit.go.jp", "mlit.go.jp"} or url.query or url.fragment:
        raise ValueError(f"国土交通省のリンクではありません: {href}")
    return url.geturl()


def rows(body):
    body.decode("utf-8-sig")
    try:
        tree = html.fromstring(body, parser=html.HTMLParser(encoding="utf-8"))
    except (etree.ParserError, ValueError) as error:
        raise ValueError("国土交通省の認定一覧HTMLを読み取れません") from error
    headings = [" ".join(unicodedata.normalize("NFKC", _text(h)).split()) for h in tree.xpath("//h3|//h4")]
    if not any("認定民間都市再生事業計画一覧" in value for value in headings):
        raise ValueError("認定民間都市再生事業計画一覧を確認できません")
    tables = []
    for table in tree.xpath("//table"):
        table_rows = table.xpath(".//tr")
        if table_rows:
            header = [re.sub(r"\s+", "", _text(cell)) for cell in table_rows[0].xpath("./th|./td")]
            if header == _HEADERS:
                tables.append(table_rows)
    if len(tables) != 1:
        raise ValueError("認定事業の一覧表を一意に確認できません")
    records = []
    seen = set()
    for row in tables[0][1:]:
        cells = row.xpath("./th|./td")
        if len(cells) != 5:
            raise ValueError("認定一覧の列構成が変わりました")
        number = _text(cells[0])
        if not re.fullmatch(r"[0-9]+", number):
            raise ValueError(f"認定番号が不明です: {number}")
        identifier = str(int(number))
        if identifier in seen:
            raise ValueError(f"認定番号 {identifier} が重複しています")
        seen.add(identifier)

        title = _text(cells[1])
        if not title:
            raise ValueError(f"認定番号 {identifier} の事業名が空欄です")
        alias = _text(cells[2])
        region = _text(cells[3])
        if not region:
            raise ValueError(f"認定番号 {identifier} の所在地・地域が空欄です")
        certified_on, changed_on = _dates(cells[4])
        record = {
            "id": identifier,
            "title": title,
            "region": region,
            "certifiedOn": certified_on,
            "changedOn": changed_on,
            "url": INDEX_URL,
        }
        if alias and alias != title:
            record["aliases"] = [alias]
        area_codes = sorted({code for prefecture, code in _PREFECTURE_CODES.items() if prefecture in region})
        if area_codes:
            record["areaCodes"] = area_codes
        links = cells[1].xpath(".//a[@href]")
        if len(links) > 1:
            raise ValueError(f"認定番号 {identifier} の事業資料リンクを一意に確認できません")
        if links:
            source_link = _official_link(links[0].get("href"))
            record["sourceLinks"] = [source_link]
            if urlsplit(source_link).path.lower().endswith(".pdf"):
                record["documents"] = [{"title": title, "url": source_link}]
        records.append(record)
    if not records:
        raise ValueError("認定一覧に事業がありません")
    return records


def collect(source, get):
    if source not in SOURCES:
        raise ValueError(f"未登録の出典です: {source}")
    return rows(get(SOURCES[source]["url"]))
