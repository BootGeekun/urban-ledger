"""Hash-only title evidence and offline leads. No project adoption, inferred location or completion."""

from collections import defaultdict
from datetime import date
import re

from .inputs import compact, digest


# These flags hold a reference back from exact-name matching. An empty list
# does not establish that a site is in Japan or that the publisher is the developer.
CONTEXT = {
    "nearby": re.compile(r"近接|近隣|隣接|から徒歩|至近|生活圏|沿線で"),
    "overseas": re.compile(r"インド共和国|インド[・の]|国外|ニューデリー|ベンガルール|マニラ|香港|ドバイ"),
    "service": re.compile(r"アプリ|キャンペーン|連携協定|業務提携|受賞|実証実験"),
    "planned": re.compile(r"見込|予定|目指|めざ"),
}
REFERENCE = frozenset(CONTEXT) - {"planned"}
QUOTED = re.compile(r"「([^「」]{5,92})」|『([^『』]{5,92})』")
BRAND = re.compile(r"(?<![a-zA-ZÀ-ÿ])[A-Z][a-zA-ZÀ-ÿ]{5,47}(?![a-zA-ZÀ-ÿ])")


def name_digest(name):
    # Normalise only typography and specifically named plan documents.
    name = compact(name).removeprefix("(仮称)")
    if name.endswith("事業基本計画"):
        name = name.removesuffix("基本計画")
    return digest(name.casefold())


def hints(title, published):
    # A slogan or generic building type may be repeated across unrelated sites.
    names = {t for a, b in QUOTED.findall(title) if (t := a or b)
             and not re.search(r"[、。!?]|まちづくり$|^[一-龥々]+施設$", t)}
    # Only a complete formal name at the start, including its type and district.
    formal = re.match(r"^([^「」『』、。]{3,36}地区(?:第[一二]種)?市街地再開発事業)", title)
    if formal:
        names.add(formal[1])
    flags = {tag for tag, pattern in CONTEXT.items() if pattern.search(title)}
    for era, y, m, d in re.findall(r"(令和)?(\d{1,4})年(\d{1,2})月(\d{1,2})日(?:に)?開業", title):
        try:
            if date(int(y) + (2018 if era else 0), int(m), int(d)).isoformat() > published:
                flags.add("planned")
        except ValueError:
            pass  # An invalid date is never evidence of an opening.
    # A mixed-case proper name may be unquoted on both a release and its postponement.
    names.update(t for t in BRAND.findall(title) if not t.isupper() and t != t.capitalize())
    return {
        "terms": sorted({name_digest(t) for t in names if not t.isdecimal()})[:8],
        "flags": sorted(flags),
    }


def notice_type(item):
    # An opening mentioned in a postponement must not appear as an observed opening.
    for word in ("withdrawal", "delay"):
        if word in item["signals"]:
            return word + "_mentioned"
    if "planned" in item.get("review", {}).get("flags", []):
        return "plan_mentioned"
    return "unverified_notice"


def history(editions):
    """One history per URL, in observation order, regardless of its position on the site."""
    docs = {}
    previous = set()
    for at, rows in editions:
        seen = {r["key"] for r in rows}
        for key in previous - seen:
            docs[key]["events"].append({"event": "not_observed", "recordedAt": at})
        for item in rows:
            key = item["key"]
            doc = docs.setdefault(key, {"firstRecorded": at, "events": []})
            # Local reclassification of the same content is not a publisher correction.
            identity = (item["titleHash"], item["period"])
            event = ("first_record" if not doc["events"] else "observed_again" if key not in previous
                     else "revision" if identity != doc["identity"] else None)
            if event:
                doc["events"].append({"event": event, "recordedAt": at, "publishedOn": item["period"],
                                      "signals": item["signals"], "noticeType": notice_type(item)})
            doc.update(identity=identity, lastRecorded=at, latestDate=item["period"], url=item["url"],
                       status="candidate", signals=item["signals"], review=item.get("review", {}))
        previous = seen
    for key, doc in docs.items():
        del doc["identity"]
        yield dict(doc, seenInLatest=key in previous)


def compare(rows, records):
    """Compare only direct name evidence, never propagate identity through a chain of notices."""
    official, notices = defaultdict(set), defaultdict(set)
    for key, row in records.items():
        if row.get("title"):
            official[name_digest(row["title"])].add(key)
    terms = []
    for i, row in enumerate(rows):
        evidence = row.get("review", {})
        blocked = REFERENCE.intersection(evidence.get("flags", [])) or not row.get("seenInLatest", True)
        terms.append([] if blocked else evidence.get("terms", []))
        for token in terms[-1]:
            notices[token].add(i)
    result = []
    for i, row in enumerate(rows):
        linked, candidates = set(), set()
        for token in terms[i]:
            # A name repeated across a large release series is not a distinctive key.
            if len(notices[token]) <= 8 and len(official[token]) <= 8:
                linked.update(notices[token] - {i})
                candidates.update(official[token])
        related = [
            {"url": rows[n]["url"], "publishedOn": rows[n].get("latestDate") or rows[n]["period"],
             "noticeType": notice_type(rows[n])}
            for n in linked if rows[n]["url"] != row["url"]
        ]
        kind = notice_type(row)
        priority = "unmatched_notice"
        if not row.get("seenInLatest", True):
            priority = "outside_window"
        elif kind in ("delay_mentioned", "withdrawal_mentioned"):
            priority = "possible_change"
        elif candidates:
            priority = "official_name"
        elif related:
            priority = "shared_name"
        elif REFERENCE.intersection(row.get("review", {}).get("flags", [])):
            priority = "context_only"
        result.append({
            **{k: v for k, v in row.items() if k not in ("review", "titleHash", "key")},
            "contextFlags": row.get("review", {}).get("flags", []),
            "noticeType": kind,
            "reviewReason": priority,
            "officialRecordCandidates": sorted(candidates),
            "relatedNotices": sorted(related, key=lambda x: (x["publishedOn"], x["url"])),
        })
    return result

def editorial_queue(rows):
    """Volatile publisher ordering is not evidence or a relevance ranking."""
    order = ("possible_change", "official_name", "shared_name", "unmatched_notice",
             "context_only", "outside_window")
    ordered = sorted(rows, key=lambda x: (x["latestDate"], x["url"]), reverse=True)
    return sorted(ordered, key=lambda x: order.index(x["reviewReason"]))
