"""Read Shinshiro City's asking prices for residential lots in Chojabira."""

import csv
from html.parser import HTMLParser
from io import StringIO
import json
import re

from sale_offer_terms import FETCH_LIMIT, check_page, normalized


URL = (
    "https://opendata-east-mikawa.jp/sites/default/files/resources/"
    "%E9%95%B7%E8%80%85%E5%B9%B3%E5%9B%A3%E5%9C%B0%E5%88%86%E8%AD%B2%E4%BE%A1%E6%A0%BC%E8%A1%A8.csv"
)
SOURCE = "https://opendata-east-mikawa.jp/node/2877"
CONFIRM_URL = "https://www.city.shinshiro.lg.jp/kurashi/jyutaku-tochi/takuchi-bunjyo/cyojyahira.html"
ATTRIBUTION = "新城市 作手高原宅地分譲（長者平団地）"
TERMS = "https://creativecommons.org/licenses/by/4.0/deed.ja"
CATALOG_LICENSE = "https://creativecommons.org/licenses/by/4.0/legalcode.ja"
CATALOG_TERMS = (
    "https://opendata-east-mikawa.jp/Open-Data-HIGASHI-MIKAWA-"
    "%E5%88%A9%E7%94%A8%E8%A6%8F%E7%B4%84"
)
DATASET_ID = "165086b4-b991-4296-ac3e-28325650531b"
DATASET_API = f"https://opendata-east-mikawa.jp/api/3/action/package_show?id={DATASET_ID}"
GENERAL_API = "https://opendata-east-mikawa.jp/API"
PRICE_TABLE_ID = "a11217c7-367b-4037-a6c8-54039f6bcc74"
REUSE_CLAUSES = (
    "第９条 コンテンツの二次利用における出所の表示は、利用する対象データを含む"
    "（１）コンテンツの作成者欄に記載する団体名、（２）コンテンツの名称及び"
    "（３）コンテンツのURLを記載してください。CCライセンスの適用外の数値データ、"
    "簡単な表・グラフ等のデータについても、できれば、出所の表示をお願いします。",
    "（１）東三河８市町村は、データの所有権その他の財産権は放棄しない。利用のみ自由とする。"
    "（２）データの利用に際し、原則東三河８市町村への承諾、利用料は不要とする。"
    "（３）データの利用によって、他の人権を損なったり、安全を脅かしたりしないこと。"
    "（４）不法行為及び公序良俗に反する行為にデータの利用をしないこと。",
    "（１）データを利用の際には、クレジット（データ名や著作権者名など）の表示をすること。"
    "（２）ライセンスのＵＲＬは必ず文字で記載しなければならないものではなく、"
    "該当部分にハイパーリンクを貼る等の方法によることもできる。",
)
AREA = "23221"
KIND = "land"
END = None

CSV_FIELDS = ("宅地番号", "面積（㎡）", "分譲価格（円）")
HTML_FIELDS = ("宅地番号", "面積(平方メートル)", "分譲価格(円)")
OFFER_FIELDS = {"id", "areaSqm", "priceYen", "status"}


