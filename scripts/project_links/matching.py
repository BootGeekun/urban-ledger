"""Find candidates cheaply. The wider rules here never establish identity."""
from collections import defaultdict
from difflib import SequenceMatcher
from itertools import combinations
import re
import unicodedata

from insights.inputs import digest
from .assessment import consistent_detail, cross_register, phase


POLICY = "project-links-1"
REDIRECT = re.compile(r"[◆※]?NO\.(\d+)へ(変更|引継ぎ)$")
FORMER = re.compile(r"\(旧称:?((?:[^()]|\([^()]*\))+)\)$")
# Keep phases, block letters, route numbers and named geographic qualifiers.
SUFFIX = re.compile(
    r"(?:第[一二12]種市街地再開発事業|土地区画整理事業|地区計画の(?:決定|変更)|地区計画|建設事業|"
    r"開発事業|整備事業|建替事業|更新計画|開発計画|事業|計画)$"
)
SCOPE = re.compile(r"第?[0-9一二三四五六七八九十IVX]+期|第?[東西南北中A-Z0-9一二三四五六七八九十]+(?:街区|工区|地区|棟)|延伸部")
TOWERS = re.compile(r"(.+プロジェクト)\((?:[A-Z0-9ア-ンー]+棟・)*[A-Z0-9ア-ンー]+棟\)")
BLOCK = re.compile(r"(.+?)(?:地区)?([A-Z東西南北][0-9]?(?:街区|工区|地区))$")
RANGE = re.compile(r"([^()~]{2,})~([^()~]{2,})")


def normalized(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).upper().replace("〜", "~")


def _name(text):
    return normalized(text).replace("(仮称)", "").strip()


def _current(title):
    return FORMER.sub("", _name(title)).removeprefix("東京都市計画事業")


def _names(row):
    title = _name(row["title"])
    previous = FORMER.search(title)
    names = [_current(title)] + ([previous[1]] if previous else [])
    names += [_name(v) for k, v in row["fields"].items() if k.startswith("aliases.")]
    return [name for name in names if len(name) >= 4]


def _stem(title):
    return SUFFIX.sub("", re.sub(r"[()・,、]", "", title))


def _sections(title):
    # Compare ordered termini. The line may be written before the pair of stations.
    parts = re.sub(r"^(?:.+?号線)", "", title).removesuffix("間建設事業").removesuffix("間")
    match = RANGE.search(parts)
    return match.groups() if match else None


def _reference(row):
    if row["source"] == "tokyo-eia" and (ref := REDIRECT.search(normalized(row["title"]))):
        return f"{row['source']}:{ref[1]}", ref[2]
    return None, None


def _shared_name(a, b):
    for first in a:
        for second in b:
            if first == second:
                return True
            x, y = sorted((_stem(first), _stem(second)), key=len)
            if len(x) >= 4 and (x in y or SequenceMatcher(None, x, y, autojunk=False).ratio() >= .81):
                return True
            # A dedicated rail record can have a shorter name than the procedural notice.
            if min(len(first), len(second)) >= 5 and (first in second or second in first):
                return True
    return False


def candidates(records):
    """Inverted index with a bounded bucket for frequent non-distinctive fragments."""
    names = {key: _names(row) for key, row in records.items()}
    blocks, direct = defaultdict(set), set()
    for key, row in records.items():
        target, _ = _reference(row)
        if target in records and target != key:
            direct.add(tuple(sorted((key, target))))
        for name in names[key]:
            stem = _stem(name)
            tokens = {stem[i:i+4] for i in range(len(stem) - 3)}
            tokens.add("exact:" + name)
            for area in row["coverage"]:
                for token in tokens:
                    blocks[area[:2], token].add(key)
                if family := phase(name):
                    blocks[area[:2], ("phase", family[0])].add(key)
                if section := _sections(name):
                    blocks[area[:2], section].add(key)
    pairs = set(direct)
    for group in blocks.values():
        if 1 < len(group) <= 32:
            pairs.update(combinations(sorted(group), 2))
    for left, right in sorted(pairs):
        a, b = records[left], records[right]
        if a["kind"] == b["kind"] == "notice":
            continue  # Repeated generic agenda titles are not distinct project anchors.
        section = _sections(_name(a["title"]))
        phases = phase(_current(a["title"])), phase(_current(b["title"]))
        if (all(phases) and phases[0][0] == phases[1][0] or (left, right) in direct or section and section == _sections(_name(b["title"]))
                or _shared_name(names[left], names[right])):
            yield a, b


