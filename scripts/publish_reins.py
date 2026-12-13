"""Rebuild area histories from the retained RETPC statistical tables, offline."""

import argparse
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
from unicodedata import normalize

from import_reins_monthly import ATTRIBUTION, PROPERTY_TYPES, REGIONS, extract
from publish_retail_rent import json_bytes
from reins_activity import REGIONS as ACTIVITY_REGIONS, parse_activity
from reins_contracts import parse_contracts
from reins_listing import MONTH, PDF_LIMIT, SOURCE, report_url


DATA = Path(__file__).resolve().parents[1] / "data"
CONTRACTS = "reins-monthly"
ACTIVITY = "reins-activity"
START = {CONTRACTS: "2018-01", ACTIVITY: "2022-01"}
# Earlier issues have a different two-page summary. The 13-month tables
# are the common series. Preserve the monthly summary format already in use.
SUMMARY_START = "2026-10"
ATTRIBUTIONS = {
    CONTRACTS: ATTRIBUTION,
    ACTIVITY: "出典：公益財団法人不動産流通推進センター「指定流通機構の活用状況について」",
}
JIS = """北海道 青森県 岩手県 宮城県 秋田県 山形県 福島県 茨城県 栃木県 群馬県
埼玉県 千葉県 東京都 神奈川県 新潟県 富山県 石川県 福井県 山梨県 長野県
岐阜県 静岡県 愛知県 三重県 滋賀県 京都府 大阪府 兵庫県 奈良県 和歌山県
鳥取県 島根県 岡山県 広島県 山口県 徳島県 香川県 愛媛県 高知県 福岡県
佐賀県 長崎県 熊本県 大分県 宮崎県 鹿児島県 沖縄県""".split()
PREFECTURE_CODES = {name: f"{i:02}" for i, name in enumerate(JIS, start=1)}
# A regional label can refer to different areas in the two reports.
BLOCKS = {
    "北海道": "01", "東北": "tohoku", "北関東・甲信越": "kita-kanto-koshinetsu",
    "関東甲信越": "kanto-koshinetsu", "首都圏": "shutoken", "北陸": "hokuriku",
    "中部圏": "chubu", "中部4県": "chubu-4", "近畿圏": "kinki", "中国": "chugoku",
    "四国": "shikoku", "九州・沖縄": "kyushu-okinawa", "九州": "kyushu",
}
ACTIVITY_DEFINITIONS = {
    "関東甲信越": "茨城県・栃木県・群馬県・新潟県・山梨県・長野県",
    "首都圏": "東京都・千葉県・埼玉県・神奈川県",
    "中部圏": "愛知県・岐阜県・三重県",
    "中部4県": "富山県・石川県・福井県・静岡県",
    "近畿圏": "大阪府・京都府・兵庫県・滋賀県・奈良県・和歌山県",
}
METHODS = {
    CONTRACTS: {
        "population": "レインズへの当月の成約報告。築年数等が欠損した物件は原則除外。",
        "scope": {key: coverage for key, (_, coverage) in PROPERTY_TYPES.items()},
        "contract_count": "成約報告件数（件）",
        "average_price_man_yen": "平均成約価格（万円）",
        "average_price_per_sqm_man_yen": "平均㎡単価（万円/㎡）",
        "average_floor_area_sqm": "平均専有面積（㎡）",
        "average_building_area_sqm": "平均建物面積（㎡）",
        "average_land_area_sqm": "平均土地面積（㎡）",
        "average_age_years": "平均築年数（年）",
        "null": "成約報告0件は平均なし、1件は平均非公表。件数の0は原表の実数。",
    },
    ACTIVITY: {
        "population": "売りと賃貸を別集計。マンションは中古限定ではない。物件の重複排除や空室数の推計はしていない。",
        "categories": {"total": "計", "condominium": "マンション", "detached_house": "一戸建",
                       "land": "土地", "non_residential_entire": "住宅外全部", "non_residential_partial": "住宅外一部"},
        "new_registrations": "当月の新規登録件数（件）",
        "contract_reports": "当月の成約報告件数（件）。新規登録と母集団が異なるため両者の比は成約率ではない。",
        "month_end_registrations": "当月末の総登録件数（件）。複数月の合計は不可。",
    },
}
SHA = re.compile("[0-9a-f]{64}")


