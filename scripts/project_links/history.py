"""Read factual changes to individual listings, separately from identity evidence."""
from dataclasses import dataclass
from hashlib import sha256

from insights.inputs import digest
from insights.project_candidates import _read_file, _strict_json
from insights.projects import pointer
from project_history_index import PUBLISHED, accepted_observations, index_path

from .assessment import consistent_detail
from .records import RETAIL, ROUTES, _identity_fields, _rows


@dataclass(frozen=True)
class Listing:
    key: str
    title: str
    raw: dict
    facts: dict
    documents: dict
    pdf: dict


@dataclass(frozen=True)
class Frame:
    stamp: str
    sha: str
    rows: dict


def _listing(source, data, local, title, row):
    # Neither the timestamp of the list nor the order of neighbouring rows is
    # a change to this project. Never put body text or developer names in HTML.
    if source in ROUTES:
        row = data
        facts = {k: row[k] for k in ("project", "facts", "areaCodes") if k in row}
    else:
        facts = {k: v for k, v in row.items() if k not in ("firstObservedAt", "listed", "detail")}
        detail = row.get("detail")
        if (detail and not row.get("finalDetailUrl") and detail["url"] == (row.get("trackUrl") or row.get("url"))
                and consistent_detail({"source": source, "title": title, "fields": _identity_fields(row)})):
            facts.update({"detail." + k: v for k, v in detail["facts"].items()})
            facts["detail.url"] = detail["url"]
        elif detail:
            # The matcher's rejected redirect or contradictory title is never a
            # source of displayable facts, including in a historical comparison.
            row = {k: v for k, v in row.items() if k != "detail"}
            facts["unverifiedDetail"] = True
    documents = {}
    links = set()
    for field in list(facts):
        if field in ("documents", "detail.documents", "sourceLinks"):
            sequence = facts.pop(field)
            documents[field] = sorted(sequence, key=digest)
            links.update(doc["url"] if isinstance(doc, dict) else doc for doc in sequence)
        elif field in ("url", "noticeUrl", "trackUrl", "summaryUrl", "documentUrl", "finalDetailUrl",
                       "detail.url", "detail.documentUrl"):
            documents[field] = facts.pop(field)
            links.add(documents[field])
    pdf = {url: proof["sha256"] for url, proof in data.get("pdfFingerprints", {}).items() if url in links}
    return Listing(source + ":" + local, title, row, facts, documents, pdf)


def frames(root, source, ref):
    """Check each observation against the exact ledger used by the matcher."""
    index = _read_file(root, index_path(source))
    sequence = accepted_observations(source, index)
    if (sha256(index).hexdigest() != ref["indexSha256"] or digest(sequence) != ref["historyDigest"]
            or len(sequence) != ref["observationCount"] or sequence[-1]["sha256"] != ref["sha256"]
            or sequence[-1]["observedAt"] != ref["observedAt"]):
        raise ValueError("Observation index changed during matching")
    result = []
    for item in sequence:
        stamp = item["observedAt"]
        body = _read_file(root, f"{PUBLISHED}/{source}/{stamp.replace(':', '-')}.json")
        if sha256(body).hexdigest() != item["sha256"]:
            raise ValueError("Tracked observation changed during matching")
        data = _strict_json(body)
        if data["source"] != source or data["observedAt"] != stamp:
            raise ValueError("Wrong tracking evidence")
        rows = {}
        for local, _, _, title, row in _rows(source, data):
            listing = _listing(source, data, local, title, row)
            if listing.key in rows:
                raise ValueError("Duplicate listing")
            rows[listing.key] = listing
        result.append(Frame(stamp, item["sha256"], rows))
    return result


def select(frame, source, selector):
    if source in ROUTES:
        if selector is not None:
            raise ValueError("A route must use its own observation")
        return [frame.rows[source + ":project"]]
    at, keys = ("/facts/notices", {"storeName", "noticeId"}) if source in RETAIL else ("/projects", {"id"})
    if (not isinstance(selector, dict) or selector.keys() != {"at", "key", "value"} or selector["at"] != at
            or selector["key"] not in keys or not isinstance(selector["value"], str) or not selector["value"]):
        raise ValueError("Invalid project evidence selector")
    # A store name or notice number alone is insufficient across editions.
    # Prove uniqueness in the cited edition, then follow its composite key.
    return [row for row in frame.rows.values() if row.raw.get(selector["key"]) == selector["value"]]


def exact(row, expect):
    if not isinstance(expect, dict) or not expect:
        return False
    try:
        return all(path.startswith("/") and digest(pointer(row.raw, path)) == digest(value)
                   for path, value in expect.items())
    except (KeyError, IndexError, ValueError, TypeError):
        return False


def difference(left, right):
    """Reasons since a previous *row*, including PDF replacements, not first hashes."""
    reasons = set()
    if left.facts != right.facts:
        reasons.add("progress")
    if left.documents != right.documents or any(right.pdf.get(k) != v for k, v in left.pdf.items()):
        reasons.add("document")
    return reasons


def changes_since(history, start):
    """Catch short lived removals and A -> B -> A between two successful passes."""
    result = {}
    for a, b in zip(history[start - 1:], history[start:]):
        for key in a.rows.keys() | b.rows.keys():
            if key not in a.rows:
                reasons = {"added"}
            elif key not in b.rows:
                reasons = {"removed"}
            else:
                reasons = difference(a.rows[key], b.rows[key])
            if reasons:
                result.setdefault(key, set()).update(reasons)
    return result
