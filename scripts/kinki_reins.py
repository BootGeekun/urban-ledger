"""Read Kinki REINS monthly Excel tables in a private workspace, without executing formulas."""

from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from html.parser import HTMLParser
from io import BytesIO
import re
from unicodedata import normalize
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from publish_housing_rent import read_xml, REL_NS, XLSX_NS


ARCHIVE = "https://www.kinkireins.or.jp/monthlyreport/"
UPLOAD = "https://www.kinkireins.or.jp/webkanri/kanri/wp-content/uploads/"
CREDIT = "公益社団法人近畿圏不動産流通機構「マンスリーレポート」"
FIRST_ISSUE = "2024-04"  # Start of consecutive Excel issues in the archive.
TITLE = re.compile(r"No([0-9]+)(20[0-9]{2})年([0-9]{1,2})月号")
PREFECTURES = "近畿圏 滋賀県 京都府 大阪府 兵庫県 奈良県 和歌山県".split()
BLOCKS = """大阪市 大阪市内中心6区 大阪市内18区 大阪府北部 大阪府東部 堺市全域 大阪府南部 神戸市
神戸市内中心3区 神戸市内6区 兵庫県阪神間北部 兵庫県阪神間南部 兵庫県西部 京都市 京都市内中心6区 京都市内5区
京都府南部 京都府北部 大津市 滋賀県下 奈良市・生駒市 奈良県下 和歌山市 和歌山県下""".split()
AREAS = {
    "近畿圏": "kinki", **dict(zip(PREFECTURES[1:], map(str, range(25, 31)), strict=True)),
    "大阪市": "27100", "堺市全域": "27140", "神戸市": "28100", "京都市": "26100", "大津市": "25201", "和歌山市": "30201",
}
BLOCK_LABELS = {
    "堺市全域": "堺市", "滋賀県下": "滋賀県（大津市以外）", "和歌山県下": "和歌山県（和歌山市以外）",
    "奈良県下": "奈良県（奈良市・生駒市以外）",
}
# SHA-256 of each annotated regional heading after NFKC and whitespace removal.
# Checked against the 2024-04, 2024-12, 2025-12 and 2026-12 workbooks, for
# both property types and stages. Review new definitions before accepting them.
# Keep the worksheet text, including the municipality lists, out of Git.
BLOCK_HEADING_SHA256 = {
    "大阪市": "59ae7c1635a4643d4a0dcd67c351233bf888799962c598ec0cbe76cd14e74b3e",
    "大阪市内中心6区": "89dcc10eba818e93993e3311b505103b285ed10267e90006842283a882cd5756",
    "大阪市内18区": "d295b1044259fe7904fd415226df973e6eb9c4b9fc07a0d2cfb2606a47829fd8",
    "大阪府北部": "4ac5097cc91c211f43a48737fc549c396cead10388e19009519d0d864f4b0991",
    "大阪府東部": "4f036d50c695176d21ba5e91e93197e7c30f1457aa4aa3007c3dbba659da0acd",
    "大阪府南部": "0aae8937141d22bed2d53ecf200b5fd321a806c3a19af82e29afd68a3928a38a",
    "神戸市": "9b16e46619c5f39c60b34b7a4916c0a6588be9b4e19e0c5891838a300658bd29",
    "神戸市内中心3区": "5c509cd3ab519c5ecae0e7b67548b32ae265c4d590ff0c42b617b3e2af83ddc0",
    "神戸市内6区": "4d040824ff37189eb875900736b3b2400e4b5423452b5f11399dc2673c6e0c2b",
    "兵庫県阪神間北部": "e362231447f4b9b73e3a5aec52e6c3513e81b041b6868a7ebf26746b9b2930de",
    "兵庫県阪神間南部": "2043f9562b1cabdf474da898c0c0c0f429cf0f711087ae809d965b2e01441309",
    "兵庫県西部": "f27eac06ef06530f1a3889d8e826e78c413c73dedb93a2d0ff5779539ce31a0d",
    "京都市": "753ca804a0635cc64c1652f9f05f2b6b8f548f088769c11b2ee70945ebc981a8",
    "京都市内中心6区": "9282f4ac08048ea1e4067f9af1fa0c81ed995468b4d3ce0190705e8e9e1dd922",
    "京都市内5区": "c27c5e5f7f8e4f306b3779ebc9f9e68c25afdfb43b7b9924f7980c026013088b",
    "京都府南部": "94d46a82706d09c7028eecf3c8f94b92e74f6e4b899d91594899dfd5e740bba8",
    "京都府北部": "c122cc9ccd51d0b6ae448ed313e878cfdb4239f2044b1f43a0d48dbeca83a4af",
    "滋賀県下": "d2288e67eb5470dba95439442dedfbf55cee2f479444c6ae771119a452bb3467",
    "奈良県下": "def2291a28e4f7699cec55cfd836cad68f21465d1fbae38450cd88c42eb8feb2",
    "和歌山県下": "b4271e1adfe2d2a0c02625af827b60ff1c10742b0064b24ab0e4ab8253263ddd",
}
# A ward name can occur in more than one city. Each line is checked against a
# separate city/ward table (P20–51); grouped or ambiguous names keep a local ID.
CITY_TABLES = """
27128:中央区 27127:北区 27106:西区 27103:福島区 27109:天王寺区
27111:浪速区 27102:都島区 27104:此花区 27107:港区 27108:大正区
27113:西淀川区 27114:東淀川区 27123:淀川区 27115:東成区 27116:生野区
27117:旭区 27118:城東区 27124:鶴見区 27119:阿倍野区 27120:住吉区
27125:住之江区 27121:東住吉区 27126:平野区 27122:西成区 27204:池田市
27220:箕面市 27203:豊中市 27205:吹田市 27224:摂津市 27211:茨木市
27207:高槻市 kr-p26-2:三島郡 kr-p26-3:豊能郡 27223:門真市 27209:守口市
27210:枚方市 27215:寝屋川市 27230:交野市 27218:大東市 kr-p27-5:四条畷市
27227:東大阪市 27212:八尾市 27221:柏原市 27141:堺市堺区 27142:堺市中区
27143:堺市東区 27144:堺市西区 27145:堺市南区 27146:堺市北区 27147:堺市美原区
27225:高石市 27216:河内長野市 27217:松原市 27222:羽曳野市 27226:藤井寺市
27214:富田林市 27231:大阪狭山市 kr-p31-3:南河内郡 27202:岸和田市 27206:泉大津市
27208:貝塚市 27213:泉佐野市 27219:和泉市 27228:泉南市 27232:阪南市
kr-p33-1:泉北郡 kr-p33-2:泉南郡 28110:中央区 28101:東灘区 28102:灘区
28105:兵庫区 28106:長田区 28107:須磨区 28108:垂水区 28109:北区
28111:西区 28214:宝塚市 28207:伊丹市 28217:川西市 kr-p35-5:川辺郡
28219:三田市 28202:尼崎市 28204:西宮市 28206:芦屋市 28215:三木市
28203:明石市 28210:加古川市 kr-p37-3:加古郡 28216:高砂市 28201:姫路市
26101:北区 26102:上京区 26104:中京区 26103:左京区 26106:下京区
26105:東山区 26107:南区 26108:右京区 26109:伏見区 26110:山科区
26111:西京区 26204:宇治市 26207:城陽市 26208:向日市 26209:長岡京市
26210:八幡市 26211:京田辺市 26214:木津川市 kr-p41-4:乙訓郡 kr-p41-5:久世郡
kr-p42-1:綴喜郡 kr-p42-2:相楽郡 26206:亀岡市 26201:福知山市 26202:舞鶴市
26203:綾部市 26205:宮津市 26212:京丹後市 26213:南丹市 kr-p43-5:船井郡
kr-p44-1:与謝郡 25201:大津市 25206:草津市 25207:守山市 25208:栗東市
25210:野洲市 25202:彦根市 25203:長浜市 25204:近江八幡市 25209:甲賀市
25211:湖南市 25212:高島市 25213:東近江市 25214:米原市 kr-p46-5:蒲生郡
kr-p47-1:愛知郡 kr-p47-2:犬上郡 29201:奈良市 29209:生駒市 29203:大和郡山市
29202:大和高田市 29210:香芝市 29204:天理市 29206:桜井市 kr-p48-5:檀原市
kr-p49-1:生駒郡各町 kr-p49-2:北葛城郡（王寺町・河合町・上牧町・広陵町） 29207:五條市 29208:御所市 29211:葛城市
29212:宇陀市 kr-p50-2:磯城郡各町 kr-p50-3:高市郡各町村 kr-p50-4:吉野郡（大淀町・下市町・吉野町） 30201:和歌山市
kr-p51-1:和歌山市以外
""".strip().splitlines()
STAGE_TITLE = {"contract": "(1)成約状況", "inventory": "(3)在庫状況", "new": "(2)新規登録状況"}