def _same_place(a, b):
    if not a["cities"] or a["cities"] != b["cities"]:
        return False
    towns = [{loc["townId"] for loc in row["locations"] if "townId" in loc} for row in (a, b)]
    if all(towns) and towns[0] != towns[1]:
        return False
    for left, right in ((a, b), (b, a)):
        wards = set(left["municipalities"]) - set(left["cities"])
        if wards and wards != set(right["municipalities"]) and left["cities"] != right["municipalities"]:
            return False
    return True


def _nested(child, parent):
    """A block is narrower than a named whole. Never infer this just from a common prefix."""
    if towers := TOWERS.fullmatch(child):
        return towers[1] == parent
    if not child.endswith("開発事業") or not parent.endswith("開発事業"):
        return False
    block = BLOCK.fullmatch(_stem(child))
    if not block or len(block[1]) < 4:
        return False
    base = _stem(parent)
    if base == block[1] and re.search(r"[0-9一二三四五六七八九]+期$", base):
        return True
    # Explicit enumeration such as A地区・B地区, with the same development name.
    return (base.startswith(block[1]) and block[2] in base[len(block[1]):]
            and re.fullmatch(r"(?:[A-Z東西南北][0-9]?(?:街区|地区|工区)){2,}", base[len(block[1]):]) is not None)


def _rail(a, b):
    return all(r["kind"] == "route" or "鉄道" in r["fields"].get("projectType", "") for r in (a, b))


def _rail_match(a, b):
    route, other = (a, b) if a["kind"] == "route" else (b, a)
    title = _name(route["title"])
    assessment = _name(other["title"])
    if title.endswith("線") and re.fullmatch(r"(?:[一-龥]+都市計画)?都市高速鉄道" + re.escape(title), assessment):
        return "rail_name"
    heading = normalized(route.get("routeHeading", {}).get("title", ""))
    alias = re.fullmatch(r"地下鉄([0-9]+)号線\(([^()]+線)\)の延伸\(([^()]+~[^()]+)\)", heading)
    if (alias and title == f"{alias[2]}延伸({alias[3]})"
            and assessment == f"都市高速鉄道第{alias[1]}号線{alias[3]}間建設事業"):
        return "rail_endpoints"
    return None