def check_terms(fetch) -> None:
    check_page(fetch, SOURCE, "長者平団地のカタログ", links=(
        (CATALOG_LICENSE, "CC BY 4.0 （表示）"), (CATALOG_TERMS, "利用規約"), (DATASET_API, "API"),
        (GENERAL_API, "API"),
    ))
    check_page(fetch, CATALOG_TERMS, "東三河オープンデータ利用規約", clauses=REUSE_CLAUSES)

    try:
        metadata = json.loads(fetch(DATASET_API, FETCH_LIMIT))
        dataset, = metadata["result"]
        resource, = (item for item in dataset["resources"] if item["id"] == PRICE_TABLE_ID)
        publishers = {group["title"] for group in dataset["groups"]}
        if (
            metadata["success"] is not True or dataset["id"] != DATASET_ID
            or dataset["url"] != SOURCE or dataset["state"] != "Active"
            or normalized(dataset["title"]) != normalized(ATTRIBUTION) or publishers != {"新城市"}
            or dataset["license_title"] != CATALOG_LICENSE
            or resource["url"] != URL or resource["state"] != "Active"
            or resource["name"] != "長者平団地分譲価格表" or resource["mimetype"] != "text/csv"
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("新城市の分譲価格表の出典、CSVリンクまたはライセンスが変わりました。") from error


def validate(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("長者平団地の分譲区画がありません。")

    seen = set()
    for row in rows:
        if not isinstance(row, dict) or row.keys() != OFFER_FIELDS:
            raise ValueError("長者平団地の分譲区画の項目が一致しません。")
        lot_id, area, price = row["id"], row["areaSqm"], row["priceYen"]
        if not isinstance(lot_id, str) or not re.fullmatch(r"[1-9][0-9]{0,62}", lot_id):
            raise ValueError("長者平団地の宅地番号が不正です。")
        if lot_id in seen:
            raise ValueError("長者平団地の宅地番号が重複しています。")
        seen.add(lot_id)
        if (
            not isinstance(area, str)
            or not re.fullmatch(r"(?:0|[1-9][0-9]{0,7})\.[0-9]{2}", area)
            or area == "0.00"
        ):
            raise ValueError("長者平団地の面積は正の平方メートル値を指定してください。")
        if type(price) is not int or not 0 < price < 10**15:
            raise ValueError("長者平団地の分譲価格は正の円整数を指定してください。")
        if row["status"] != "listed":
            raise ValueError("長者平団地の掲載状態が不正です。")


def offer(lot_id, area, price):
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,7})(?:\.[0-9]{1,2})?", area):
        raise ValueError("長者平団地の分譲価格表の面積が不正です。")
    if not re.fullmatch(r"[0-9]{1,15}", price):
        raise ValueError("長者平団地の分譲価格表の分譲価格が不正です。")
    whole, _, fraction = area.partition(".")
    return {
        "id": lot_id,
        "areaSqm": f"{whole}.{fraction.ljust(2, '0')}",
        "priceYen": int(price),
        "status": "listed",
    }


def parse(body: bytes) -> list[dict]:
    rows = []
    try:
        reader = csv.reader(StringIO(body.decode("utf-8-sig"), newline=""), strict=True)
        if tuple(next(reader, ())) != CSV_FIELDS:
            raise ValueError("長者平団地の分譲価格表の見出しが一致しません。")
        for fields in reader:
            if len(fields) != len(CSV_FIELDS):
                raise ValueError("長者平団地の分譲価格表の列数が一致しません。")
            rows.append(offer(*fields))
    except (UnicodeDecodeError, csv.Error) as error:
        raise ValueError("長者平団地の分譲価格表をCSVとして読み取れません。") from error

    validate(rows)
    return rows


class _PriceTables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.table = self.row = self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            if self.table is not None:
                raise ValueError("新城市の掲載ページで入れ子の表を検出しました。")
            self.table = []
        elif tag == "tr" and self.table is not None:
            if self.row is not None:
                raise ValueError("新城市の掲載ページの表の行が閉じていません。")
            self.row = []
        elif tag in {"th", "td"} and self.row is not None:
            if self.cell is not None:
                raise ValueError("新城市の掲載ページの表の列が閉じていません。")
            self.cell = []
        elif tag == "br" and self.cell is not None:
            self.cell.append(" ")

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in {"th", "td"} and self.cell is not None:
            self.row.append("".join(self.cell).strip())
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if self.cell is not None:
                raise ValueError("新城市の掲載ページの表の列が閉じていません。")
            self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            if self.row is not None:
                raise ValueError("新城市の掲載ページの表の行が閉じていません。")
            if self.table and tuple("".join(field.split()) for field in self.table[0]) == HTML_FIELDS:
                self.tables.append(self.table[1:])
            self.table = None


def confirm(body: bytes, rows) -> None:
    validate(rows)
    parser = _PriceTables()
    try:
        parser.feed(body.decode("utf-8-sig"))
        parser.close()
    except UnicodeDecodeError as error:
        raise ValueError("新城市の掲載ページをHTMLとして読み取れません。") from error

    if parser.table is not None or len(parser.tables) != 1:
        raise ValueError("新城市の掲載ページで分譲価格表を一つ確認できません。")

    confirmed = []
    for fields in parser.tables[0]:
        if len(fields) != len(HTML_FIELDS):
            raise ValueError("新城市の掲載ページの分譲価格表の列数が一致しません。")
        lot_id, area, price = fields
        if "," in price and not re.fullmatch(r"[0-9]{1,3}(?:,[0-9]{3})+", price):
            raise ValueError("新城市の掲載ページの分譲価格の桁区切りが不正です。")
        confirmed.append(offer(lot_id, area, price.replace(",", "")))

    validate(confirmed)
    if {row["id"]: row for row in rows} != {row["id"]: row for row in confirmed}:
        raise ValueError("長者平団地のCSVと新城市の掲載ページで分譲価格表が一致しません。")
