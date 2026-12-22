"""Source health is independent from whether the last fetch succeeded."""

from datetime import date
from .catalog import FEEDS

# Deliberately conservative follow-up thresholds. A lack of announcements is not an outage.
AGE_DAYS = {
    "meguro-childcare": 55,
    "yokohama-childcare": 60,
    "sakai-childcare": 65,
    "osaka-nursery-tables": 60,
    "osaka-nursery-attachments": 60,
    "osaka-childcare-guides": 60,
    "kobe-arrivals": 90,
    "kyoto-moves": 90,
    "kawasaki-demography": 90,
    "saitama-town-population": 60,
    "fukuoka-district-population": 210,
    "nagoya-childcare-capacity": 360,
    "osaka-police-directory": 550,
    "sapporo-ward-population": 550,
    "migration-origins": 620,
    "migration-age-balance": 620,
    "flat35-used-condo": 730,
    "district-plan-inventory": 750,
    "redevelopment-inventory": 750,
    "tokyo-metro-progress": 210,
}


def status(code, payload, today):
    if FEEDS[code].kind == "archive-check":
        return {"status": "edition-check"}
    if FEEDS[code].kind == "calendar":
        waiting = [r for r in payload["rows"] if r["status"] == "planned"]
        overdue = [
            r["key"]
            for r in waiting
            if r["schedule"] and r["schedule"] < today.isoformat()[: len(r["schedule"])]
        ]
        return {
            "status": "check-publication" if overdue else "document-index",
            "linked": len(payload["rows"]) - len(waiting),
            "waiting": len(waiting),
            "overdue": sorted(overdue),
        }
    if code == "address-format":
        (r,) = payload["rows"]
        if today.isoformat() > r["freezeEnd"]:
            return {"status": "confirm-current-release", "transition": r["transition"]}
        if today.isoformat() >= r["freezeStart"]:
            return {"status": "announced-pause", "through": r["freezeEnd"]}
        return {"status": "announced-transition", "transition": r["transition"]}
    if code in ("household-outlook", "projected-age-structure"):
        return {"status": "projection", "projectionThrough": payload["through"]}
    if code not in AGE_DAYS:
        return {"status": "reference-only" if FEEDS[code].kind == "facts" else "document-index"}
    origin = payload["through"]
    if code == "sakai-childcare":
        origin = min(row["observedOn"] for row in payload["rows"])
    if code in ("osaka-childcare-guides", "osaka-nursery-tables", "osaka-nursery-attachments"):
        origin = min(row["referenceMonth"] for row in payload["rows"])
    # A reference year is not a publication date. Use the last day of a year.
    observed = date.fromisoformat(origin + "-12-31" if len(origin) == 4 else (origin + "-01")[:10])
    age = (today - observed).days
    result = (
        "future-reference" if age < 0 else "check-publication" if age > AGE_DAYS[code] else "in-range"
    )
    return {"status": result, "reference": origin, "reviewAfterDays": AGE_DAYS[code]}


def turnover(previous, current):
    """Separate additions from revisions or index rotation. Removed URLs do not imply cancellation."""

    def rows(payload):
        if payload.get("kind") == "discovery":
            return {r["key"]: (r["period"], r["titleHash"]) for r in payload["rows"]}
        return {(r["area"], r["period"], r["key"]): r for r in payload["rows"]}

    old, new = rows(previous), rows(current)
    return {
        "added": len(new.keys() - old.keys()),
        "absent": len(old.keys() - new.keys()),
        "revised": sum(old[k] != new[k] for k in old.keys() & new.keys()),
    }


def describe_change(code, previous, current):
    """Summaries run with publication privileges. Include only normalized dates and counts."""
    from .editions import validate

    validate(code, previous)
    validate(code, current)
    changes = turnover(previous, current)
    dates = f"資料の対象時点 {previous['through']} → {current['through']}"
    rows = f"収録行数 {len(previous['rows']):,} → {len(current['rows']):,}"
    breakdown = (
        f"追加 {changes['added']:,}、変更 {changes['revised']:,}、"
        f"今回の掲載範囲外 {changes['absent']:,}"
    )
    kind = FEEDS[code].kind
    if kind == "discovery":
        dates = f"最新の候補資料の日付 {previous['through']} → {current['through']}"
        reason = "同じURLは1資料として比較します。掲載外には抽出年度の入替も含み、掲載終了や事業中止を意味しません。"
        if previous != current and not any(changes.values()):
            reason = "見出しと発表日は変わらず、照合候補の分類を更新しています。事業の進捗には数えません。"
    elif kind == "archive-check":
        dates = "採用原表の調査年 " + ", ".join(sorted({row["period"] for row in current["rows"]}))
        reason = "原本の照合結果です。配布元の変更内容を確認してから統計値を再生成してください。"
    elif kind == "calendar":
        reason = "公表予定と、統計表が掲載された項目を区別します。確定値は別途照合します。"
    elif code in ("household-outlook", "projected-age-structure"):
        dates = f"推計の最終年 {previous['through']} → {current['through']}"
        reason = "推計条件と基準年を確認してください。"
    else:
        reason = (
            "集計地域・対象時点・指標の組合せで比較します。対象時点が進むと古い行は掲載範囲外になります。"
        )
    if previous == current:
        reason = "集計行に変更はありません。原表の取得元・ファイル内容や掲載版の変更を確認してください。"
    return [dates, rows, breakdown, reason]