def shift(month, offset):
    year, number = map(int, month.split("-"))
    y, n = divmod(year * 12 + number - 1 + offset, 12)
    return f"{y:04d}-{n+1:02d}"


def compact(value):
    return "".join(normalize("NFKC", value).split())


class Archive(HTMLParser):
    def __init__(self):
        super().__init__()
        self.issues, self.row = {}, None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = ([], [])
        elif self.row is not None and tag == "a":
            self.row[1].extend(href.strip() for key, href in attrs
                               if key == "href" and href and ".xlsx" in href.lower())

    def handle_data(self, data):
        if self.row is not None:
            self.row[0].append(data)

    def handle_endtag(self, tag):
        if tag != "tr" or self.row is None:
            return
        parts, urls = self.row
        self.row = None
        found = TITLE.match(compact("".join(parts)))
        if not found:
            if urls:
                raise ValueError("Missing issue month for Kinki REINS workbook")
            return
        num, year, month = map(int, found.groups())
        issue = f"{year:04d}-{month:02d}"
        if issue < FIRST_ISSUE:
            return
        if (not 1 <= month <= 12 or num != (year - 2013) * 12 + month or issue in self.issues
                or len(urls) != 1 or not valid_url(issue, urls[0])):
            raise ValueError(f"{issue}: ambiguous or unexpected Kinki REINS workbook link")
        self.issues[issue] = urls[0]


