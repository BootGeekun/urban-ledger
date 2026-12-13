"""Read monthly price tables published by Chubu REINS."""

import math
import re
import subprocess
from unicodedata import normalize


ORIGIN = "https://www.chubu-reins.or.jp/reinspdf/data"
PUBLISHER = "公益社団法人中部圏不動産流通機構"
PREFECTURES = {
    "toyama": ("16", "富山県"),
    "ishikawa": ("17", "石川県"),
    "fukui": ("18", "福井県"),
    "gifu": ("21", "岐阜県"),
    "shizuoka": ("22", "静岡県"),
    "aichi": ("23", "愛知県"),
    "mie": ("24", "三重県"),
}
DOCUMENTS = {
    f"{prefecture}-{property_type}": (f"pr_{prefecture}{suffix}", code, name, name, property_type)
    for prefecture, (code, name) in PREFECTURES.items()
    for property_type, suffix in (("condo", 1), ("land", 4))
    if (prefecture, property_type) != ("aichi", "land")
}
DOCUMENTS.update({
    "aichi-land": ("pr_aichi4", "aichi-excluding-nagoya", "愛知県（名古屋市以外）", "愛知県-名古屋市以外", "land"),
    "nagoya-land": ("pr_aichi6", "23100", "名古屋市", "名古屋市", "land"),
})
# Publication numbers linked from each prefecture's official report page.
HISTORY_YEARS = (2019, 2022, 2025)
HISTORY_NUMBERS = {
    "toyama-condo": (1015, 1213, 1396),
    "toyama-land": (1019, 1216, 1399),
    "ishikawa-condo": (1020, 1217, 1400),
    "ishikawa-land": (1023, 1220, 1403),
    "fukui-condo": (1024, 1221, 1404),
    "fukui-land": (1027, 1224, 1405),
    "gifu-condo": (1028, 1225, 1406),
    "gifu-land": (1031, 1228, 1409),
    "shizuoka-condo": (1032, 1229, 1410),
    "shizuoka-land": (1035, 1232, 1413),
    "aichi-condo": (1036, 1233, 1414),
    "aichi-land": (1039, 1236, 1417),
    "nagoya-land": (1040, 1237, 1418),
    "mie-condo": (1041, 1238, 1419),
    "mie-land": (1044, 1241, 1422),
}
HISTORY = {
    f"{document_id}-{year}": (document_id, year, f"p{number}_{DOCUMENTS[document_id][0][3:]}")
    for document_id, numbers in HISTORY_NUMBERS.items()
    for year, number in zip(HISTORY_YEARS, numbers, strict=True)
}
PROPERTY_HEADINGS = {"condo": "中古マンション", "land": "土地-住宅地-"}
STAGES = ("contract", "inventory")
STAGE_HEADING = "成約物件在庫物件"
METRIC_HEADING = "件数[件]m2単価[万円]平均価格[万円]平均面積[m2]" * len(STAGES)
ROW_DATE = re.compile(r"([0-9]{2})年\s*([0-9]{1,2})月\s+(.+)")
HISTORIC_ROW = re.compile(r"(?:([0-9]{2})年\s*)?([0-9]{1,2})月(?:\s+(.+))?")
HISTORIC_SUPPRESSION = re.compile(r"([01]) {15,}(\S+(?: +\S+){3})")
INTEGER = r"(?:0|[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+)"
NUMBER = re.compile(rf"{INTEGER}(?:\.[0-9]+)?")
MISSING = {"-", "‐", "–", "—", "―", "−"}
WINDOW_MONTHS = 13


def documents() -> dict[str, str]:
    """Return the allowlist of rolling monthly price-table PDFs."""
    return {document_id: f"{ORIGIN}/{entries[0]}.pdf" for document_id, entries in DOCUMENTS.items()}


def history_documents() -> dict[str, str]:
    """Return the allowlist of three-year back issues."""
    return {document_id: f"{ORIGIN}/{filename}.pdf" for document_id, (_, _, filename) in HISTORY.items()}


def _number(token, *, integer=False):
    if token in MISSING:
        return None
    if not NUMBER.fullmatch(token) or (integer and "." in token):
        raise ValueError(f"中部レインズの月次値が不正です ({token})")
    value = token.replace(",", "")
    if integer or "." not in value:
        return int(value)
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"中部レインズの月次値が不正です ({token})")
    return result


def _compact(line):
    return "".join(line.split())


def _month_records(document_id, year, month, values):
    _, area_code, area_name, _, property_type = DOCUMENTS[document_id]
    columns = values.split()
    if len(columns) != 8:
        raise ValueError(f"{document_id} の月次表の列数が一致しません。")
    for index, stage in enumerate(STAGES):
        count, unit, price, area = columns[index * 4:index * 4 + 4]
        _number(area)
        yield {
            "month": f"{year:04d}-{month:02d}",
            "areaCode": area_code,
            "areaName": area_name,
            "propertyType": property_type,
            "stage": stage,
            "count": _number(count, integer=True),
            "priceManYen": _number(price),
            "unitManYenM2": _number(unit),
        }


