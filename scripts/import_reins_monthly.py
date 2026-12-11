#!/usr/bin/env python3
"""Extract the national and regional monthly tables from a local RETPC PDF."""

import argparse
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import unicodedata


DESTINATION = Path(__file__).resolve().parents[1] / "data/published/reins-monthly"
ATTRIBUTION = "出典：公益財団法人不動産流通推進センター「指定流通機構の物件動向」"
REGIONS = {
    "北海道": "北海道",
    "東北": "青森県、岩手県、宮城県、秋田県、山形県、福島県",
    "北関東・甲信越": "茨城県、栃木県、群馬県、新潟県、山梨県、長野県",
    "首都圏": "東京都、千葉県、埼玉県、神奈川県",
    "北陸": "富山県、石川県、福井県",
    "中部圏": "愛知県、岐阜県、三重県、静岡県",
    "近畿圏": "滋賀県、京都府、大阪府、兵庫県、奈良県、和歌山県",
    "中国": "鳥取県、島根県、岡山県、広島県、山口県",
    "四国": "徳島県、香川県、愛媛県、高知県",
    "九州・沖縄": "福岡県、佐賀県、長崎県、熊本県、大分県、宮崎県、鹿児島県、沖縄県",
}
PROPERTY_TYPES = {
    "existing_condominium": ("既存マンション", "中古タウンハウス・中古リゾートマンションを除く"),
    "existing_detached_house": ("既存戸建住宅", "土地権利が所有権の中古一戸建住宅。中古テラスハウスを除く"),
}
INTEGER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)"
PERCENT = r"[+-]?[0-9]+\.[0-9]{2}"
ROW = re.compile(rf"^\s*(\S+)\s+({INTEGER})\s+({PERCENT})\s+({INTEGER})\s+({PERCENT})\s*$")
HEADER = re.compile(
    r"成約物件価格\s+前年同月比\s+成約物件数\s+前年同月比\s+"
    r"地域\s+\(%\)\s+\(%\)\s+\(万円\)\s+\(件\)"
)


def parse_month(month):
    if not re.fullmatch(r"20[0-9]{2}-(?:0[1-9]|1[0-2])", month):
        raise ValueError("対象年月は YYYY-MM で指定してください。")
    report_month = date.fromisoformat(f"{month}-01")
    if report_month < date(2019, 5, 1):
        raise ValueError("この取り込み処理は令和様式の資料に対応しています。")
    return report_month


def regional_table(pages, label, report_month):
    titles = [(page, match) for page in pages for match in re.finditer(
        rf"^\s*R(元|[0-9]+)\.([0-9]+)月の地域別の{label}成約物件動向[^\S\n]*$",
        page, re.MULTILINE,
    )]
    if len(titles) != 1:
        raise ValueError(f"{label}の地域別集計表を一意に確認できません。")
    page, title = titles[0]
    era_year = 1 if title[1] == "元" else int(title[1])
    if (2018 + era_year, int(title[2])) != (report_month.year, report_month.month):
        raise ValueError(f"{label}の地域別集計表の年月が指定年月と一致しません。")
    body = page[title.end():]
    header = HEADER.match(body.lstrip())
    if header is None:
        raise ValueError(f"{label}の集計表の列名または単位を確認できません。")
    lines = body.lstrip()[header.end():].lstrip("\n").splitlines()
    rows = []
    for line in lines:
        if not line.strip():
            if rows:
                break
            continue
        match = ROW.fullmatch(line)
        if match is None:
            raise ValueError(f"{label}の地域別集計表に解釈できない行があります。")
        region, price, price_yoy, count, count_yoy = match.groups()
        rows.append({
            "region": region,
            "average_price_man_yen": int(price.replace(",", "")),
            "average_price_yoy_pct": float(price_yoy),
            "contract_count": int(count.replace(",", "")),
            "contract_count_yoy_pct": float(count_yoy),
        })
    if [row["region"] for row in rows] != ["全国", *REGIONS]:
        raise ValueError(f"{label}の全国・地域別集計表の行が不足、重複、または変更されています。")
    if rows[0]["contract_count"] != sum(row["contract_count"] for row in rows[1:]):
        raise ValueError(f"{label}の全国件数と10地域の合計が一致しません。")
    return rows


def extract(text, month):
    report_month = parse_month(month)
    pages = unicodedata.normalize("NFKC", text).split("\f")
    era = "元" if report_month.year == 2019 else str(report_month.year - 2018)
    title = rf"指定流通機構の(?:成約)?物件動向\(令和{era}年0?{report_month.month}月\)"
    if not re.search(title, pages[0]):
        raise ValueError("表紙の資料名または対象年月が一致しません。")

    methodology = [page for page in pages if "地域区分について" in page]
    if len(methodology) != 1:
        raise ValueError("集計資料の地域区分を確認できません。")
    definitions = re.sub(r"\s+", "", methodology[0])
    for definition in (
        "データの成約物件価格、成約物件㎡単価、成約物件の専有又は建物および土地面積、成約物件築年数は平均値である",
        "中古タウンハウス、中古リゾートマンションは含まない",
        "中古一戸建住宅(土地権利が所有権のもの)",
        "中古テラスハウスは含まない",
        "データは当月の月初から月末まで成約報告されたもので",
    ):
        if unicodedata.normalize("NFKC", definition).replace(" ", "") not in definitions:
            raise ValueError("集計資料の対象範囲または平均値の定義と一致しません。")
    for region, prefectures in REGIONS.items():
        if not re.search(rf"^\s*{region}[^\S\n]+{prefectures}[^\S\n]*$", methodology[0], re.MULTILINE):
            raise ValueError(f"{region}の都道府県範囲が資料と一致しません。")

    series = {
        key: {"label": label, "coverage": coverage, "rows": regional_table(pages, label, report_month)}
        for key, (label, coverage) in PROPERTY_TYPES.items()
    }
    pdf_suffix = report_month.strftime("%y%m")
    return {
        "month": month,
        "source_attribution": ATTRIBUTION,
        "source_url": f"https://www.retpc.jp/wp-content/uploads/reins/bukken/bukken{pdf_suffix}.pdf",
        "source_terms_url": "https://www.retpc.jp/chosa/reins/#katsuyo",
        "methodology": {
            "population": "全国の指定流通機構に当月の月初から月末まで売買の成約報告があった既存住宅。築年数等の欠損値等は原則として集計対象外",
            "contract_count": "成約報告件数（件）",
            "average_price_man_yen": "成約物件価格の平均（万円）。原表の整数表示をそのまま収録",
            "yoy_pct": "前年同月比（％）。原表の小数第2位までの値をそのまま収録",
        },
        "regions": {region: prefectures.split("、") for region, prefectures in REGIONS.items()},
        "series": series,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("month", help="対象年月（YYYY-MM）")
    parser.add_argument("pdf", type=Path, help="不動産流通推進センターの原表PDF")
    parser.add_argument("--output", type=Path, help="JSONの出力ファイル")
    args = parser.parse_args()
    try:
        parse_month(args.month)
        pdf = args.pdf.read_bytes()
        text = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", "-layout", "-", "-"],
            input=pdf, check=True, capture_output=True,
        ).stdout.decode("utf-8")
        data = extract(text, args.month)
        data["source_sha256"] = sha256(pdf).hexdigest()
        output = args.output or DESTINATION / f"{args.month}.json"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except subprocess.CalledProcessError as error:
        parser.error(error.stderr.decode("utf-8", errors="replace").strip() or "PDFからテキストを抽出できません。")
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
