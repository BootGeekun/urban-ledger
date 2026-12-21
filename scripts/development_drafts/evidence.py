"""Offline MLIT evidence for private drafting.

The reviewed reference and its pins are adopted together through repository
review. A digest proves byte/content identity, not approval or live PDF freshness.
For discovery, only dated register metadata and a fixed vocabulary leave this
module. An empty question is never authority to draft.
"""

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re

from insights.inputs import CODE, Ledger, regions
from insights.project_candidates import (
    INDEX_URL, SOURCE, _area_candidate, _classification, _date, _location_key,
    _read_file, _snapshot, _strict_json,
)
from project_history_index import DIGEST, accepted_observations, index_path


REFERENCE = Path("data/reference/development-drafts")
JAPAN = timezone(timedelta(hours=9))
MINISTRY = "国土交通省"
NUMBER = re.compile(r"[1-9][0-9]{0,11}")
MLIT_PDF = re.compile(r"https://www\.mlit\.go\.jp/(?:report/press/content|toshi/content|common)/[0-9]+\.pdf")
PRESS = re.compile(r"https://www\.mlit\.go\.jp/report/press/toshi05_hh_[0-9]+\.html")
PDF = re.compile(r"https://(?:[a-z0-9-]+\.)+jp/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.pdf")
CITATION = re.compile(r"【([^】 ]+) p\.[1-9][0-9]*(?:[〜、](?:p\.)?[1-9][0-9]*)*】.+")
TERMS = ("駅前", "駅舎", "自由通路", "歩道", "広場", "公園", "商業", "店舗", "住宅", "ホテル",
         "市街地再開発", "建替", "跡地", "病院", "庁舎", "新築", "地下鉄")
ROW_FIELDS = {"id", "title", "region", "certifiedOn", "changedOn", "url", "aliases", "areaCodes",
              "sourceLinks", "documents", "firstObservedAt", "listed"}


def _digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return sha256(raw.encode()).hexdigest()


def _text(value):
    return (isinstance(value, str) and 0 < len(value) <= 256 and value == value.strip()
            and value.isprintable() and not re.search(r"[<>@]|https?://", value, re.I))


def _validate_review(card):
    if (not isinstance(card, dict) or card.keys() != {
            "anchor", "name", "area", "areaCode", "announcement", "reviewBy", "sources", "facts", "question"}
            or not all(_text(card[key]) for key in ("name", "area", "question"))
            or not isinstance(card["areaCode"], str) or not CODE.fullmatch(card["areaCode"])
            or not isinstance(card["announcement"], str)
            or not isinstance(card["sources"], dict) or MINISTRY not in card["sources"]
            or not isinstance(card["facts"], dict) or len(card["facts"]) < 2):
        raise ValueError("Invalid reviewed MLIT facts")
    for label, ref in card["sources"].items():
        if (not _text(label) or not isinstance(ref, dict) or ref.keys() != {"url", "sha256"}
                or not isinstance(ref["sha256"], str) or not DIGEST.fullmatch(ref["sha256"])
                or not isinstance(ref["url"], str) or not PDF.fullmatch(ref["url"])):
            raise ValueError("Invalid reviewed PDF reference")
    primary = card["sources"][MINISTRY]["url"]
    if not MLIT_PDF.fullmatch(primary) or not (card["announcement"] == primary or PRESS.fullmatch(card["announcement"])):
        raise ValueError("Invalid reviewed MLIT source")
    for key, value in card["facts"].items():
        citation = CITATION.fullmatch(value) if _text(value) else None
        if not re.fullmatch("[a-z][a-z0-9_]{0,39}", key) or not citation or citation[1] not in card["sources"]:
            raise ValueError("Invalid page reference in MLIT facts")
    if card["reviewBy"] is not None:
        _date(card["reviewBy"])


def _reference(root, observations):
    policy = _strict_json(_read_file(root, REFERENCE / "approved.json"))
    records = _strict_json(_read_file(root, REFERENCE / "reviewed.json"))
    if (not isinstance(policy, dict) or policy.keys() != {"schemaVersion", "source", "baseline", "reviews", "withdrawn"}
            or type(policy["schemaVersion"]) is not int or policy["schemaVersion"] != 1 or policy["source"] != SOURCE
            or not isinstance(policy["reviews"], dict) or not isinstance(policy["withdrawn"], list)
            or not isinstance(records, dict)
            or not all(isinstance(key, str) and NUMBER.fullmatch(key)
                       for key in (*policy["reviews"], *policy["withdrawn"]))
            or len(set(policy["withdrawn"])) != len(policy["withdrawn"])):
        raise ValueError("Invalid MLIT editorial reference")
    editions = [item["sha256"] for item in observations]
    if policy["baseline"] not in editions:
        raise ValueError("MLIT discovery baseline is no longer adopted")
    start = editions.index(policy["baseline"])
    reviews = {}
    for number, pin in policy["reviews"].items():
        if number in policy["withdrawn"]:
            continue
        card = records.get(number)
        if card is None or _digest([number, card]) != pin:
            raise ValueError("Missing or changed MLIT review")
        _validate_review(card)
        if card["anchor"] not in editions[start:]:
            raise ValueError("MLIT review refers to an unadopted edition")
        reviews[number] = card
    return start, reviews, set(policy["withdrawn"])


