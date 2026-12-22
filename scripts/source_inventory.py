"""Offline inventory and dated publication candidates. No refresh, network access or approvals."""

import argparse
import csv
from datetime import datetime
import json
import re
from pathlib import Path
import sys

from collection_domains import domain, PENDING_STATS
from collect_development_discovery import SOURCES as DISCOVERY
from collect_project_history import SOURCES as INDIVIDUAL
from observatory.catalog import FEEDS
from observatory.editions import verify
from observatory.inputs import require
from observatory.quality import status
from observatory.views import EXPOSED
from project_collection_schedule import CHECK_INTERVAL, PENDING_PROJECTS
from project_history_index import index_path
from project_sources import COLLECTOR_DOMAINS
from release_calendar import JST, ONE_OFF, WINDOWS
from source_registry import SOURCES, FAMILY_SOURCES, REINS_REPORTS
from source_update_pr import TITLES

ROOT = Path(__file__).resolve().parents[1]
LABELS = {
    "domain": "出典ドメイン",
    "source": "収集ID",
    "title": "資料名",
    "channel": "処理",
    "hours": "通常の確認間隔（時間）",
    "boost": "公表期の短縮",
    "retention": "保存",
    "basis": "時点の意味",
    "period": "収録時点",
    "availability": "利用範囲",
    "health": "資料の状態",
    "scope": "読み方",
    "url": "参照先",
    "publication": "配布ページ",
}


def publication(code, url):
    if code == "meguro-childcare":
        return "https://data.bodik.jp/dataset/131105_available_child_care"
    match = re.fullmatch(r"(https://[0-9a-z.-]+)/api/3/action/package_show[?]id=([a-z0-9_-]+)", url)
    return f"{match[1]}/dataset/{match[2]}" if match else url


def load(root, path):
    return json.loads((root / path).read_bytes())


def existing(root, code):
    folder = root / "data/raw" / code
    if code == "retail-rent":
        href = load(root, "data/raw/rent/retail-prices/current.json")["source_url"]
    elif code == "appraisal-roads":
        href = "https://www.reinfolib.mlit.go.jp/help/apiManual/"
    else:
        if code in ("census-small-areas", "osaka-standard-roads"):
            folder = max(x for x in folder.iterdir() if x.is_dir() and x.name.isdigit())
        if code == "housing-starts":
            folder /= "estat-table18"
        d = load(folder, "manifest.json")
        if code in FAMILY_SOURCES:
            discovery = d["discovery"]
            if code == "family-childcare":
                href = discovery["actual"][max(discovery["actual"])]["page"]
            else:
                href = (discovery.get("annualReports") or discovery["releases"])[-1]["listingUrl"]
            return href, "最新の調査年", str(max(discovery["years"]))
        if code == "property-assessments":
            href = d["sources"][-1]["source"]
        elif code == "property-tax-receipts":
            href = d["sources"][-1]["parts"][-1]["source"]
        elif code == "nta-road-maps":
            href = d["sources"][-1]["mapUrl"]
        elif code == "land-prices":
            href = d["catalog_url"]
        else:
            href = d.get("sourceUrl") or d["source"]
    published = load(root, "data/published/" + code + "/current.json")
    if code in REINS_REPORTS:
        periods = sorted({str(r["period"]) for r in published["reports"].values()})
        return href, "掲載表の各対象期", " / ".join(periods)
    if code.endswith("-sale-offers"):
        return href, "観測日", max(r["observedOn"] for r in published["observations"])
    period = (
        published.get("through")
        or published.get("year")
        or published.get("asOf")
        or published["years"][-1]
    )
    return href, "収録対象", str(period)


