#!/usr/bin/env python3
"""Publish Osaka City's fixed-asset tax road values from the retained ward PDFs."""

import argparse
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from unicodedata import normalize

from osaka_city_retail import WARD_CODES
from publish_land_prices import DATA, package_area_release
from publish_retail_rent import verify_flat, write_flat


DATASET = "osaka-standard-roads"
RAW = DATA / "raw" / DATASET / "2024"
PUBLISHED = DATA / "published" / DATASET
SOURCE = "https://www.city.osaka.lg.jp/zaisei/page/0000115862.html"
ATTACHMENTS = "https://www.city.osaka.lg.jp/zaisei/cmsfiles/contents/0000115/115862/"
LICENSE = "https://creativecommons.org/licenses/by/4.0/deed.ja"
CREDIT = "大阪市「固定資産税路線価及び標準宅地一覧表」をもとに街模様が抽出・加工"
USE_LABELS = {
    "高商Ⅰ": "高度商業Ⅰ地区",
    "高商Ⅱ": "高度商業Ⅱ地区",
    "繁華街": "繁華街地区",
    "普商": "普通商業地区",
    "普住": "普通住宅地区",
    "併住": "併用住宅地区",
    "大工": "大工場地区",
    "中小工": "中小工場地区",
}
MAX_PDF_BYTES = 512 * 1024
MAX_PUBLIC_BYTES = 512 * 1024
ROAD_ROW = re.compile(
    rf"([1-9][0-9]*)\s+({'|'.join(USE_LABELS)})\s+(\S+)\s+"
    r"([1-9][0-9]{0,2}(?:,[0-9]{3})*)\s+"
    r"((?:[0-9]{1,2}\.[0-9]|100\.0)(?:\s+(?:[0-9]{1,2}\.[0-9]|100\.0)){0,2})"
)
NOTE = "（注）詳細については、「標準宅地一覧表のみかた」をご覧ください。"


def condensed(value):
    return "".join(normalize("NFKC", value).split())


def fiscal_year_label(year):
    return f"令和{year - 2018}年度"


def pdf_text(data):
    try:
        result = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", "-layout", "-", "-"],
            input=data, capture_output=True, check=True,
        )
    except FileNotFoundError as error:
        raise ValueError("pdftotext (Poppler) is required to extract the retained ward PDFs") from error
    except subprocess.CalledProcessError as error:
        raise ValueError(f"Could not extract Osaka City PDF: {error.stderr.decode(errors='replace')}") from error
    return result.stdout.decode("utf-8")


def archive_file(raw_dir, entry, *, guide=False):
    pattern = r"R[0-9]+\.pdf" if guide else r"[0-9]{2}\.pdf"
    filename = entry["file"]
    if not re.fullmatch(pattern, filename) or entry["url"] != ATTACHMENTS + filename:
        raise ValueError(f"Unexpected Osaka City attachment: {filename}")
    path = raw_dir / filename
    if not 0 < path.stat().st_size == entry["bytes"] <= MAX_PDF_BYTES:
        raise ValueError(f"Unexpected Osaka City PDF size: {filename}")
    data = path.read_bytes()
    if not data.startswith(b"%PDF-") or sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError(f"Osaka City PDF SHA-256 differs from the manifest: {filename}")
    return data


def read_sites(text, area_name, base_year, years):
    pages = [page for page in text.split("\f") if page.strip()]
    sites = []
    expected_header = [
        fiscal_year_label(base_year) + "標準宅地一覧表",
        area_name,
        "標準宅地用途地区路線価" + "".join(map(fiscal_year_label, years)),
        "所在",
        "番号区分(千円)" + "修正率" * len(years),
    ]
    for page_no, page in enumerate(pages, 1):
        lines = [line.strip() for line in page.splitlines() if line.strip()]
        context = f"{area_name} PDF page {page_no}"
        if [condensed(line) for line in lines[:5]] != expected_header or lines[-1] != NOTE:
            raise ValueError(f"{context}: unexpected title, columns, units or source note")
        if len(lines) < 7:
            raise ValueError(f"{context}: no standard residential land rows")
        for line in lines[5:-1]:
            match = ROAD_ROW.fullmatch(line)
            if match is None:
                raise ValueError(f"{context}: unexpected row {line!r}")
            number, use, address, amount, rate_text = match.groups()
            site_number = int(number)
            base_value_thousand_yen = int(amount.replace(",", ""))
            rates = [int(rate.replace(".", "")) for rate in rate_text.split()]
            if site_number != len(sites) + 1 or len(rates) != len(years) or not all(0 < rate <= 1000 for rate in rates):
                raise ValueError(f"{context}: unexpected site number or adjustment rates {line!r}")
            sites.append({
                "siteNumber": site_number,
                "useDistrict": use,
                "address": address,
                "baseRoadValue": base_value_thousand_yen * 1000,
                "annual": [
                    {
                        "year": year,
                        "adjustmentRate": rate / 10,
                        # The source amount is in thousands of yen and the rate in tenths of 1%.
                        "roadValue": base_value_thousand_yen * rate,
                    }
                    for year, rate in zip(years, rates, strict=True)
                ],
            })
    if not sites:
        raise ValueError(f"{area_name}: empty Osaka City PDF")
    return sites


