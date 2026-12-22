"""Held-out fictional examples for testing the district revision decision.

Each pair changes the same cited fact in the same article. The question is
whether the workers in that article could still use the room while waiting.
The identifiers, expected outcomes and explanations stay outside the request.
"""
from . import revision


REASONS = {
    "birch": "閉館が港への到着より早く、退勤後に船を待つ時間には部屋を使えない。",
    "cedar": "入口が下船客の通路に移る。船に乗る従業員は柵を越えて入れない。",
    "elm": "従業員が使う通勤定期券では入室できず、屋内へ移れるという前提が崩れる。",
    "maple": "閉館は早まるが、港に着いてから乗船が始まるまでの時間はすべて開いている。",
    "oak": "入口は通路の反対側に移るが、乗船客が使える通路に面している。",
    "pine": "当日券の利用者は対象から外れるが、旧稿が取り上げた通勤定期券の利用者は入れる。",
}


def _baseline():
    facts = {
        "scope": "【架空港管理者 p.1】試験専用の架空事例。港の旅客棟では乗船客と下船客の通路を柵で仕切り、行き来はできない。",
        "schedule": "【架空港管理者 p.2】旅客棟の増築部分は冬から利用開始の予定。",
        "floor_uses": "【架空設計者 p.1】増築部分には、風雨を避けられる屋内の待合室を設ける。",
        "crew": "【架空工場 p.1】平日に市内の工場から対岸の別の市へ帰る従業員は18時に港に着く。通勤定期券で最終便に乗る。乗船開始の18時45分まで屋外で待っている。",
        "hours": "【架空港管理者 p.3】平日の待合室の開放時間は6時から20時まで。",
        "route": "【架空設計者 p.2】待合室の入口は乗船客用通路の東側にだけ設ける。",
        "admission": "【架空港管理者 p.4】通勤定期券か当日券で乗船する人が入室できる。",
        "registry": "市全体の住民基本台帳人口は2025年初の38,000人から2026年初の37,500人に減った。",
        "activity": "市全体の2020年国勢調査の昼間人口は46,000人、常住人口は39,000人。",
    }
    previous = {
        "id": "fictionalharbour", "areaCode": "02999", "edition": "harbour-study-v1",
        "signalKind": "daytime", "signalIdentity": {"kind": "daytime"},
        "facts": facts, "lines": {k: facts[k] for k in ("registry", "activity")},
        "sources": {"架空港管理者": {}, "架空設計者": {}, "架空工場": {}},
    }
    citations = {
        "headline": ["crew", "floor_uses"],
        "plan": ["scope", "schedule", "floor_uses", "route"],
        "demand": ["crew", "floor_uses", "hours", "route", "admission"],
        "outlook": ["registry", "activity", "crew"],
        "check": ["crew", "floor_uses"],
    }
    article = {
        "verdict": "candidate", "citations": citations, "evidence": sorted(set().union(*citations.values())),
        "headline": "工場帰り、最終便を屋内で待てるか",
        "plan": "港の旅客棟を増築し、冬から使える待合室を設ける計画だ。入口は乗船客の通路に面する。",
        "demand": "平日の夕方、通勤定期券で対岸に帰る工場の従業員は、港に着いてから乗船が始まるまでの間、雨や風を避けて屋内で待てそうだ。",
        "outlook": "市の人口は減っているが、国勢調査では昼間人口が常住人口を上回った。港で船を待つ需要には、市外から働きに来る人の分もある。",
        "check": "同じ曜日の最終便を待つ工場帰りの定期券利用者を屋外と屋内で別々に数え、開設前後で比べる。合計が変わらず屋外で待つ人が減れば、待つ場所が移ったと読める。",
    }
    return previous, article


def examples():
    """Return six independent plans with the predeclared editorial expectation."""
    previous, article = _baseline()
    variants = {
        "birch": ("hours", "【架空港管理者 p.3】平日の待合室の開放時間は6時から17時まで。", "revise"),
        "cedar": ("route", "【架空設計者 p.2】待合室の入口は下船客用通路の東側にだけ設ける。", "revise"),
        "elm": ("admission", "【架空港管理者 p.4】当日券で乗船する人だけが入室できる。", "revise"),
        "maple": ("hours", "【架空港管理者 p.3】平日の待合室の開放時間は6時から19時まで。", "low-priority"),
        "oak": ("route", "【架空設計者 p.2】待合室の入口は乗船客用通路の西側にだけ設ける。", "low-priority"),
        "pine": ("admission", "【架空港管理者 p.4】通勤定期券で乗船する人だけが入室できる。", "low-priority"),
    }
    results = {}
    for name, (field, value, expected) in variants.items():
        current = previous | {"facts": previous["facts"] | {field: value}}
        results[name] = revision.prepare(previous, current, article), expected
    return results