def inventory(root=ROOT, today=None):
    today = today or datetime.now(JST).date()
    for code, source in SOURCES.items():
        channel = "定期確認" if source.scheduled else "週次の独立起動"
        retention = "既存の版管理"
        usage = "既存の集計・配信"
        state = "既存"
        scope = ""
        title = TITLES[code].removesuffix("を更新")
        if code in FEEDS:
            feed = FEEDS[code]
            url = feed.index
            data = load(root, "data/published/" + code + "/current.json")
            state = status(code, data, today)["status"]
            period = data["through"]
            basis = (
                "推計最終年"
                if state == "projection"
                else ("調査年" if feed.kind == "calendar" else "収録対象")
            )
            if feed.kind == "archive-check":
                basis = "照合対象の調査年"
                period = " / ".join(sorted({r["period"] for r in data["rows"]}))
                usage = "採用原表・目録の訂正検知"
            elif feed.kind == "discovery":
                basis = "候補資料の最新日"
                usage = "発表候補・案件化は別途判定"
            elif feed.kind == "calendar":
                usage = "公表予定と統計表の掲載"
            else:
                usage = "地域別の参照対象" if code in EXPOSED else "台帳内で確認"
            title = feed.title
            scope = feed.scope
            retention = "変更時に観測版を追記" if feed.archive else "現行集計と入力の照合記録"
        else:
            url, basis, period = existing(root, code)
        yield dict(
            domain=domain(url),
            source=code,
            title=title,
            channel="定期取得の承認待ち" if code in PENDING_STATS else channel,
            hours=source.interval_hours if source.scheduled else 168,
            boost="あり" if code in WINDOWS or code in ONE_OFF else "",
            retention=retention,
            basis=basis,
            period=period,
            availability=usage,
            health=state,
            scope=scope,
            url=url,
            publication=publication(code, url),
        )
    specs = {**DISCOVERY, **INDIVIDUAL}
    require(
        specs.keys() == COLLECTOR_DOMAINS.keys(), "Collector IDs and their reporting domains diverged"
    )
    for code, site in COLLECTOR_DOMAINS.items():
        spec = specs[code]
        observed = load(root, index_path(code))["observations"][-1]["observedAt"]
        yield dict(
            domain=site,
            source=code,
            title=spec["project"],
            channel="定期取得の承認待ち" if code in PENDING_PROJECTS else "開発計画",
            hours=int(CHECK_INTERVAL.total_seconds() / 3600),
            boost="",
            retention="観測履歴を追記",
            basis="観測日時（UTC）",
            period=observed,
            availability="開発計画の記録",
            health="既存",
            scope=spec["publisher"],
            url=spec["url"],
            publication=spec["url"],
        )


def publication_routes(root=ROOT):
    """List permitted update paths. Some writers may only correct existing records."""
    from observatory.adoptions import LINKS
    from source_update_pr import SOURCE_PATHS
    from verify_public_data import MONTHLY_OUTPUTS, PROJECT_REPORTS

    # Multiple collectors can rebuild the same derived data, e.g. station land prices.
    writers = {}
    for source, paths in SOURCE_PATHS.items():
        for path in paths:
            if path.startswith("data/published/"):
                writers.setdefault(path.split("/")[2], set()).add(source)
    pending = PENDING_STATS | PENDING_PROJECTS
    for folder in sorted((root / "data/published").iterdir()):
        if not folder.is_dir():
            continue
        name = folder.name
        if name in writers:
            route, ids = "source", writers[name]
        elif name in LINKS:
            route, ids = "retained", {LINKS[name]}
        elif name in ("project-history", "project-history-index"):
            route, ids = "history", set(COLLECTOR_DOMAINS)
        elif name in MONTHLY_OUTPUTS:
            route, ids = "monthly", set()
        elif name == PROJECT_REPORTS:
            route, ids = "editorial", set()
        elif name == "urban-district-plans-comparison":
            # The monitor covers the latest year. The comparison also uses the retained prior year.
            route, ids = "comparison", {LINKS["urban-district-plans"]}
        else:
            raise ValueError(f"Missing publication route for {name}")
        row = dict(dataset=name, route=route, recurring=sorted(ids - pending), pending=sorted(ids & pending))
        if route == "monthly":
            # Include the input names from this edition. They do not directly write the monthly report.
            row["inputs"] = sorted(load(folder, "current.json")["sourceVersions"])
        yield row


def signals(root=ROOT):
    """One row per document. A link dropping off a website is not a project cancellation."""
    from observatory.announcements import compare, history
    from project_links.records import inventory as evidence

    notices = []
    for code, feed in FEEDS.items():
        if feed.kind != "discovery":
            continue
        state = verify(root, code)
        editions = []
        previous = state["current"]
        while previous:
            doc = load(root, f"data/raw/{code}/objects/{previous}.json")
            entry = state["history"][previous]
            editions.append((entry["capturedAt"], doc["rows"]))
            previous = entry["previous"]
        for notice in history(reversed(editions)):
            notices.append({"source": code, "domain": domain(feed.index), **notice})
    yield from compare(notices, evidence(root)["records"])