def valid_url(issue, url):
    if not re.fullmatch(r"20[0-9]{2}-(0[1-9]|1[0-2])", issue):
        return False
    num = (int(issue[:4]) - 2013) * 12 + int(issue[5:])
    directory = UPLOAD + issue.replace("-", "/") + "/"
    return bool(re.fullmatch(re.escape(directory) + rf"monthlyreport_(?:no)?{num}(?:-[0-9]+)?\.xlsx", url))


def documents(body, history=False):
    parser = Archive()
    parser.feed(body.decode("utf-8-sig"))
    parser.close()
    if not parser.issues:
        raise ValueError("Kinki REINS archive does not contain Excel issues")
    issue = max(parser.issues)
    chosen = {issue: parser.issues[issue]}
    while history and issue > FIRST_ISSUE:
        # Every issue covers 13 months; keep one overlapping month to detect revisions.
        issue = max(shift(issue, -12), FIRST_ISSUE)
        if issue not in parser.issues:
            raise ValueError(f"{issue}: missing historical Excel report")
        chosen[issue] = parser.issues[issue]
    return dict(sorted(chosen.items()))


def read_cells(book, member, strings):
    cells = {}
    for cell in read_xml(book, member).iter(XLSX_NS + "c"):
        ref = cell.get("r")
        if not re.fullmatch(r"[ABCDEGHK][0-9]{1,3}", ref or ""):
            continue
        value = cell.findtext(XLSX_NS + "v")
        if value is None:
            continue
        if cell.get("t") == "s":
            if not value.isdecimal():
                raise ValueError("Invalid shared string reference")
            value = strings[int(value)]
        if ref in cells:
            raise ValueError("Duplicate worksheet cell")
        cells[ref] = compact(value)
    return cells


def city_name(code, label):
    # The sheet includes 堺市 in its district headings, but omits the other cities.
    if label.endswith("区") and "市" not in label:
        city = {"271": "大阪市", "281": "神戸市", "261": "京都市"}.get(code[:3])
        if city is None:
            raise ValueError("Unexpected ward code")
        return city + label
    return label


def coverage(page, part):
    if part == "cities":
        return [tuple(item.split(":", 1)) for item in CITY_TABLES[page - 20].split()]
    labels = PREFECTURES if part == "pref" else BLOCKS
    return [(AREAS.get(label, f"kr-region-{i+1}"), label)
            for i, label in enumerate(labels)][page * 5:page * 5 + 5]


def amount(value, decimals, count):
    if count == 0 and value == "-":
        return None
    if not count or not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,20})?", value) or Decimal(value) <= 0:
        raise ValueError("Unexpected price, count or blank cell")
    number = Decimal(value).quantize(Decimal(decimals), rounding=ROUND_HALF_UP)
    return int(number) if decimals == "1" else float(number)


