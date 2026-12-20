"""Flag editorial leaps, not just unsupported digits. Never assert factuality.

Do not use an earlier draft or uncited facility to justify a concrete claim.
A positive match only removes a mechanical warning. It is not an approval.
"""
import re
from .revision import FIELDS

PUBLIC = tuple(f for f in FIELDS if f != "check")
# "日用品を扱う店" supports buying goods, not the arrival of a specialist chain.
SPECIALTY = re.compile(r"日用品店|ドラッグストア|食品スーパー|スーパーマーケット|スーパー(?=[にをでもがは。、へ]|$)|コンビニ|百貨店")
RETAIL = (
    (r"買い物|買物|買い足|買える|買い回|小売|物販|日用品", r"小売|物販|日用品|食料品|買い物|買物"),
    (r"飲食店|外食|食事処|ランチ|カフェ|レストラン", r"飲食|食事処|カフェ|レストラン"),
)
ROUTE = re.compile(r"近道|最短|時短|短縮|所要時間が(?:減|縮)|徒歩.{0,4}分|早く着|移動時間が(?:減|縮)")
SCHEDULE = re.compile(r"工程表に.{0,15}予定が示さ|竣工と.{0,8}完了を同じ日|着工から竣工")
UNSUPPORTED = re.compile(r"空室率|値上がり|地価が上|賃料が上|購入が有利|売り時")
UNCLEAR = re.compile(r"比較対象の過去|以前の水準|過去の水準|前年以前|このところ")


def findings(case, article):
    """Private review notes by paragraph. Do not market hypotheses as forecasts."""
    result = []
    for field in PUBLIC:
        text = article[field]
        keys = article["citations"][field]
        refs = " ".join(case["facts"][k].split("】")[-1] for k in keys)
        def flag(kind, reason):
            result.append({"field": field, "kind": kind, "reason": reason})
        if ROUTE.search(text):
            flag("route", "接続の計画だけで移動の短縮を推測せず、新旧の経路と距離・通行条件を照合する。")
        if SCHEDULE.search(text):
            flag("timeline", "工程表があることの説明は省き、使える時期に差が出る工程だけを残す。")
        if UNSUPPORTED.search(text):
            flag("price", "施設の整備を個別物件の価格や成約の予測に広げていないか確認する。")
        if UNCLEAR.search(text):
            flag("baseline", "比較の時点が特定できるよう、対応する統計の基準年を添える。")
        if ("帰り道" in text or "帰宅経路" in text) and not re.search("帰宅|帰り道", refs):
            flag("journey", "通路の位置から住民の帰宅経路を決めつけない。")
        if (any(shop not in refs for shop in SPECIALTY.findall(text))
                or any(re.search(word, text) and not re.search(proof, refs) for word, proof in RETAIL)):
            flag("retail", "この段落の引用資料に店舗の具体的な用途があるか確認する。")
    return result


def reader_sections(case, article):
    """Keep the upstream text in dated notes. Remove the editor's check from the reader copy."""
    # Evidence for the editor's check is not a reader-facing citation.
    cited = {key for field in PUBLIC for key in article["citations"][field]}
    lines = case["lines"]
    return {"copy": {f: article[f] for f in PUBLIC},
            "planNotes": {k: case["facts"][k] for k in ("scale", "building", "schedule") if k in case["facts"]},
            "areaNotes": {k: lines[k] for k in lines if k in cited or k == "registry"},
            "trendNotes": {k: v for k, v in case.get("trendNotes", {}).items() if k in cited and k in lines},
            "citations": {f: list(article["citations"][f]) for f in PUBLIC}}
