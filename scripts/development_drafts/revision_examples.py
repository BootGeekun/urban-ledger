"""Test only. Matched fictional cases for one Decisions comparison per example.

No files, adopted records, private drafts, provider requests or budget changes.
The expected priorities are editorial hypotheses, never part of the payload.
"""
from . import revision


def examples():
    """Vary one fact at a time against a fixed, entirely invented article."""
    facts = {
        "scope": "【架空市 p.1】試験専用の架空事例。敷地は駅と住宅街を結ぶ道に面し、商店街の向かいにある。",
        "use": "【架空事業者 p.1】駅前の敷地に食料品店と総菜店を設ける。",
        "schedule": "【架空事業者 p.2】駅前の新施設は来春に営業を始める計画。",
        "street": "【架空市 p.2】商店街の食品売り場は来春から改修のため休み、同じ年の秋に営業を再開する。",
        "registry": "市全体の住民基本台帳。2025年から2026年の各年初に人口は50,000人から52,000人、世帯数は24,000世帯から25,000世帯に増えた。",
        "activity": "駅全体の1日平均乗降は2024年度と2025年度ともに8,000人。来店者数ではない。",
        "annex": "【架空市 p.3】事業区域外にある市の資料庫の延べ面積は810㎡。",
    }
    # Placeholder identifiers are local to this test and are never sent.
    previous = {
        "id": "fictional", "areaCode": "01999", "edition": "fictional-v1",
        "signalKind": "station_passengers",
        "signalIdentity": {"kind": "station_passengers", "stationCode": "000000",
                           "station": "架空駅", "operator": "架空交通", "line": "試験線"},
        "facts": facts, "sources": {"架空事業者": {}, "架空市": {}},
    }
    refs = {
        "headline": ["scope", "use", "street"],
        "plan": ["scope", "use", "schedule", "street"],
        "demand": ["scope", "schedule", "street", "use"],
        "outlook": ["registry", "activity", "use"],
        "check": ["street", "use"],
    }
    article = {
        "verdict": "candidate", "citations": refs, "evidence": sorted(set().union(*refs.values())),
        "headline": "商店街の改修中、駅前が夕食の買い物先に",
        "plan": "駅から住宅街へ帰る道沿いに食料品店と総菜店ができる計画だ。来春の開業は向かいの商店街の食品売り場が休む時期と重なる。",
        "demand": "改修中は、帰宅途中に商店街で夕食の材料を買っていた人の行き先が駅前に移りそうだ。",
        "outlook": "駅の乗降は横ばいだが、市全体で人口も世帯も増えた。新たに増えた世帯の買い物が、改修後も地域の食品需要を支える可能性がある。",
        "check": "商店街の営業再開後に駅前の客が減っても、両方の夕方の買い物客の合計が改修前を上回れば、買い物先の移動だけでは説明しにくい。",
    }
    variants = {
        "use": ("use", "【架空事業者 p.1】食料品店と総菜店を取りやめ、全館を事務所に変更する。", "revise"),
        "delay": ("schedule", "【架空事業者 p.2】開業を延期し、商店街の営業再開後の冬に営業を始める計画。", "revise"),
        "trend": ("registry", "市全体の住民基本台帳。2025年から2026年の各年初に人口は50,000人から48,000人、世帯数は24,000世帯から23,000世帯に減った。", "revise"),
        "count": ("registry", facts["registry"].replace("52,000人", "51,999人"), "low-priority"),
        "annex": ("annex", facts["annex"].replace("810㎡", "815㎡"), "low-priority"),
        "wording": ("schedule", "【架空事業者 p.2】駅前の新施設の営業開始は来春の予定。", "low-priority"),
    }
    results = {}
    for key, (field, text, expected) in variants.items():
        current = previous | {"facts": facts | {field: text}}
        results[key] = revision.prepare(previous, current, article), expected
    return results