def table_rows(cells, areas, issue, kind, stage, *, block=False):
    starts = sorted(int(ref[1:]) for ref, text in cells.items() if ref.startswith("B") and text.startswith("○"))
    if len(starts) != len(areas):
        raise ValueError("Unexpected number of Kinki REINS regions")
    for i, (code, label) in zip(starts, areas, strict=True):
        title = cells[f"B{i}"][1:]
        header = i + (1 if cells.get(f"B{i+1}") == "年/月" else 2)
        if block and header == i + 2:
            title += cells.get(f"D{i+1}", "")
        expected = BLOCK_HEADING_SHA256.get(label) if block else None
        matches = sha256(title.encode("utf-8")).hexdigest() == expected if expected else title == compact(label)
        if not matches:
            raise ValueError(f"{issue}: unexpected Kinki REINS geographic scope for {label}")
        fields = [cells.get(col + str(header)) for col in "BCEHK"]
        if (fields != ["年/月", "件数", "m2単価", "価格", "専有面積" if kind == "condo" else "面積(参考)"]
                or [cells.get(col + str(header + 1)) for col in "CEGH"] != ["(件)", "(万円)", "前月比(%)", "(万円)"]):
            raise ValueError(f"{label}: invalid Kinki table columns or units")
        for index in range(13):
            row = str(header + 2 + index)
            month = shift(issue, index - 13)
            expected = month[2:].replace("-", "/") if index == 0 or month.endswith("-01") else month[5:]
            if cells.get("B" + row) != expected or not re.fullmatch(r"[0-9]{1,7}", cells.get("C" + row, "")):
                raise ValueError(f"{label}: invalid count or expected month {month}")
            count = int(cells["C" + row])
            ratio = cells.get("G" + row, "")
            if ratio != "-" and not re.fullmatch(r"-?[0-9]{1,8}(?:\.[0-9]+)?(?:E[+-]?[0-9]{1,2})?", ratio):
                raise ValueError(f"{label}: invalid monthly change in {month}")
            change = None if ratio == "-" else float((Decimal(ratio) * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
            if change is not None and (not count or change < -100 or change > 100000):
                raise ValueError(f"{label}: inconsistent unit price change in {month}")
            yield {
                "publishedUnitChangePct": change,
                "month": month, "areaCode": code, "areaName": BLOCK_LABELS.get(label, city_name(code, label)),
                "propertyType": kind, "stage": stage, "count": count,
                "priceManYen": amount(cells.get("H" + row, ""), "1", count),
                "unitManYenM2": amount(cells.get("E" + row, ""), "0.01", count),
            }


def parse_book(book, issue):
    if (len(book.infolist()) > 600 or len(book.namelist()) != len(set(book.namelist()))
            or sum(x.file_size for x in book.infolist()) > 48 * 1024 ** 2):
        raise ValueError("Unexpected workbook size or repeated members")
    x = XLSX_NS
    strings = ["".join(t.text or "" for t in item.findall(x + "t") + item.findall(x + "r/" + x + "t"))
               for item in read_xml(book, "xl/sharedStrings.xml")]
    paths = {node.get("Id"): node.get("Target") for node in read_xml(book, "xl/_rels/workbook.xml.rels")}
    sheets = read_xml(book, "xl/workbook.xml").findall(".//" + x + "sheet")
    pages = {s.get("name"): paths[s.attrib[REL_NS+"id"]] for s in sheets}
    if len(pages) != len(sheets) or len(set(pages.values())) != len(pages):
        raise ValueError("Repeated Kinki REINS worksheets")
    values = {}
    for kind, groups in (
        ("condo", [(2, "pref", "contract"), (4, "pref", "new"), (6, "pref", "inventory"),
                   (10, "block", "contract"), (15, "block", "new"), (20, "cities", "contract")]),
        ("land", [(120, "pref", "contract"), (122, "pref", "new"), (124, "pref", "inventory"),
                  (126, "block", "contract"), (131, "block", "new")]),
    ):
        for first, part, stage in groups:
            for offset in range({"pref": 2, "block": 5, "cities": 32}[part]):
                page = first + offset
                target = pages[f"P{page}"]
                if not re.fullmatch(r"worksheets/sheet[0-9]+\.xml", target):
                    raise ValueError("Unexpected worksheet path")
                cells = read_cells(book, "xl/" + target, strings)
                if not offset:
                    kind_title = "中古マンションレポート" if kind == "condo" else "土地(面積50~350m2)レポート"
                    heading = "".join(cells.get(c + str(i), "") for i in range(1, 5) for c in "ABC")
                    if kind_title not in heading or STAGE_TITLE[stage] not in heading:
                        raise ValueError(f"P{page}: unexpected property type or registration stage {heading}")
                areas = coverage(page if part == "cities" else offset, part)
                for row in table_rows(cells, areas, issue, kind, stage, block=part == "block"):
                    key = (kind, stage, row["areaCode"], row["month"])
                    # Two cities also appear in the regional tables. Never sum overlapping rows.
                    if values.setdefault(key, row) != row:
                        raise ValueError(f"{key}: inconsistent regional and city statistics")
    return list(values.values())


def parse(issue, body):
    try:
        with ZipFile(BytesIO(body)) as book:
            return parse_book(book, issue)
    except (BadZipFile, KeyError, IndexError, ParseError, RuntimeError) as error:
        raise ValueError(f"{issue}: damaged or unsupported Kinki REINS workbook") from error
