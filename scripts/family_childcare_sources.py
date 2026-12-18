"""Find CFA April observations and municipality-wide plans without downloading attachments."""

import re
from urllib.parse import urljoin

from family_school_sources import CFA, Listing
from publish_reins import PREFECTURE_CODES


ACTUAL_INDEX = CFA + "/policies/hoiku/torimatome"
PLAN_INDEX = CFA + "/policies/hoiku/shin-plan-jisshikeikaku"
ACTUAL_TITLE = "保育所等関連状況取りまとめ"
PLAN_TITLE = "保育提供体制の確保のための実施計画"
# The 2023 workbook has only totals. Age-specific observations start one year
# before the first edition of the 2025–29 plan.
FIRST_OBSERVATION, FIRST_YEAR, TARGET_YEAR = 2024, 2025, 2029
# Check the release notes before removing a provisional flag. The status below
# is from page 1 of the full CFA report, not an inference from any municipal row.
PROVISIONAL = {
    2026: "全体版1ページによると、熊本県内の数値が未確定のため、2026年4月の集計は暫定値です。",
}
ASSET = re.compile(re.escape(CFA + "/assets/contents/node/basic_page/field_ref_resources/")
                   + r"[0-9a-f-]+/[0-9a-f]+/[a-zA-Z0-9_%.-]+\.xlsx")
ACTUAL_NOTES = [
    "各年4月1日時点。申込者には既に利用している人を含みます。新規の申込件数や入園倍率ではありません。",
    "特定の保育園等のみ希望、育児休業中、求職活動を休止中の人数は原表の待機児童とは別の区分です。"
    "待機児童が0人でも、希望園の空きや入園を保証するものではありません。",
    "定員は計画と照合するため、参考表の保育所、幼保連携型認定こども園、幼稚園型認定こども園等、"
    "地域型保育事業、特例保育等、企業主導型保育事業、地方単独事業の7区分を合計。"
    "概要の保育所等利用定員に対応する前4区分の計も別に収録しています。",
    "申込者と待機児童は1歳と2歳が別、定員は1・2歳の合計です。定員と申込者の差は空き枠を表しません。",
]
PLAN_NOTES = [
    "都道府県別の市区町村全域表を使用。申込者数は保育ニーズの見込み、利用定員数は整備量の計画で、"
    "いずれも対象年4月1日の値です。将来の待機児童数や個別の園の状況を示すものではありません。",
    "各版の実績欄を同年の参考表と照合。申込者数、定員、待機児童数の総数と年齢別のいずれかに差がある場合、"
    "対象年の値が欠ける場合や端数がある場合は、同じ2029年4月を対象とした改定差の算出を保留します。",
    "改定差は新しい年度版から前の年度版を引いた値。0人は増減なし、値なしは比較保留です。",
]


def _index_pages(fetch, index):
    prefix = index + ("/r" if index == ACTUAL_INDEX else "/teikyo-taisei-r")
    first = FIRST_OBSERVATION if index == ACTUAL_INDEX else FIRST_YEAR
    pages = {}
    for label, href in Listing(fetch(index)).links:
        match = re.fullmatch(r"令和([0-9]{1,2})年度", label)
        if not match or (year := 2018 + int(match[1])) < first:
            continue
        url = urljoin(index, href)
        if year in pages or url.removesuffix("/") != prefix + str(year - 2018):
            raise ValueError(f"Unexpected or repeated childcare edition on {index}: {label}")
        pages[year] = url
    if not pages or sorted(pages) != list(range(first, max(pages) + 1)):
        raise ValueError(f"Missing childcare editions on {index}")
    return dict(sorted(pages.items()))


def _annual_link(body, year, url):
    listing = Listing(body)
    period = f"(令和{year - 2018}年4月1日)"
    title = _annual_title(year)
    links = [urljoin(url, href) for name, href in listing.links
             if name.startswith(f"(参考){title}{period}(Excel/")]
    if not listing.title.startswith(ACTUAL_TITLE + period) or len(links) != 1:
        raise ValueError(f"Expected one municipal enrolment and capacity file for April {year}")
    return {"page": url, "url": links[0]}