def months(first, last):
    if not (MONTH.fullmatch(first) and MONTH.fullmatch(last) and first <= last):
        raise ValueError(f"Invalid monthly range: {first} to {last}")
    start, end = (int(m[:4]) * 12 + int(m[5:]) - 1 for m in (first, last))
    return [f"{i // 12}-{i % 12 + 1:02}" for i in range(start, end + 1)]


def published_on(cover):
    day = normalize("NFKC", cover.splitlines()[0])
    match = re.fullmatch(r"(平成|令和)(元|[0-9]+)年([0-9]+)月([0-9]+)日(?:\([月火水木金土日]\))?", "".join(day.split()))
    if not match:
        raise ValueError("Unrecognized publication date on the REINS cover")
    year = (1988 if match[1] == "平成" else 2018) + int(match[2].replace("元", "1"))
    return date(year, int(match[3]), int(match[4])).isoformat()


def table_file(month, digest):
    return f"tables/{month}-{digest[:12]}.json"


def manifest_for(dataset, editions):
    return {
        "dataset": dataset, "source": SOURCE, "sourceAttribution": ATTRIBUTIONS[dataset],
        "terms": SOURCE + "#katsuyo", "from": START[dataset], "through": editions[-1]["month"],
        "editions": editions,
    }


def read_manifest(raw, dataset):
    manifest = json.loads((raw / "manifest.json").read_bytes())
    editions = manifest["editions"]
    if not editions or manifest != manifest_for(dataset, editions):
        raise ValueError("Invalid RETPC manifest or source")
    previous, seen = START[dataset], set()
    for entry in editions:
        month, digest = entry["month"], entry["pdfSha256"]
        if (set(entry) != {"month", "releasedOn", "url", "pdfBytes", "pdfSha256", "file", "tableSha256"}
                or not SHA.fullmatch(digest) or not SHA.fullmatch(entry["tableSha256"])
                or entry["url"] != report_url(dataset, month) or entry["file"] != table_file(month, digest)
                or digest in seen or type(entry["pdfBytes"]) is not int or not 0 < entry["pdfBytes"] <= PDF_LIMIT
                or month < previous or date.fromisoformat(entry["releasedOn"]).isoformat()[:7] <= month):
            raise ValueError("Unexpected RETPC edition, order, date, URL or digest")
        previous = month
        seen.add(digest)
    return manifest


def verify_summary(row, detail, previous):
    # Published prices are rounded to whole ten-thousand yen, changes to 0.01%.
    for field, change, rounding in (
        ("contract_count", "contract_count_yoy_pct", 0),
        ("average_price_man_yen", "average_price_yoy_pct", 0.5),
    ):
        value, prior = row[field], previous[field]
        if value != detail[field] or prior is None or prior <= rounding:
            raise ValueError("Regional summary and historical REINS contract table disagree")
        low = ((value - rounding) / (prior + rounding) - 1) * 100
        high = ((value + rounding) / (prior - rounding) - 1) * 100
        if not low - 0.005001 <= row[change] <= high + 0.005001:
            raise ValueError("REINS year-on-year comparison disagrees with the 13-month table")


def read_tables(raw, dataset, entry):
    file = raw / entry["file"]
    data = file.read_bytes()
    if sha256(data).hexdigest() != entry["tableSha256"]:
        raise ValueError(f"Statistical table digest mismatch: {file}")
    obj = json.loads(data)
    month = entry["month"]
    allowed = {"1", "4", "7", "8"} if dataset == ACTIVITY else {"1", *map(str, range(6, 17))}
    if dataset == CONTRACTS and month >= SUMMARY_START:
        allowed.update(("2", "4"))
    if (set(obj) != {"sourceAttribution", "source", "pdfSha256", "pages"}
            or obj["sourceAttribution"] != ATTRIBUTIONS[dataset] or obj["source"] != entry["url"]
            or obj["pdfSha256"] != entry["pdfSha256"] or obj["pages"].keys() != allowed):
        raise ValueError(f"Incorrect statistical table provenance: {file}")
    pages = ["\n".join(obj["pages"].get(str(num), [])) for num in range(1, 17)]
    if published_on(pages[0]) != entry["releasedOn"]:
        raise ValueError(f"Date on cover and retained metadata differ: {file}")
    text = "\f".join(pages)
    if dataset == ACTIVITY:
        definitions = "".join(normalize("NFKC", pages[3]).split())
        expected = "、".join(f"「{name}」は、{members}" for name, members in ACTIVITY_DEFINITIONS.items())
        if not definitions.endswith(expected + "をいう。4"):
            raise ValueError("Unexpected REINS activity regional definition")
        return parse_activity(text, month), None
    series = parse_contracts(text, month)
    if month < SUMMARY_START:
        if (not all(f"{region} {members}" in pages[5].splitlines() for region, members in REGIONS.items())
                or "データの価格、㎡単価、面積、築年数は平均値である" not in "".join(pages[5].split())):
            raise ValueError("Unexpected historical REINS contract definition")
        return series, None
    summary = extract(text, month)
    summary["source_sha256"] = entry["pdfSha256"]
    previous = series[min(series)]
    for kind, info in summary["series"].items():
        for row in info["rows"]:
            region = row["region"]
            verify_summary(row, series[month][region][kind], previous[region][kind])
    return series, summary


