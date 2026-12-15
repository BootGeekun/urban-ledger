"""Read the published asking prices for one Osaka City first-come sale."""

from datetime import date
import re
import unicodedata

from osaka_retail_notices import NoticePage
from sale_offer_terms import check_page


URL = "https://www.city.osaka.lg.jp/keiyakukanzai/page/0000689344.html"
SOURCE = "https://www.city.osaka.lg.jp/sangyo/category/3048-2-2-0-0-0-0-0-0-0.html"
TERMS = "https://www.city.osaka.lg.jp/main/site_policy/0000000124.html#1"
OVERVIEW = "https://www.city.osaka.lg.jp/main/site_policy/0000000160.html"
TITLE = "先着順による市有不動産の売払い実施要領（令和8年10月16日契約管財局入札実施分）"
ATTRIBUTION = f"大阪市契約管財局「{TITLE}」（大阪市阿倍野区の居宅）"
AREA = "27119"
KIND = "condo"
END = "2026-12-28"  # The application deadline is a calendar date in Japan.

HEADERS = (
    "物件番号", "所在地(住居表示・建物の名称)", "専有面積(m2)",
    "建物の種類", "建物概要", "売払価格(円)", "申込状況",
)
REGISTERED_AREAS = {"2": "70.38", "3": "70.66", "4": "72.38"}
WAREHOUSE_IDS = {"7", "8", "9", "10"}
STATES = {
    "受付中": "open",
    "受付終了": "closed",
    "申込あり": "closed",
    "申込みあり": "closed",
    "掲載中": "listed",
}
FIELDS = {"id", "areaSqm", "priceYen", "status"}
AREA_PATTERN = re.compile(r"([1-9][0-9]{0,4}\.[0-9]{2})\s*\(登記\)\s*[1-9][0-9]{0,4}\.[0-9]{2}\s*\(壁芯\)")
PRICE_PATTERN = re.compile(r"[1-9][0-9]{0,14}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,4}")
REUSE_CLAUSES = (
    "当ホームページで公開している情報（以下「コンテンツ」といいます。）は、どなたでも以下の1）～7）に従って、"
    "複製、公衆送信、翻訳・変形等の翻案等、自由に利用できます。商用利用も可能です。また、数値データ、"
    "簡単な表・グラフ等は著作権の対象ではありませんので、これらについては本利用ルールの適用はなく、自由に利用できます。",
    "ア コンテンツを利用する際は出典を記載してください。出典の記載方法は以下のとおりです。",
    "イ コンテンツを編集・加工等して利用する場合は、上記出典とは別に、編集・加工等を行ったことを記載してください。"
    "なお、編集・加工した情報を、あたかも大阪市が作成したかのような態様で公表・利用してはいけません。",
    "イ 具体的かつ合理的な根拠の説明とともに、別の利用ルールの適用を明示しているコンテンツ",
    "ウ 本利用ルールは、クリエイティブ・コモンズ・ライセンスの表示4.0 国際"
    "（https://creativecommons.org/licenses/by/4.0/legalcode.jaに規定される著作権利用許諾条件。"
    "以下「CC BY」といいます。）と互換性があり、本利用ルールが適用されるコンテンツは"
    "CC BYに従うことでも利用することができます。",
)


def check_terms(fetch) -> None:
    check_page(fetch, SOURCE, "大阪市の先着順募集一覧", links=((URL, TITLE), (OVERVIEW, "掲載データを使う")))
    check_page(fetch, OVERVIEW, "大阪市の掲載データ利用案内", links=((TERMS, "ページ「著作権」"),))
    check_page(fetch, TERMS, "大阪市の著作権・免責", clauses=REUSE_CLAUSES)


def normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).split())