def _annual_title(year):
    return "申込者の状況" if year == 2024 else "定員・申込者の状況"


def _plan_links(body, year, url):
    listing = Listing(body)
    if not listing.title.startswith(f"各市区町村の「{PLAN_TITLE}」(令和{year - 2018}年度)"):
        raise ValueError(f"Unexpected childcare plan page for {year}")
    workbooks = {}
    # Adopted areas are separate ZIPs. Only the prefecture Excel links cover whole municipalities.
    for label, href in listing.links:
        pref, marker, _ = label.partition("(Excel/")
        if not marker or pref not in PREFECTURE_CODES:
            continue
        if pref in workbooks:
            raise ValueError(f"Duplicate {year} plan for {pref}")
        workbooks[pref] = urljoin(url, href)
    return {"page": url, "workbooks": workbooks}


def _checked_links(actual, plans):
    links = []
    for kind, items in (("actual", actual), ("plans", plans)):
        for key, item in sorted(items.items()):
            year = int(key)
            if kind == "actual":
                page = f"{ACTUAL_INDEX}/r{year - 2018}"
                links.append(item["url"])
            else:
                page = f"{PLAN_INDEX}/teikyo-taisei-r{year - 2018}"
                if item["workbooks"].keys() != PREFECTURE_CODES.keys():
                    raise ValueError(f"Expected exactly 47 prefecture plan files for {year}")
                links.extend(item["workbooks"][pref] for pref in PREFECTURE_CODES)
            if item["page"].removesuffix("/") != page:
                raise ValueError(f"Unexpected {kind} landing page for {year}")
    if len(links) != len(set(links)) or not all(ASSET.fullmatch(url) for url in links):
        raise ValueError("Duplicate or non-CFA childcare workbook URL")
    return links


def validate_discovery(result):
    actual, plans = result["actualYears"], result["planYears"]
    if (not actual or not all(type(y) is int and FIRST_OBSERVATION <= y < FIRST_YEAR + 100 for y in actual)
            or actual != list(range(FIRST_OBSERVATION, max(actual) + 1))):
        raise ValueError("Incomplete or inconsistent childcare source list")
    # A new survey may arrive before the next plan edition.
    common = [year for year in actual if year >= FIRST_YEAR]
    if (plans not in (common, common[:-1]) or len(plans) < 2
            or result["years"] != actual or set(result["actual"]) != set(map(str, actual))
            or set(result["plans"]) != set(map(str, plans))
            or result["links"] != _checked_links(result["actual"], result["plans"])):
        raise ValueError("Incomplete or inconsistent childcare source list")


def discover(*, fetch):
    actual_pages = _index_pages(fetch, ACTUAL_INDEX)
    plan_pages = _index_pages(fetch, PLAN_INDEX)
    actual = {str(y): _annual_link(fetch(page), y, page) for y, page in actual_pages.items()}
    plans = {str(y): _plan_links(fetch(page), y, page) for y, page in plan_pages.items()}
    result = {
        "years": list(actual_pages), "actualYears": list(actual_pages), "planYears": list(plan_pages),
        "links": _checked_links(actual, plans), "actual": actual, "plans": plans,
    }
    validate_discovery(result)
    return result


def source(year, entry, *, plan=False):
    name = PLAN_TITLE + "（市区町村全域）" if plan else ACTUAL_TITLE + "（参考）" + _annual_title(year)
    info = {
        "id": f"childcare-plan-{year}" if plan else f"childcare-{year}",
        "name": name, "publisher": "こども家庭庁", "url": entry["page"] if plan else entry["url"],
        "pageUrl": entry["page"], "period": f"{year}年度版" if plan else f"{year}年4月1日",
        "terms": CFA + "/copyright-policy", "license": "公共データ利用規約（第1.0版）",
        "processing": "街模様が原資料を抽出・加工", "notes": list(PLAN_NOTES if plan else ACTUAL_NOTES),
    }
    if plan:
        info["workbooks"] = entry["workbooks"]
    elif year in PROVISIONAL:
        info["notes"].append(PROVISIONAL[year])
    return info
