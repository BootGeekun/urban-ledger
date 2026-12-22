"""Municipal school enrolment, after-school clubs and child medical expense subsidies."""

from family_school_pdfs import MEDICAL_TITLE, parse_club_report, parse_clubs, parse_medical, pdf_text
from family_school_sources import CFA, ESTAT, TABLES, releases_for, validate_discovery
from family_school_tables import parse_school_book, school_values
from publish_reins import PREFECTURE_CODES


SECTIONS = {"school": "schools", "club": "afterSchool", "medical": "medicalAid"}
SCHOOL_NOTES = [
    "学校・園の所在地別に、設置者計の在籍者を集計。政令指定都市は行政区別。居住地別の子どもの人数とは異なります。",
    "東京都外・大阪市外の行は全国計の検算だけに使用し、特定の市区町村に割り振っていません。",
    "義務教育学校は小学校・中学校と別に集計し、1〜6学年を前期課程、7〜9学年を後期課程としています。",
    "幼稚園・幼保連携型認定こども園は在園者数。保育所等の利用者と重なるため合算はできません。",
]
CLUB_NOTES = [
    "各市町村の状況を使用。政令指定都市は市全体の値です。速報値のため後日修正される場合があります。",
    "待機児童は申し込んでも登録できなかった児童。居場所確保要支援児童は、待機児童から自治体が関わる"
    "別の居場所事業を利用している児童を除いた人数です。",
    "事業未実施は人数を空欄とし、実施自治体の0人と区別します。個別のクラブの空きは分かりません。",
]
MEDICAL_NOTES = [
    "別紙3の市区町村用を使用。政令指定都市は市全体の制度です。通院と入院で対象年齢、所得制限、一部自己負担を分けています。",
    "学生に限る等の注記は対象自治体に併記。行の重複・記載なしは判定を保留し、他の年度から補っていません。",
    "制度の調査時点の情報です。申請条件、保険診療の範囲、対象外費用やその後の改定は自治体にご確認ください。",
]


def discover(*, fetch, kind):
    """Look up asset URLs and release identifiers without downloading workbooks or PDFs."""
    return releases_for(fetch, kind)


def _source(kind, entry):
    year = entry["year"]
    month = 4 if kind == "medical" else 5
    result = {
        "id": f"{kind}-{year}", "url": entry["url"], "pageUrl": entry["listingUrl"],
        "period": f"{year}年{month}月1日", "processing": "街模様が原資料を抽出・加工",
    }
    if kind == "school":
        key = entry["key"]
        school, table, _ = TABLES[key]
        result.update({
            "id": f"school-{year}-{key}", "name": f"学校基本調査・{school} {table}（計）",
            "publisher": "文部科学省", "terms": ESTAT + "/terms-of-use",
            "license": "政府統計の総合窓口（e-Stat）利用規約", "notes": SCHOOL_NOTES,
            **{k: entry[k] for k in ("table", "statisticalTableId", "publishedOrUpdated", "fileId", "releaseCount")},
        })
    else:
        result.update({"publisher": "こども家庭庁", "terms": CFA + "/copyright-policy",
                       "license": "公共データ利用規約（第1.0版）"})
        if kind == "club":
            result.update({"name": "放課後児童クラブの実施状況（速報値）", "notes": CLUB_NOTES})
        else:
            result.update({"name": MEDICAL_TITLE + "（別紙3・市区町村用）", "notes": MEDICAL_NOTES})
    return result


def _school_year(fetch, entries, school_names, sources):
    year = entries[0]["year"]
    annual = {}
    names = None
    for entry in entries:
        key = entry["key"]
        locations, totals = parse_school_book(fetch(entry["url"]), key, PREFECTURE_CODES, school_names)
        observed = {code: name for code, (name, _) in locations.items()}
        if names is not None and names != observed:
            raise ValueError(f"{year}: school types have inconsistent area coverage")
        names = observed
        source = _source("school", entry)
        sources.append({**source, **totals})
        for code, (_, counts) in locations.items():
            row = annual.setdefault(code, {"year": year, "asOf": f"{year}-05-01", "sourceIds": []})
            row.update(school_values(key, counts))
            row["sourceIds"].append(source["id"])
    return annual