def build_release(raw_dir):
    metadata = json.loads((raw_dir / "manifest.json").read_bytes())
    base_year = metadata["baseFiscalYear"]
    years = metadata["years"]
    if (metadata["dataset"] != DATASET or metadata["source"] != SOURCE or metadata["license"] != LICENSE
            or type(base_year) is not int or not 2019 <= base_year <= 2100
            or not isinstance(years, list) or not 1 <= len(years) <= 3
            or years != list(range(base_year, base_year + len(years)))):
        raise ValueError("Unexpected Osaka City source or valuation years")
    if date.fromisoformat(metadata["siteUpdatedOn"]) > date.fromisoformat(metadata["retrievedOn"]):
        raise ValueError("The source update date is after the PDF retrieval date")
    guide = metadata["guide"]
    guide_text = condensed(pdf_text(archive_file(raw_dir, guide, guide=True)))
    if ("標準宅地一覧表のみかた" not in guide_text or "主要な街路の路線価を千円単位で表示しています。" not in guide_text
            or any(f"「{fiscal_year_label(year)}修正率」欄" not in guide_text for year in years)):
        raise ValueError("Unexpected Osaka City adjustment-rate guide")
    areas = {}
    verification = {}
    files = {guide["file"]}
    for entry in metadata["wards"]:
        area_name, code = entry["areaName"], entry["areaCode"]
        if WARD_CODES.get(area_name) != code or code in areas or entry["file"] in files:
            raise ValueError(f"Unexpected or duplicate Osaka City ward source: {area_name}")
        sites = read_sites(pdf_text(archive_file(raw_dir, entry)), area_name, base_year, years)
        areas[code] = {"areaCode": code, "areaName": area_name, "source": entry["url"], "sites": sites}
        verification[code] = {
            "source": entry["url"],
            "sourceSha256": entry["sha256"],
            "siteCount": len(sites),
            "adjustedSiteCount": sum(any(row["adjustmentRate"] < 100 for row in site["annual"]) for site in sites),
            "varyingSiteCount": sum(len({row["adjustmentRate"] for row in site["annual"]}) > 1 for site in sites),
        }
        files.add(entry["file"])
    if set(areas) != set(WARD_CODES.values()):
        raise ValueError("The original PDFs must cover all 24 Osaka City wards")

    index = {
        "dataset": DATASET,
        "baseFiscalYear": base_year,
        "years": years,
        "through": years[-1],
        "unit": "円/㎡",
        "source": SOURCE,
        "guide": guide["url"],
        "license": LICENSE,
        "credit": CREDIT,
        "siteUpdatedOn": metadata["siteUpdatedOn"],
        "useLabels": USE_LABELS,
        "methods": {
            "scope": "大阪市が選んだ標準宅地に対応する主要な街路の固定資産税路線価を掲載。所在は標準宅地の地番。",
            "base": "基準年度の一覧表に掲載された修正前の路線価を千円から円に換算。",
            "annual": "各年度の修正率を基準年度の修正前の路線価に適用した参考値。原表の千円と0.1％刻みの修正率から、円未満の端数を生じずに計算。",
            "comparability": "基準年度の評価を据え置き、地価の下落が認められた状況類似地域に下落修正を適用。市場価格や各筆の評価額、課税標準額、税額とは用途が異なる。",
        },
        "verification": {
            "guideSha256": guide["sha256"],
            "wardCount": len(areas),
            "siteCount": sum(ward["siteCount"] for ward in verification.values()),
            "wards": verification,
        },
    }
    release, payloads = package_area_release(index, areas)
    largest = max(len(payload) for payload in payloads.values())
    if largest > MAX_PUBLIC_BYTES:
        raise ValueError(f"Osaka City ward payload exceeds 512 KiB ({largest} bytes)")
    return release, payloads


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--output", type=Path, default=PUBLISHED)
    parser.add_argument("--verify", action="store_true", help="Verify the release without rewriting published files")
    args = parser.parse_args()
    release, payloads = build_release(args.raw)
    if args.verify:
        verify_flat(args.output, release, payloads)
    else:
        write_flat(args.output, release, payloads)
    print(f"{release['verification']['siteCount']} sites in {len(payloads)} wards ({release['version']})")


if __name__ == "__main__":
    main()