def validate(rows: list[dict]) -> None:
    """Check the complete set of public observations without reading the source page."""
    if not isinstance(rows, list) or len(rows) != len(REGISTERED_AREAS):
        raise ValueError("大阪市の募集で観測する居宅は固定の3件です")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or row.keys() != FIELDS:
            raise ValueError("大阪市の売払価格の公開項目が一致しません")
        property_id = row["id"]
        if not isinstance(property_id, str) or property_id not in REGISTERED_AREAS or property_id in seen:
            raise ValueError("大阪市の居宅の物件番号が想定と異なります")
        if row["areaSqm"] != REGISTERED_AREAS[property_id]:
            raise ValueError("大阪市の居宅の登記面積が想定と異なります")
        price = row["priceYen"]
        if type(price) is not int or not 0 < price < 10**15:
            raise ValueError("大阪市の居宅の売払価格が正の整数ではありません")
        if row["status"] not in STATES.values():
            raise ValueError("大阪市の居宅の申込状況を確認できません")
        seen.add(property_id)


class SalePage(NoticePage):
    """Screen for new conditions on this particular offer in addition to the general site rules."""

    def __init__(self):
        super().__init__()
        self.fragments = []

    def handle_data(self, data):
        self.fragments.append(data)
        super().handle_data(data)

    def check_offer(self):
        text = normalized("".join(self.fragments)).replace(" ", "")
        deadline = date.fromisoformat(END)
        weekday = "月火水木金土日"[deadline.weekday()]
        closing = f"令和{deadline.year - 2018}年{deadline.month}月{deadline.day}日({weekday}曜日)まで"
        period = "令和8年10月22日(木曜日)から" + closing
        if period not in text:
            raise ValueError("大阪市の申込受付期間が変更されました")
        # The site also labels individual attachments. Their licences do not grant
        # separate permission to copy the offer table. Hold unfamiliar notices.
        text = text.replace("CC(クリエイティブコモンズ)ライセンスにおけるCC-BY4.0で提供いたします。", "")
        if re.search(r"転載|転用|複製|再配布|再利用|二次利用|商用利用|営利目的|利用条件|利用ルール|著作権|ライセンス|CC-?BY", text):
            raise ValueError("大阪市の個別の利用条件を再確認してください")


def parse(body: bytes) -> list[dict]:
    """Extract price, registered floor area and application status from the listing table."""
    page = SalePage()
    try:
        page.feed(body.decode("utf-8-sig"))
        page.close()
    except (UnicodeError, ValueError, AssertionError):
        raise ValueError("大阪市の募集HTMLの表構造を確認できません") from None

    page.check_offer()
    if [normalized(title) for title in page.headings] != [normalized(TITLE)] or page.table is not None:
        raise ValueError("大阪市の令和8年10月16日入札実施分の募集ページを確認できません")
    tables = [
        table for table in page.tables if table
        and tuple(normalized(cell.text) for cell in table[0]) == HEADERS
        and all(cell.tag == "th" and cell.span == "1" for cell in table[0])
    ]
    if len(tables) != 1:
        raise ValueError("大阪市の物件概要の表を一意に確認できません")

    properties = []
    seen = set()
    for row in tables[0][1:]:
        if len(row) != len(HEADERS) or any(cell.tag != "td" or cell.span != "1" for cell in row):
            raise ValueError("大阪市の物件概要の行構成が変わりました")
        property_id, address, area, use, _, price, status = (normalized(cell.text) for cell in row)
        if property_id in seen:
            raise ValueError("大阪市の物件番号が重複しています")
        seen.add(property_id)
        if property_id in WAREHOUSE_IDS and use == "倉庫":
            continue
        if property_id not in REGISTERED_AREAS or use != "居宅" or not address.startswith("阿倍野区"):
            raise ValueError("大阪市の物件番号、用途または対象地域が想定と異なります")
        floor_area = AREA_PATTERN.fullmatch(area)
        if floor_area is None or PRICE_PATTERN.fullmatch(price) is None or status not in STATES:
            raise ValueError("大阪市の居宅の面積、売払価格または申込状況を確認できません")
        properties.append({
            "id": property_id, "areaSqm": floor_area[1],
            "priceYen": int(price.replace(",", "")), "status": STATES[status],
        })

    validate(properties)
    return sorted(properties, key=lambda item: item["id"])
