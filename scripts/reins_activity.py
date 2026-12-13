"""Parse regional count tables in RETPC's monthly REINS activity report."""

from datetime import date
import re
import unicodedata


REGIONS = (
    "全国", "北海道", "東北", "関東甲信越", "首都圏", "中部4県",
    "中部圏", "近畿圏", "中国", "四国", "九州",
)
PROPERTY_TYPES = (
    "total", "condominium", "detached_house", "land",
    "non_residential_entire", "non_residential_partial",
)
TABLES = (
    (4, "新規登録件数", "new_registrations"),
    (7, "月間成約件数", "contract_reports"),
    (8, "当月末総登録件数", "month_end_registrations"),
)

# The layout extractor places fragments of the vertical section labels
# beside these region names. Keep them to distinguish the two sections.
SALE_LABELS = {"全国": "総計", "東北": "売地東北", "四国": "物別四国"}
RENT_LABELS = {"全国": "総計", "東北": "地東北", "首都圏": "貸首都圏", "四国": "件別四国"}
BROKERAGE_LABELS = ("専属専任", "引専任媒介", "様一般媒介", "売主", "代理")
ROW_LABELS = (
    "全総計件数",
    *(SALE_LABELS.get(region, region) for region in REGIONS),
    *BROKERAGE_LABELS,
    *(RENT_LABELS.get(region, region) for region in REGIONS),
)
COUNT = re.compile(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)")
CHANGE_ROW = re.compile(r"^(?:り域|取|件態|別|賃|域|物)?\[前月比\]")
COLUMN_HEADER = re.compile(r"(?:総数|数総)マンション一戸建土地住宅外全部住宅外一部")


def _compact(line: str) -> str:
    return "".join(line.split())


def _sum_rows(rows: list[tuple[int, ...]]) -> tuple[int, ...]:
    return tuple(sum(column) for column in zip(*rows, strict=True))


def _parse_count_row(line: str, label: str, title: str) -> tuple[int, ...]:
    parts = line.split()
    column_count = len(PROPERTY_TYPES)
    row_label = "".join(parts[:-column_count])
    if row_label != label:
        raise ValueError(f"{title}の行ラベルに不足・重複・順序違いがあります（{label}）。")
    cells = parts[-column_count:]
    if not all(COUNT.fullmatch(cell) for cell in cells):
        raise ValueError(f"{title}の{label}に欠測または整数以外の件数があります。")
    counts = tuple(int(cell.replace(",", "")) for cell in cells)
    if counts[0] != sum(counts[1:]):
        raise ValueError(f"{title}の{label}の総数と物件種別別件数の合計が一致しません。")
    return counts


def _parse_table(
    lines: list[str], page_number: int, title: str, month_pattern: str,
) -> dict[str, list[tuple[int, ...]]]:
    if len(lines) < 5 or not re.fullmatch(month_pattern, _compact(lines[0])):
        raise ValueError(f"{title}の対象年月を確認できません。")
    if (
        _compact(lines[2]) != "物件種別"
        or not COLUMN_HEADER.fullmatch(_compact(lines[3]))
        or _compact(lines[-1]) != str(page_number)
    ):
        raise ValueError(f"{title}の列見出しまたはページ番号が変更されています。")

    # Count rows alternate with rates of change, where a dash denotes an
    # undefined rate. Only the count rows contribute values to the output.
    table_end = 4 + 2 * len(ROW_LABELS)
    body, notes = lines[4:table_end], lines[table_end:-1]
    if (
        len(body) != 2 * len(ROW_LABELS)
        or not all(CHANGE_ROW.match(_compact(line)) for line in body[1::2])
        or (notes and not notes[0].strip().startswith("*"))
        or any(
            CHANGE_ROW.match(_compact(line))
            or "".join(line.split()[:-len(PROPERTY_TYPES)]) in ROW_LABELS
            for line in notes
        )
    ):
        raise ValueError(f"{title}の件数行または前月比行が不足、重複、または変更されています。")
    rows = [
        _parse_count_row(line, label, title)
        for line, label in zip(body[::2], ROW_LABELS, strict=True)
    ]
    sale = rows[1:1 + len(REGIONS)]
    rent = rows[-len(REGIONS):]
    brokerage = rows[1 + len(REGIONS):-len(REGIONS)]
    if sale[0] != _sum_rows(sale[1:]) or rent[0] != _sum_rows(rent[1:]):
        raise ValueError(f"{title}の全国件数と地域の合計が一致しません。")
    if sale[0] != _sum_rows(brokerage):
        raise ValueError(f"{title}の売り全国件数と取引態様別件数の合計が一致しません。")
    if rows[0] != _sum_rows([sale[0], rent[0]]):
        raise ValueError(f"{title}の全総計件数と売り・賃貸の合計が一致しません。")
    return {"sale": sale, "rent": rent}


def parse_activity(
    text: str, month: str,
) -> dict[str, dict[str, dict[str, dict[str, dict[str, int]]]]]:
    """Parse pages 4, 7 and 8 from UTF-8 `pdftotext -layout` output."""
    if not re.fullmatch(r"20[0-9]{2}-(?:0[1-9]|1[0-2])", month):
        raise ValueError("対象年月は YYYY-MM で指定してください。")
    target = date.fromisoformat(f"{month}-01")
    if target < date(2019, 5, 1):
        raise ValueError("活用状況の取り込みは令和の資料に対応しています。")
    era_year = "元|0?1" if target.year == 2019 else str(target.year - 2018)
    calendar_month = f"0?{target.month}" if target.month < 10 else str(target.month)
    month_pattern = rf"令和(?:{era_year})年{calendar_month}月"

    pages = [
        [line for line in page.splitlines() if line.strip()]
        for page in unicodedata.normalize("NFKC", text).split("\f")
    ]
    cover_heading = "指定流通機構の活用状況について"
    cover_titles = [
        _compact(line) for line in pages[0] if _compact(line).startswith(cover_heading)
    ]
    if len(cover_titles) != 1 or not re.fullmatch(
        rf"{cover_heading}\({month_pattern}分\)", cover_titles[0],
    ):
        raise ValueError("表紙の資料名または対象年月が一致しません。")

    result = {
        region: {
            side: {property_type: {} for property_type in PROPERTY_TYPES}
            for side in ("sale", "rent")
        }
        for region in REGIONS
    }
    for page_number, title, metric in TABLES:
        heading = f"指定流通機構実態調査集計、総括表{title}"
        headings = [
            (number, index)
            for number, page in enumerate(pages, start=1)
            for index, line in enumerate(page)
            if _compact(line) == heading
        ]
        if headings != [(page_number, 1)]:
            raise ValueError(f"{title}の総括表を{page_number}ページに一意に確認できません。")
        rows_by_side = _parse_table(pages[page_number - 1], page_number, title, month_pattern)
        for side, rows in rows_by_side.items():
            for region, row in zip(REGIONS, rows, strict=True):
                for property_type, count in zip(PROPERTY_TYPES, row, strict=True):
                    result[region][side][property_type][metric] = count
    return {month: result}