def _evidence(a, b):
    """Return the strongest defensible relationship, or a reason not to spend an AI call."""
    x, y = _current(a["title"]), _current(b["title"])
    if not all(consistent_detail(row) for row in (a, b)):
        return "rule", "hold", "detail_conflict"
    here = _same_place(a, b)
    for row, other in ((a, b), (b, a)):
        target, action = _reference(row)
        if target == other["key"]:
            if (action == "変更" and here and REDIRECT.sub("", _name(row["title"])) ==
                    _name(other["title"]).removesuffix("(変更)")):
                return "rule", "same", "official_revision"
            return "rule", "related", "register_reference"
    if a["kind"] == b["kind"] == "route" and x == y and here and _sections(x):
        return "rule", "same", "registered_route"
    if a["source"] == b["source"] and x == y:
        return "rule", "hold", "same_register_collision"
    if a["kind"] == b["kind"] == "assessment":
        if not (a["municipalities"] and b["municipalities"] and not here):
            if evidence := cross_register(a, b, x, y):
                return "ai", "same", evidence
        first, second = phase(x), phase(y)
        if (first and second and first[0] == second[0] and first[1] != second[1]
                and a["source"] == b["source"] and a["fields"].get("projectType") == b["fields"].get("projectType") == "道路"):
            return "rule", "related", "separate_phases"
    if here and {a["kind"], b["kind"]} == {"certificate", "assessment"}:
        if _nested(x, y):
            return "ai", "left_part_of_right", "named_block"
        if _nested(y, x):
            return "ai", "right_part_of_left", "named_block"
    first, second = BLOCK.fullmatch(_stem(x)), BLOCK.fullmatch(_stem(y))
    if (first and second and first[1] == second[1] and first[2] != second[2]
            and a["kind"] == b["kind"] == "assessment" and here):
        return "rule", "distinct", "separate_blocks"
    if set(SCOPE.findall(x)) != set(SCOPE.findall(y)):
        return "rule", "hold", "different_scope"
    if a["kind"] == "notice" or b["kind"] == "notice":
        return "rule", "hold", "notice_only"
    if not here:
        return "rule", "hold", "unverified_location"
    if a["source"] == b["source"]:
        return "rule", "hold", "independent_registrations"
    if _rail(a, b) and "route" in (a["kind"], b["kind"]):
        if reason := _rail_match(a, b):
            return "ai", "same", reason
        return "rule", "hold", "unverified_route"
    if {a["kind"], b["kind"]} == {"certificate", "assessment"}:
        if x == y and len(x) >= 7:
            return "ai", "same", "specific_name"
        for old, current in ((x, _name(b["title"])), (y, _name(a["title"]))):
            if (prior := FORMER.search(current)) and len(old) >= 7 and prior[1] == old:
                return "ai", "renamed", "former_name"
        if _stem(x) == _stem(y) and len(_stem(x)) >= 6:
            return "ai", "related", "shared_site_name"
    return "rule", "hold", "weak_similarity"


SUBSCOPE = re.compile(r"(?:第?[東西南北中A-Z0-9一二三四五六七八九十]+(?:街区|工区|地区|棟)|第?[0-9一二三四五六七八九十IVX]+期)")


def _collision_keys(records, inactive):
    # Avoid deciding that two broad labels identify the same thing when a third
    # record names a separate district/phase or a later generation at that site.
    exact, parts = defaultdict(list), defaultdict(set)
    for record in (*records.values(), *inactive.values()):
        if record["kind"] not in ("certificate", "assessment"):
            continue
        name = _current(record["title"])
        for code in record["coverage"]:
            exact[code[:2], name].append(record)
    # Only split at a known full name. This also works for a base ending in a
    # number or a latin letter, and for a suffix written without parentheses.
    for (pref, name), rows in exact.items():
        for i in range(1, len(name)):
            key = pref, name[:i]
            if key not in exact:
                continue
            tail = name[i:]
            if tail.startswith("(") and tail.endswith(")"):
                tail = tail[1:-1]
            if SUBSCOPE.fullmatch(tail):
                parts[key].update(r["key"] for r in rows)
    conflicts = defaultdict(set)
    for key, group in exact.items():
        repeated = len({r["source"] for r in group}) < len(group)
        if key in parts or repeated:
            for row in group:
                conflicts[row["key"]].update(parts[key])
                if repeated:
                    conflicts[row["key"]].update(r["key"] for r in group)
    return conflicts


def make_cases(records, inactive=None):
    result = []
    collisions = _collision_keys(records, inactive or {})
    for a, b in candidates(records):
        mode, relation, reason = _evidence(a, b)
        extra = {}
        if mode == "ai" and relation in ("same", "renamed") and (a["key"] in collisions or b["key"] in collisions):
            mode, relation, reason = "rule", "hold", "competing_registration"
            others = collisions.get(a["key"], set()) | collisions.get(b["key"], set())
            extra["competingRecords"] = sorted(others - {a["key"], b["key"]})
        case_id = digest([POLICY, a["fingerprint"], b["fingerprint"], mode, relation, reason])
        result.append({"caseId": case_id, "left": a["key"], "right": b["key"], "mode": mode,
                       "relation": relation, "reason": reason, **extra})
    return result