def _parse_history(document_id, year, lines, headings):
    records = []
    # The archive prints three calendar-year blocks and omits the repeated
    # Gregorian year from February through December.
    block_size = 16
    if len(lines) != 1 + 3 * block_size:
        raise ValueError(f"{document_id} の過去表の行数が一致しません。")
    for offset in range(3):
        current_year = year + offset
        start = 1 + offset * block_size
        year_head = headings[start].removesuffix(STAGE_HEADING)
        valid_years = {f"令和{current_year - 2018}年"}
        if current_year == 2019:
            valid_years.update(("令和元年", "平成31年"))
        if (headings[start] == year_head or year_head not in valid_years
                or headings[start + 1] != METRIC_HEADING
                or not headings[start + 14].startswith("12ヶ月合計")
                or not headings[start + 15].startswith("12ヶ月平均")):
            raise ValueError(f"{document_id} の過去表の年・集計欄・単位が一致しません。")
        for month, line in enumerate(lines[start + 2:start + 14], 1):
            match = HISTORIC_ROW.fullmatch(line)
            if (not match or int(match[2]) != month or (month == 1 and match[1] is None)
                    or (match[1] is not None and int(match[1]) != current_year % 100)):
                raise ValueError(f"{document_id} の過去表の年月が一致しません。")
            if match[3] is not None:
                values = match[3]
                # Some history rows leave all three contract averages blank
                # when the count is zero or one, with the stock cells intact.
                blank = HISTORIC_SUPPRESSION.fullmatch(values)
                if blank:
                    values = f"{blank[1]} - - - {blank[2]}"
                records.extend(_month_records(document_id, current_year, month, values))
    if not records:
        raise ValueError(f"{document_id} の過去表に公表済みの月がありません。")
    return records


def _parse_text(document_id, content):
    source, year, _ = HISTORY.get(document_id, (document_id, None, None))
    _, _, _, report_area, property_type = DOCUMENTS[source]
    title = f"{PROPERTY_HEADINGS[property_type]}({report_area})成約・在庫価格推移"
    lines = [normalize("NFKC", line).strip() for line in content.splitlines() if line.strip()]
    headings = [_compact(line) for line in lines]
    if year is not None:
        if not headings or headings[0] != f"{title}{year}~{year + 2}":
            raise ValueError(f"{document_id} の過去表の表題と対象期間が一致しません。")
        return _parse_history(source, year, lines, headings)
    titles = [index for index, heading in enumerate(headings) if re.fullmatch(rf"(?:[0-9]+)?{re.escape(title)}", heading)]
    if len(titles) != 1:
        raise ValueError(f"{document_id} の原表タイトルを確認できません。")
    start = titles[0]
    if PUBLISHER not in headings[:start] or headings[start + 1:start + 3] != [STAGE_HEADING, METRIC_HEADING]:
        raise ValueError(f"{document_id} の発行元・列順・単位を確認できません。")
    start += 3
    end = start + WINDOW_MONTHS
    if end >= len(lines) or not headings[end].startswith("12ヶ月合計"):
        raise ValueError(f"{document_id} の月次表が13か月分ではありません。")

    records = []
    previous_month = None
    for line in lines[start:end]:
        match = ROW_DATE.fullmatch(line)
        if not match:
            raise ValueError(f"{document_id} の表に対象年月がない行があります。")
        year, month = 2000 + int(match[1]), int(match[2])
        month_index = year * 12 + month
        if not 1 <= month <= 12 or (previous_month is not None and month_index != previous_month + 1):
            raise ValueError(f"{document_id} の対象年月が13か月連続していません。")
        previous_month = month_index
        records.extend(_month_records(document_id, year, month, match[3]))
    return records


def parse(document_id: str, body: bytes) -> list[dict]:
    """Extract original published counts and averages with the source's units."""
    if document_id not in DOCUMENTS and document_id not in HISTORY:
        raise ValueError(f"未登録の中部レインズ原表 {document_id}")
    if not isinstance(body, bytes) or not body.startswith(b"%PDF-"):
        raise ValueError(f"{document_id} の原本にPDFヘッダーがありません。")
    try:
        result = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", "-layout", "-", "-"],
            input=body, capture_output=True, check=True, timeout=20,
        )
        content = result.stdout.decode("utf-8")
    except (OSError, UnicodeError, subprocess.SubprocessError) as error:
        raise ValueError(f"{document_id} のPDFから文字を取得できません。") from error
    return _parse_text(document_id, content)