def _edition(ref):
    return datetime.fromisoformat(ref["observedAt"]).astimezone(JAPAN).date()


def _register(root, observations, start, reviews):
    """Keep a change until the caller has seen it, even across uneventful polls.

    Replay each *adopted* edition since the baseline. Restoration of a delisted
    row or a reverted source cannot silently restore an earlier review.
    """
    stamps = [item["observedAt"] for item in observations]
    previous, prior_proofs = _snapshot(root, observations[start - 1], stamps) if start else ({}, {})
    active, discovered = {}, {}
    for index, ref in enumerate(observations[start:]):
        rows, proofs = _snapshot(root, ref, stamps)
        for number in (active.keys() | discovered.keys()) - rows.keys():
            active.pop(number, None)
            discovered.pop(number, None)
        for number, row in rows.items():
            before = previous.get(number)
            if (start or index) and row["firstObservedAt"] != (before["firstObservedAt"] if before else ref["observedAt"]):
                raise ValueError("Inconsistent first observation of MLIT project")
            if not row["listed"] or not row.keys() <= ROW_FIELDS:
                active.pop(number, None)
                discovered.pop(number, None)
                continue
            status, _ = _classification(row, before, bool(previous), proofs, prior_proofs)
            if number in reviews:
                card = reviews[number]
                primary = card["sources"][MINISTRY]
                url = primary["url"]
                if ref["sha256"] == card["anchor"]:
                    if row["title"] != card["name"] or row["sourceLinks"] != [card["announcement"]]:
                        raise ValueError("MLIT review disagrees with adopted project")
                    active[number] = ref
                elif row != before or status == "changed_listing":
                    active.pop(number, None)
                if (proofs.get(url, primary["sha256"]) != primary["sha256"]
                        or url in prior_proofs and url not in proofs):
                    active.pop(number, None)
            elif index and status in ("newly_listed", "changed_listing"):
                # Freeze proofs at the material change, so later first-time
                # fingerprint collection cannot change a pending lead.
                discovered[number] = ref, {url: proofs[url] for url in row["sourceLinks"] if url in proofs}
        previous, prior_proofs = rows, proofs
    return rows, active, discovered


def _discovery(row, area, ref):
    # This checksum is for the adopted register edition, never the remote
    # HTML or an unseen attachment. No free-form text from a listing is sent.
    name = f"民間都市再生事業計画 認定第{row['id']}号"
    facts = {"cert": f"国土交通省認定一覧の認定日は{row['certifiedOn']}。"}
    if row["changedOn"]:
        facts["change"] = f"一覧の最終変更日は{row['changedOn'][-1]}。変更内容は未確認。"
    terms = [term for term in TERMS if term in row["title"]]
    if terms:
        facts["terms"] = "事業名にある語（利用条件や供用は未確認） " + "、".join(terms)
    return {
        "name": name, "area": area["prefectureName"] + area["areaName"],
        "source": INDEX_URL, "source_digest": ref["sha256"], "question": "", "facts": facts,
        "sources": {"国土交通省認定一覧（採用記録）": {"url": INDEX_URL, "sha256": ref["sha256"]}},
    }


def load_cases(root: Path, as_of: date | None = None) -> list[dict]:
    """Return current reviewed cases and new public discovery leads, in ID order.

    as_of is a Japanese date for expiry checks, not a historical reconstruction.
    Only the caller's completed-work ledger decides whether to spend again.
    """
    root = Path(root).absolute()
    today = as_of if as_of is not None else datetime.now(JAPAN).date()
    raw = _read_file(root, index_path(SOURCE))
    _strict_json(raw)
    observations = accepted_observations(SOURCE, raw)
    if type(today) is not date or _edition(observations[-1]) > today:
        raise ValueError("Invalid date for current MLIT evidence")
    start, reviews, withdrawn = _reference(root, observations)
    rows, active, discovered = _register(root, observations, start, reviews)
    areas = regions(Ledger(root / "data/published"))
    locations = defaultdict(list)
    for area in areas.values():
        locations[_location_key(area["prefectureName"] + area["areaName"])].append(area)

    cases = []
    for number in sorted((active.keys() | discovered.keys()) - withdrawn, key=int):
        row = rows[number]
        municipality = _area_candidate(row, locations)
        ref = active.get(number) or discovered[number][0]
        if not municipality or max([row["certifiedOn"], *row["changedOn"]]) > _edition(ref).isoformat():
            continue
        if number in active:
            card = reviews[number]
            area = areas.get(card["areaCode"])
            if (not area or card["area"] != area["prefectureName"] + area["areaName"]
                    or municipality["areaCode"] not in (area["areaCode"], area["parent"])
                    or card["reviewBy"] is not None and today.isoformat() >= card["reviewBy"]):
                continue
            source = card["sources"][MINISTRY]
            case = {k: card[k] for k in ("name", "area", "facts", "question", "sources")}
            case.update(source=source["url"], source_digest=source["sha256"])
            material = [case, card["areaCode"]]
        else:
            case = _discovery(row, municipality, ref)
            material = [case["facts"], municipality, discovered[number][1]]
        identity = {key: row[key] for key in ("id", "title", "region", "areaCodes", "certifiedOn", "changedOn", "sourceLinks")}
        cases.append({"id": number, **case, "observation": _edition(ref).isoformat(),
                      "evidence_id": _digest([SOURCE, identity, material])})
    return cases