def geography(dataset):
    blocks = REGIONS if dataset == CONTRACTS else ACTIVITY_REGIONS[1:]
    codes = {"全国": "00", **{name: BLOCKS[name] for name in blocks}}
    if dataset == CONTRACTS:
        codes.update(PREFECTURE_CODES)
    return codes


def release_files(raw, dataset):
    manifest = read_manifest(raw, dataset)
    editions = manifest["editions"]
    names = {item["file"] for item in editions}
    if {str(p.relative_to(raw)) for p in raw.rglob("*") if p.is_file()} != names | {"manifest.json"}:
        raise ValueError("Unexpected or missing retained RETPC tables")
    periods, provenance, files = {}, {}, {}
    for entry in editions:
        observations, summary = read_tables(raw, dataset, entry)
        for month, areas in observations.items():
            if month < START[dataset]:
                continue
            # Keep the original source for unchanged rows. An official correction
            # replaces the month's public values, retaining both table versions.
            if periods.get(month) != areas:
                periods[month] = areas
                provenance[month] = entry["pdfSha256"]
        if summary:
            files[f"{entry['month']}.json"] = (json.dumps(summary, ensure_ascii=False, indent=2) + "\n").encode()
    through = manifest["through"]
    timeline = months(START[dataset], through)
    if sorted(periods) != timeline:
        raise ValueError("Missing or extra months in the REINS history")
    if dataset == CONTRACTS and through >= SUMMARY_START:
        if set(files) != {f"{m}.json" for m in months(SUMMARY_START, through)}:
            raise ValueError("Missing monthly summary for a retained REINS edition")
    codes = geography(dataset)
    coverage = REGIONS if dataset == CONTRACTS else ACTIVITY_DEFINITIONS
    parts = {
        "dataset": dataset, "from": timeline[0], "through": through,
        "sourceAttribution": ATTRIBUTIONS[dataset], "terms": manifest["terms"],
        "processedBy": "街模様", "methodology": METHODS[dataset],
        "warning": "2025年1月の登録システム改修が成約報告件数に影響した可能性がある。",
    }
    catalog = {
        **parts, "areas": {}, "reportsByMonth": provenance,
        "reports": {item["pdfSha256"]: {k: item[k] for k in ("month", "url", "releasedOn")} for item in editions},
    }
    for name, code in codes.items():
        file = f"areas/{code}.json"
        meta = {"areaName": name, "areaCode": code}
        if name in coverage:
            meta["prefectures"] = re.split("[・、]", coverage[name])
        if dataset == CONTRACTS and name == "北陸":
            meta["qualityNotes"] = [{
                "propertyType": "existing_condominium", "field": "average_age_years",
                "useForComparison": False,
                "reason": "北陸の公表値と3県の件数加重平均に丸めでは説明できない差がある月を含む。公表値をそのまま収録。",
            }]
        rows = [{"month": m, **periods[m][name]} for m in timeline]
        files[file] = json_bytes({**parts, **meta, "rows": rows})
        catalog["areas"][code] = {**meta, "path": file, "sha256": sha256(files[file]).hexdigest()}
    catalog["version"] = sha256(json_bytes(catalog)).hexdigest()
    files["current.json"] = json_bytes(catalog)
    return files


def write_files(output, files):
    for name, content in files.items():
        path = output / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(content)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=START, required=True)
    parser.add_argument("--raw", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        write_files(args.output, release_files(args.raw or DATA / "raw" / args.source, args.source))
    except (OSError, ValueError, TypeError, KeyError, IndexError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