def _pdf_year(fetch, kind, entry, municipalities, sources, listing):
    year = entry["year"]
    text = pdf_text(fetch(entry["url"]))
    parse = parse_clubs if kind == "club" else parse_medical
    rows = parse(text, year, municipalities)
    source = _source(kind, entry)
    common = {"year": year, "asOf": f"{year}-04-01", "sourceId": source["id"]}
    if kind == "club":
        common.update(asOf=f"{year}-05-01", preliminary=True)
        if year in listing.get("retainedPreliminaryYears", []):
            source["annualReportUrl"] = next(r["url"] for r in listing["annualReports"] if r["year"] == year)
            source["notes"] = [*CLUB_NOTES, "同年度の年次報告の公表後も、市区町村別の値は取得済みの速報値です。"]
    sources.append(source)
    return {code: {**common, **values} for code, values in rows.items()}


def _reported_waits(fetch, entry, municipalities, sources, areas):
    year = entry["year"]
    rows, cities, threshold = parse_club_report(pdf_text(fetch(entry["url"])), year, municipalities)
    source = {
        **_source("club", entry), "id": f"club-report-{year}",
        "name": "放課後児童健全育成事業（放課後児童クラブ）の実施状況（年報）",
        "notes": [
            f"5月1日の待機児童数。年報{cities}ページの指定都市・中核市別の表と、"
            f"{threshold}ページの待機児童が50人以上いる市区町村の表を照合しました。",
            "市区町村名と人数の掲載がある地域だけを収録。未掲載は0人や事業未実施を意味しません。"
            "政令指定都市は市全体の値です。",
            "5月の確報値です。10月の速報値や翌年の5月の速報値とは区別しています。",
        ],
    }
    sources.append(source)
    for code in municipalities.values():
        series = areas[code]["afterSchool"]
        series.setdefault("reportedWaits", []).append({
            "year": year, "asOf": f"{year}-05-01", "sourceId": source["id"], "preliminary": False,
            "status": "reported" if code in rows else "notListed",
            **rows.get(code, {"waiting": None, "note": None}),
        })


def collect(*, fetch, municipalities, years, school_names=None, discovery=None):
    """Collect only requested sources. A retained discovery record bypasses all HTML fetches."""
    if not years or not set(years).issubset(SECTIONS):
        raise ValueError("Expected one or more school, medical or club series")
    sources, areas = [], {}
    for kind, section in SECTIONS.items():
        if kind not in years:
            continue
        selected = sorted(years[kind])
        if not selected or len(selected) != len(set(selected)):
            raise ValueError(f"Empty or repeated {kind} survey years")
        if discovery is None:
            listing = releases_for(fetch, kind, selected)
        else:
            listing = discovery[kind]
            validate_discovery(kind, listing)
        if not set(selected).issubset(listing["years"]):
            raise ValueError(f"Requested {kind} survey year unavailable")
        previous = None
        for year in selected:
            entries = [e for e in listing["releases"] if e["year"] == year]
            if kind == "school":
                data = _school_year(fetch, entries, school_names, sources)
            else:
                data = _pdf_year(fetch, kind, entries[0], municipalities, sources, listing)
            if previous is not None and previous != data.keys():
                raise ValueError(f"{year}: inconsistent year-to-year coverage for {kind}")
            previous = set(data)
            for code, row in data.items():
                series = areas.setdefault(code, {}).setdefault(section, {"annual": []})
                series["annual"].append(row)
        if kind == "club" and listing.get("reportYears"):
            for report in listing["annualReports"]:
                _reported_waits(fetch, report, municipalities, sources, areas)
    return {"sources": sources, "areas": dict(sorted(areas.items()))}