def candidate_summary(rows):
    current = [row for row in rows if row["seenInLatest"]]
    links = sum(bool(row["officialRecordCandidates"]) for row in current)
    related = sum(bool(row["relatedNotices"]) for row in current)
    delays = sum(row["noticeType"] in ("withdrawal_mentioned", "delay_mentioned") for row in current)
    return (
        f"事業者等の発表候補　直近の抽出範囲に{len(current)}資料。既存の記録と名称が一致する資料は{links}件、"
        f"他の発表と照合する資料は{related}件、延期・中止に関する語を含む資料は{delays}件です。"
        "内訳は重複します。事業数や開業実績には加算しません。"
    )


def adoption_summary(rows):
    from observatory.retained import TENURE

    counts = []
    for label, metadata in (("原本", False), ("掲載版", True)):
        group = [r for r in rows if (r["dataset"] == TENURE) == metadata]
        matched = sum(r["matched"] for r in group)
        expected = sum(r["expected"] for r in group)
        counts.append(f"{label} {matched}/{expected}件が一致")
    lines = [f"採用済み{len(rows)}系列と直近の保存記録の照合　" + "、".join(counts) + "。"]
    for row in rows:
        if row["state"] != "matches":
            lines.append(
                f"- 要確認　`{row['dataset']}`（`{row['source']}`）"
                f"　内容変更 {row['revised']} 件、対応なし {row['unmatched']} 件"
            )
    return "\n".join(lines)


def sheet(value):
    value = str(value)
    if value.lstrip().startswith(("=", "+", "-", "@")) or any(c in value for c in "\n\r\t"):
        raise ValueError("Unexpected spreadsheet value")
    return value


def main():
    command = argparse.ArgumentParser(description=__doc__)
    mode = command.add_mutually_exclusive_group()
    mode.add_argument("--csv", action="store_true")
    mode.add_argument("--candidates", action="store_true")
    mode.add_argument("--candidate-summary", action="store_true")
    mode.add_argument("--adoption-summary", action="store_true", help="Report retained-file differences in CI")
    mode.add_argument("--shared-reports", action="store_true", help="Compare editions of shared REINS originals")
    mode.add_argument(
        "--outputs", action="store_true",
        help="List permitted publication paths, including correction-only writers. Does not attest collection.",
    )
    mode.add_argument(
        "--adoptions",
        action="store_true",
        help="Compare the last adopted files and the latest retained observations",
    )
    args = command.parse_args()
    if args.outputs:
        print(json.dumps(list(publication_routes()), ensure_ascii=False, indent=2))
        return
    if args.shared_reports:
        import shared_reins_reports as shared_reports

        rows = shared_reports.reconcile(ROOT)
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        if any(row["state"] != "matches" for row in rows):
            raise SystemExit(2)
        return
    if args.adoptions or args.adoption_summary:
        from observatory.adoptions import reconcile

        rows = list(reconcile(ROOT))
        if args.adoption_summary:
            import shared_reins_reports as shared_reports

            print(adoption_summary(rows))
            print()
            print(shared_reports.summary(shared_reports.reconcile(ROOT)))
            return
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        if any(row["state"] != "matches" for row in rows):
            raise SystemExit(2)
        return
    if args.candidate_summary:
        print(candidate_summary(signals()))
        return
    if args.candidates:
        from observatory.announcements import editorial_queue

        rows = editorial_queue(signals())
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    rows = sorted(inventory(), key=lambda x: (x["domain"], x["source"]))
    if args.csv:
        writer = csv.writer(sys.stdout)
        writer.writerow(LABELS.values())
        writer.writerows([sheet(row[key]) for key in LABELS] for row in rows)
        return
    print(
        json.dumps(
            {
                "domains": len({r["domain"] for r in rows}), "targets": len(rows),
                "pendingRecurringApproval": sorted(PENDING_STATS | PENDING_PROJECTS),
                "items": rows,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
