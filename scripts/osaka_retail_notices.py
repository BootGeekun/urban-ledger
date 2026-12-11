"""Read the Osaka Prefecture FY2026 register of new large-store notices."""

from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser
import re
import unicodedata
from urllib.parse import urljoin, urlsplit

SOURCE_ID = "osaka-retail-new-fy2026"
SOURCE_URL = "https://www.pref.osaka.lg.jp/o110060/shogyoshien/daikibokouritenpo/08-5-1.html"
FISCAL_YEAR = 2026
TITLE = "令和8年度新設(5条1項関係)届出状況"
HEADERS = (
    "店舗の名称・所在地", "届出日", "届出概要、縦覧期間等", "縦覧書類",
    "説明会開催日時・会場", "市町村・住民等の意見の概要", "府意見",
)
EMPTY_MARKERS = {"届出なし", "該当なし", "届出はありません。", "該当する届出はありません。"}
OPINIONS = {"審査中", "なし", "あり", "意見なし", "意見あり"}


def normalized(text):
    return " ".join(text.split())


@dataclass
class Cell:
    tag: str
    span: str
    parts: list = field(default_factory=list)
    links: list = field(default_factory=list)

    @property
    def text(self):
        return normalized("".join(self.parts))


class NoticePage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.headings = []
        self.updates = []
        self.tables = []
        self.table = self.row = self.cell = self.block = None
        self.parts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "h1" or (tag == "p" and attrs.get("id") == "tmp_update"):
            self.block = tag
            self.parts = []
        if tag == "table":
            if self.table is not None:
                raise ValueError("届出表に入れ子のテーブルがあります")
            self.table = []
        elif tag == "tr" and self.table is not None:
            if self.row is not None:
                raise ValueError("届出表の行が閉じていません")
            self.row = []
        elif tag in {"th", "td"} and self.row is not None:
            if self.cell is not None or attrs.get("rowspan", "1") != "1":
                raise ValueError("届出表の列構成が変わりました")
            self.cell = Cell(tag, attrs.get("colspan", "1"))
        elif self.cell is not None:
            if tag in {"p", "br"}:
                self.cell.parts.append("\n")
            elif tag == "a":
                self.cell.links.append(attrs.get("href", ""))

    def handle_data(self, data):
        if self.block:
            self.parts.append(data)
        if self.cell is not None:
            self.cell.parts.append(data)

    def handle_endtag(self, tag):
        if tag == self.block:
            values = self.headings if tag == "h1" else self.updates
            values.append(normalized("".join(self.parts)))
            self.block = None
        if self.cell is not None and tag == self.cell.tag:
            self.row.append(self.cell)
            self.cell = None
        elif tag == "p" and self.cell is not None:
            self.cell.parts.append("\n")
        elif tag == "tr" and self.row is not None:
            if self.cell is not None:
                raise ValueError("届出表のセルが閉じていません")
            self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            if self.row is not None:
                raise ValueError("届出表の行が閉じていません")
            self.tables.append(self.table)
            self.table = None


def summary_url(cell):
    pdfs = set()
    for href in cell.links:
        url = urljoin(SOURCE_URL, href)
        parts = urlsplit(url)
        if not parts.path.lower().endswith(".pdf"):
            continue
        if (parts.scheme != "https" or parts.netloc != "www.pref.osaka.lg.jp"
                or parts.query or parts.fragment or not re.fullmatch(r"/documents/[0-9]+/[^/]+\.pdf", parts.path, re.I)):
            raise ValueError("届出概要のPDFリンクが大阪府公式サイトの形式と異なります")
        pdfs.add(url)
    if len(pdfs) != 1 or "届出概要" not in cell.text:
        raise ValueError("届出概要のPDFを一意に確認できません")
    return pdfs.pop()


def parse_notice(row, positions):
    if len(row) != len(HEADERS) or any(cell.tag != "td" or cell.span != "1" for cell in row):
        raise ValueError("届出表のデータ行の列構成が変わりました")
    identity = row[positions["店舗の名称・所在地"]]
    lines = [normalized(part) for part in "".join(identity.parts).splitlines() if part.strip()]
    if len(lines) != 2:
        raise ValueError("店舗名と所在地を一意に確認できません")
    name, address = lines
    address = address.removeprefix("大阪府").lstrip()
    municipality = re.match(r"(?:[^0-9市\s]+郡\s*[^0-9\s]+?[町村]|[^0-9\s]+?市)", address)
    if municipality is None:
        raise ValueError("店舗所在地の市町村を確認できません")
    filed = unicodedata.normalize("NFKC", row[positions["届出日"]].text)
    match = re.fullmatch(r"令和\s*(\d{1,2})年\s*(\d{1,2})月\s*(\d{1,2})日", filed)
    if match is None:
        raise ValueError("届出日を確認できません")
    year, month, day = map(int, match.groups())
    filed_on = date(2018 + year, month, day)
    if not date(FISCAL_YEAR, 4, 1) <= filed_on < date(FISCAL_YEAR + 1, 4, 1):
        raise ValueError("届出日が令和8年度の範囲外です")
    opinion = row[positions["府意見"]].text
    if opinion not in OPINIONS:
        raise ValueError("府意見欄の状態を確認できません")
    return address, {
        "storeName": name,
        "municipality": municipality.group(),
        "filedOn": filed_on.isoformat(),
        "prefecturalOpinion": opinion,
        "summaryUrl": summary_url(row[positions["届出概要、縦覧期間等"]]),
    }


def extract(body: bytes) -> tuple[dict, str | None]:
    """Return the listed notices and the displayed page update date."""
    page = NoticePage()
    page.feed(body.decode("utf-8-sig"))
    page.close()
    titles = [unicodedata.normalize("NFKC", value).replace(" ", "") for value in page.headings]
    if titles != [TITLE] or page.table is not None:
        raise ValueError("大阪府の令和8年度新設届出ページを確認できません")
    tables = [
        rows for rows in page.tables if rows and len(rows[0]) == len(HEADERS)
        and {cell.text for cell in rows[0]} == set(HEADERS)
        and all(cell.tag == "th" and cell.span == "1" for cell in rows[0])
    ]
    if len(tables) != 1:
        raise ValueError("店舗の新設届出表を一意に確認できません")
    headers, *rows = tables[0]
    positions = {cell.text: column for column, cell in enumerate(headers)}
    if len(rows) == 1 and len(rows[0]) == 1:
        cell = rows[0][0]
        if cell.tag == "td" and cell.span == str(len(HEADERS)) and cell.text in EMPTY_MARKERS:
            rows = []
        else:
            raise ValueError("新設届出表の空欄を確認してください")
    elif not rows:
        raise ValueError("新設届出表に行がなく、届出なしの明記がありません")

    notices = {}
    for row in rows:
        address, notice = parse_notice(row, positions)
        key = notice["filedOn"], notice["storeName"], address
        if key in notices and notices[key] != notice:
            raise ValueError("同名・同日・同所在地の届出行の内容が一致しません")
        notices[key] = notice

    updated_on = None
    if page.updates:
        match = re.fullmatch(r"更新日\s*[:：]\s*(\d{4})年(\d{1,2})月(\d{1,2})日", page.updates[0])
        if len(page.updates) != 1 or match is None:
            raise ValueError("大阪府ページの表示更新日を確認できません")
        updated_on = date(*map(int, match.groups())).isoformat()

    return {"fiscalYear": FISCAL_YEAR, "notices": [notices[key] for key in sorted(notices)]}, updated_on
