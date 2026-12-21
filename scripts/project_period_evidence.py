"""Apply reviewed, versioned official citations. Never infer a replacement from a reversal."""

import argparse
from copy import deepcopy
from datetime import date, datetime
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit

from project_period_holds import visible_text
from project_period_partial import DEADLINE
from project_periods import DETAIL_SOURCES, NAGOYA_PERIODS, SOURCE, detail_items, detail_periods, field_id
from project_sources import COLLECTOR_DOMAINS


REGISTER = Path(__file__).with_suffix(".json")
DATE = re.compile(r"(?:(令和|平成|昭和)(元|[0-9]{1,2})|([0-9]{4}))年([0-9]{1,2})月([0-9]{1,2})日")
ERA = {"令和": 2018, "平成": 1988, "昭和": 1925}


def compact(value):
    return "".join(unicodedata.normalize("NFKC", value).split())


def pair(text):
    """Both years must be explicit, including in the corroborating publication."""
    dates = []
    for era, year, western, month, day in DATE.findall(compact(text)):
        y = int(western) if western else ERA[era] + (1 if year == "元" else int(year))
        dates.append(date(y, int(month), int(day)).isoformat())
    if len(dates) != 2:
        raise ValueError("Expected one fully dated official interval")
    return dates


def receipt(record):
    """Derive the adopted values from the cited words, never from a table of overrides."""
    source = record["source"]
    primary, reference = record["primary"], record["reference"]
    field = record["field"]
    if (source not in DETAIL_SOURCES or not field or not record["project"]
            or (source == SOURCE and (len(field) != 2 or field[-1] not in ("公表期間", "縦覧期間")))
            or (source == "nagoya-eia" and (len(field) != 3 or field[-1] not in NAGOYA_PERIODS))
            or (source == "nagoya-planning-notices" and field != ["detail", "viewingPeriod"])):
        raise ValueError("Unknown evidence scope")
    domain = COLLECTOR_DOMAINS[source]
    for doc in primary, reference:
        parts = urlsplit(doc["url"])
        if (parts.scheme != "https" or parts.netloc != parts.hostname or parts.fragment
                or not (parts.netloc == domain or parts.netloc.endswith("." + domain))
                or not re.fullmatch("[0-9a-f]{64}", doc["sha256"])):
            raise ValueError("Evidence outside the registered publisher")
    if (urlsplit(primary["url"]).hostname != urlsplit(reference["url"]).hostname
            or urlsplit(primary["url"]).path == urlsplit(reference["url"]).path
            or primary["sha256"] == reference["sha256"]
            or not re.fullmatch("[0-9a-f]{64}", reference["textSha256"])
            or not record["subject"] or record["subject"] not in record["title"]
            or record["subject"] not in reference["title"] or not record["procedure"]
            or record["procedure"] not in reference["title"]
            or not any(record["procedure"] in part for part in [*field[:-1], record["title"]] if part)):
        raise ValueError("Evidence lacks an independent document for the project and procedure")
    labels = ("縦覧", "閲覧") if field[-1] == "viewingPeriod" else (field[-1].removesuffix("期間"),)
    if not any(label in primary["text"] and label in reference["period"] for label in labels):
        raise ValueError("Official evidence refers to another type of period")
    start, end = pair(primary["text"])
    first, last = pair(reference["period"])
    if (start <= end or first > last or (start != first and end != last)
            or (start[4:], end[4:]) != (first[4:], last[4:])):
        raise ValueError("Unconfirmed or ambiguous inspection date correction")
    datetime.strptime(record["checkedAt"], "%Y-%m-%dT%H:%M:%SZ")
    digest = sha256(json.dumps(record, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    proof = {"record": digest, "url": reference["url"], "checkedAt": record["checkedAt"],
             "field": field_id(source, (record["project"], *field)),
             "reported": [start, end], "accepted": [first, last]}
    if "deadline" in reference:
        opened, due = pair(reference["deadline"])
        if (source != SOURCE or "意見" not in reference["deadline"] or opened != first or due < last
                or not re.search(rf"(?<![0-9])0?{int(due[5:7])}月0?{int(due[8:])}日住民意見の?提出期限",
                                 compact(primary["text"]))):
            raise ValueError("Unconfirmed dependent deadline")
        proof["deadline"] = due
    elif "提出期限" in primary["text"]:
        raise ValueError("Missing evidence for a dependent deadline")
    return proof


@lru_cache(maxsize=1)
def registry():
    data = json.loads(REGISTER.read_bytes())
    records = {}
    for record in data["records"]:
        proof = receipt(record)
        if proof["record"] in records:
            raise ValueError("Duplicate period evidence")
        records[proof["record"]] = record, proof
    retired = data["retired"]
    if not isinstance(retired, dict) or not retired.keys() <= records.keys():
        raise ValueError("Unknown retired period evidence")
    for digest, stamp in retired.items():
        datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
        if stamp < records[digest][1]["checkedAt"]:
            raise ValueError("Evidence retired before registration")
    return records, retired


def primary_matches(record, body):
    """The matching line must be the only one for this field, in its own procedure."""
    if record["source"] == SOURCE:
        from discovery_aichi import period_context

        clauses = []
        for key, line, events in period_context(body):
            if list(key) == record["field"] and any(e["event"] not in (key[-1], DEADLINE) for e in events):
                return False
            clauses.append((key, line))
    else:
        from discovery_nagoya import matches_project, period_context

        if not matches_project(record["source"], body, record["project"], record["title"]):
            return False
        clauses = period_context(record["source"], record["primary"]["url"], body)
    lines = [compact(line) for key, line in clauses if list(key) == record["field"]]
    return lines == [compact(record["primary"]["text"])]


def reference_matches(record, body):
    """Check the approved visible text again, including any new correction notice."""
    reference = record["reference"]
    text = visible_text(body)
    return (sha256(text.encode()).hexdigest() == reference["textSha256"]
            and compact(reference["title"]) in text
            and all(text.count(compact(reference[k])) == 1 for k in ("period", "deadline") if k in reference))


def matches(record, source, row, url):
    return (record["source"] == source and record["project"] == row["id"]
            and record["title"] == row["title"] and record["primary"]["url"] == url)


def items(record, facts):
    source, project, path = record["source"], record["project"], record["field"]
    fields = [field for key, field in detail_items(source, project, facts) if list(key[1:]) == path]
    deadlines = []
    if source == SOURCE:
        deadlines = [e for stage in facts.get("procedures", []) if stage["title"] == path[0]
                     for e in stage["events"] if e["event"] == DEADLINE]
    return fields, deadlines


def apply_citations(source, row, facts, body, url, observed, confirm):
    """Only the identical erroneous clause is reusable. A new adjoining meeting is independent."""
    if source not in DETAIL_SOURCES:
        return facts, []
    conflicts = [(key, [start, end]) for key, start, end in detail_periods(source, row["id"], facts)
                 if start > end]
    if not conflicts:
        return facts, []
    records, retired = registry()
    result, proofs = deepcopy(facts), []
    for key, dates in conflicts:
        options = [(r, p) for digest, (r, p) in records.items()
                   if digest not in retired and matches(r, source, row, url)
                   and p["field"] == field_id(source, key) and p["reported"] == dates
                   and p["checkedAt"] <= observed and primary_matches(r, body)]
        if len(options) != 1:
            continue
        record, proof = options[0]
        fields, deadlines = items(record, result)
        if len(fields) != 1 or len(deadlines) != int("deadline" in proof) or not confirm(record):
            continue
        target = fields[0]
        if source == SOURCE:
            if result.get("officialTitle") != record["title"]:
                continue
            if deadlines:
                if deadlines[0]["dates"] != [dates[1][:4] + proof["deadline"][4:]]:
                    continue
                deadlines[0]["dates"] = [proof["deadline"]]
            target["dates"] = proof["accepted"].copy()
        elif source == "nagoya-eia":
            target["date"], target["endDate"] = proof["accepted"]
        elif source == "nagoya-planning-notices":
            if not target.get("viewingPeriod"):
                continue
            target["startDate"], target["endDate"] = proof["accepted"]
            target["viewingPeriod"] = record["reference"]["period"]
        proofs.append(deepcopy(proof))
    return result, sorted(proofs, key=lambda p: p["field"])


def check_citations(source, row, observed, previous=None):
    """Resolve each receipt against trusted evidence, independently of the submitted snapshot."""
    detail = row.get("detail", {})
    prior = (previous or {}).get("periodEvidence", [])
    current = row.get("periodEvidence", [])
    rechecked = observed in (detail.get("factsObservedAt"), detail.get("partialObservedAt"))
    if previous is not None and prior != current and not rechecked:
        held = {r["field"] for r in row.get("periodHold", {}).get("ranges", [])}
        if [p for p in prior if p["field"] not in held] != current:
            raise ValueError("Changing a citation requires a new observation")
    if "periodEvidence" not in row:
        return
    proofs = row["periodEvidence"]
    if not isinstance(proofs, list) or not proofs:
        raise ValueError("Missing inspection citation")
    records, retired = registry()
    facts = detail["facts"]
    seen = set()
    for proof in proofs:
        if not isinstance(proof, dict) or not isinstance(proof.get("record"), str) or proof["record"] not in records:
            raise ValueError("Unknown period citation")
        record, expected = records[proof["record"]]
        if (proof != expected or proof["checkedAt"] > observed or proof["field"] in seen
                or record["source"] != source or record["project"] != row["id"]
                or record["primary"]["url"] != detail["url"]
                or (rechecked and record["title"] != row["title"])
                or (rechecked and proof["record"] in retired and retired[proof["record"]] <= observed)
                or any(item["field"] == proof["field"] for item in row.get("periodHold", {}).get("ranges", []))):
            raise ValueError("Mismatched inspection citation")
        seen.add(proof["field"])
        periods = [[a, b] for key, a, b in detail_periods(source, row["id"], facts)
                   if field_id(source, key) == proof["field"]]
        fields, deadlines = items(record, facts)
        if (len(fields) != 1 or periods != [proof["accepted"]]
                or [d["dates"] for d in deadlines] != ([[proof["deadline"]]] if "deadline" in proof else [])
                or (source == SOURCE and facts.get("officialTitle") != record["title"])
                or (source == "nagoya-planning-notices" and facts["viewingPeriod"] != record["reference"]["period"])):
            raise ValueError("Inspection facts do not match the official citation")


def check_originals(record, primary, reference):
    """Reproducible review of saved official responses, without network access in CI."""
    proof = receipt(record)
    for name, body in (("primary", primary), ("reference", reference)):
        if sha256(body).hexdigest() != record[name]["sha256"]:
            raise ValueError("Original document hash mismatch")
    if not primary_matches(record, primary) or not reference_matches(record, reference):
        raise ValueError("Official text is missing, ambiguous or outside the registered procedure")
    from collect_development_discovery import PARSER

    source, url = record["source"], record["primary"]["url"]
    facts = PARSER[source].extract_detail(source, url, primary)
    periods = [[a, b] for key, a, b in detail_periods(source, record["project"], facts)
               if list(key[1:]) == record["field"]]
    if periods != [proof["reported"]] or (source == SOURCE and facts["officialTitle"] != record["title"]):
        raise ValueError("Primary period does not match the registered project and procedure")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("register", type=Path)
    parser.add_argument("primary", type=Path)
    parser.add_argument("reference", type=Path)
    args = parser.parse_args()
    primary, reference = args.primary.read_bytes(), args.reference.read_bytes()
    entry, = [r for r in json.loads(args.register.read_bytes())["records"]
              if r["primary"]["sha256"] == sha256(primary).hexdigest()
              and r["reference"]["sha256"] == sha256(reference).hexdigest()]
    check_originals(entry, primary, reference)
    print(json.dumps(receipt(entry), ensure_ascii=False, indent=2))
