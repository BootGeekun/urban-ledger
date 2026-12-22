"""Cross-register evidence for an assessment, independent of geographic attribution."""
from datetime import date
import re

from discovery_osaka import CITY_DOCUMENTS, CITY_EIA, PREF_EIA, norm


# Preserve the section even when the two registers use different numerals.
PHASE = re.compile(r"(.{3,}線)(?:建設事業)?(?:\(第?(I|II|1|2|一|二)期\)|(延伸部))")


def phase(title):
    match = PHASE.fullmatch(title)
    if match:
        number = match[2]
        return match[1], match[3] or ("1期" if number in {"1", "一", "I"} else "2期")
    return None


def _timeline(fields, prefix, roles):
    result = {}
    for stage in CITY_DOCUMENTS:
        values = [fields[prefix + stage + role] for role in roles if prefix + stage + role in fields]
        if not values:
            continue
        if len(values) != 1 or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", values[0]):
            return {}
        try:
            result[stage] = date.fromisoformat(values[0])
        except ValueError:
            return {}
    if list(result.values()) != sorted(set(result.values())):
        return {}
    return result


def _comparable(city, pref):
    a, b = city.get("projectType", ""), pref.get("projectType", "")
    # Both registers have the same sector, but the city may give a narrower type.
    return (a and a == b or (a, b) in {
        ("発電所（火力）", "発電所"),
        ("公有水面の埋立て廃棄物処理施設（廃棄物最終処分場）", "公有水面の埋立て 廃棄物最終処分場"),
        ("鉄道", "鉄道・軌道"),
    })


def _same_capacity(city, pref):
    a, b = (norm(fields.get("scaleNote", "")).replace("一日あたり", "1日あたり") for fields in (city, pref))
    return (city.get("projectType", "").startswith("廃棄物処理施設") and not pref.get("projectType")
            and re.fullmatch(r"処理能力1日あたり[1-9][0-9]*トン", a) and b == "廃棄物処理施設の建設" + a)


def _same_length(city, pref):
    a, b = (norm(fields.get("scaleNote", "")) for fields in (city, pref))
    length = re.fullmatch(r"長さ([0-9]+(?:\.[0-9]+)?キロメートル)", a)
    return (city.get("projectType") == "道路" and not pref.get("projectType") and length
            and re.fullmatch(r"道路の建設(?:[0-9]+車線、)?延長" + re.escape(length[1]), b))


def consistent_detail(row):
    if row["source"] not in {CITY_EIA, PREF_EIA} or "detail.facts.title" not in row["fields"]:
        return True
    detail = norm(row["fields"]["detail.facts.title"])
    if row["source"] == PREF_EIA:
        detail = re.sub(r"^【アセス(?:法|条例)】", "", detail)
        detail = re.sub(r"の事後調査等(?:\((?:令和|平成)[0-9]+年[0-9]+月以降\))?$", "", detail)
    return detail == norm(row["title"])


def _compatible_scale_evidence(city, pref):
    # Old registers sometimes give only a month of receipt. It cannot confirm
    # a daily match, but an incompatible month still vetoes a scale match.
    sent = _timeline(city, "detail.facts.submissionDates.", ("送付", "提出"))
    if not sent and any(k.startswith("detail.facts.submissionDates.") for k in city):
        return False
    for stage, when in sent.items():
        received = pref.get("stageDates." + stage + "受理")
        if received is None:
            continue
        if received == when.isoformat()[:7]:
            continue
        try:
            day = date.fromisoformat(received)
        except ValueError:
            return False
        if day < when or day.replace(day=1) != when.replace(day=1):
            return False
    return True


def cross_register(a, b, x, y):
    if {a["source"], b["source"]} != {CITY_EIA, PREF_EIA}:
        return None
    if a["source"] == PREF_EIA:
        a, b, x, y = b, a, y, x
    if not (a["coverage"] == ["27100"] and b["coverage"] == ["27000"]):
        return None
    city, pref = a["fields"], b["fields"]
    if phase(x) and phase(x) == phase(y) and _same_length(city, pref):
        return "phase_length" if _compatible_scale_evidence(city, pref) else None
    if x != y or len(x) < 7:
        return None
    if _same_capacity(city, pref):
        return "plant_capacity" if _compatible_scale_evidence(city, pref) else None
    if not _comparable(city, pref) or norm(city.get("detail.facts.title", "")) != norm(a["title"]):
        return None
    sent = _timeline(city, "detail.facts.submissionDates.", ("送付", "提出"))
    received = _timeline(pref, "stageDates.", ("受理",))
    common = sent.keys() & received.keys()
    # A dispatch and a receipt are different events. A later receipt in the
    # same month is neither an exact match nor a veto. Keep both dates.
    if (sum(sent[k] == received[k] for k in common) >= 2 and
            all(sent[k] <= received[k] and sent[k].replace(day=1) == received[k].replace(day=1) for k in common)):
        return "procedure_dates"
    return None


def proof_text(row, rule):
    fields = row["fields"]
    if rule == "procedure_dates":
        prefix = "detail.facts.submissionDates." if row["source"] == CITY_EIA else "stageDates."
        return " / ".join(f"{k.removeprefix(prefix)} {v}" for k, v in sorted(fields.items()) if k.startswith(prefix))
    return fields["scaleNote"]
