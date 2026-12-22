"""Discover and follow projects from official registers. Store changes as immutable observations."""
import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from lxml.etree import ParserError

from discovery_fetch import OfficialFetch, official_fetch
from project_collection_schedule import CHECK_INTERVAL
from project_period_evidence import apply_citations, check_citations, reference_matches
from project_period_holds import detail_hold
from project_period_partial import matches_detail, partial_detail
from project_periods import REASON as PERIOD_ERROR, reversed_periods
from project_observation_report import observation_heading, report_observation, safe_observation_error
from source_update_errors import record_retry_hint

import discovery_aichi
import discovery_mlit
import discovery_nagoya
import discovery_notice_scope
import discovery_notices
import discovery_osaka
import discovery_tokyo
import discovery_yokohama

MODULES = (discovery_aichi, discovery_mlit, discovery_nagoya, discovery_notices, discovery_osaka,
           discovery_tokyo, discovery_yokohama)
PARSER = {source: module for module in MODULES for source in module.SOURCES}
SOURCES = {source: module.SOURCES[source] for source, module in PARSER.items()}
ROOT = Path(__file__).resolve().parents[1]
HISTORY = ROOT / "data/published/project-history"
ORIGINALS = ROOT / "data/raw/development-discovery"
DETAIL_LIMIT = 12
DOCUMENT_LIMIT = 6
OSAKA_LICENSE = "https://www.city.osaka.lg.jp/main/site_policy/0000000160.html"
OPTIONAL_ERRORS = (HTTPException, OSError, ParserError, ValueError)


@dataclass
class CheckCounts:
    targeted: int | None = None
    selected: int = 0
    succeeded: int = 0
    failed: int = 0
    changed: int = 0

    def table_row(self, name):
        targeted = self.targeted if self.targeted is not None else "—"
        unselected = self.targeted - self.selected if self.targeted is not None else "—"
        return f"| {name} | {targeted} | {self.selected} | {self.succeeded} | {self.failed} | {unselected} |"


@dataclass
class ObservationCoverage:
    register: CheckCounts = field(default_factory=lambda: CheckCounts(targeted=1))
    details: CheckCounts = field(default_factory=CheckCounts)
    pdfs: CheckCounts = field(default_factory=CheckCounts)
    originals: CheckCounts = field(default_factory=CheckCounts)
    pdf_not_modified: int = 0
    listed_projects: int | None = None
    changes: tuple[str, int, int, int, int] | None = None
    held_details: int = 0
    new_holds: int = 0
    independent_updates: int = 0
    corroborated: int = 0
    released: int = 0
    explicit: int = 0
    unconfirmed: int = 0

    @property
    def partial(self):
        return bool(self.details.failed or self.pdfs.failed or self.explicit or self.unconfirmed)

    def summary(self, source, failed):
        result = "successful"
        if failed:
            result = "failed"
        elif self.partial:
            result = "partial"
        lines = [
            observation_heading(source),
            "",
            f"Result **{result}**",
            "",
            "| Check | Targeted | Selected | Succeeded | Failed | Unselected | Held |",
            "|---|---:|---:|---:|---:|---:|---:|",
            self.register.table_row("Required register") + " 0 |",
            self.details.table_row("Project details") + f" {self.held_details} |",
            self.pdfs.table_row("Linked PDFs") + " 0 |",
            self.originals.table_row("Required archive originals") + " 0 |",
            "",
        ]
        if self.listed_projects is not None:
            lines.append(f"Projects listed **{self.listed_projects}**.")
        if self.details.targeted is not None:
            lines.append(f"Detail facts new or changed **{self.details.changed}** and unchanged "
                         f"**{self.details.succeeded - self.details.changed}**.")
        if self.explicit or self.unconfirmed or self.released:
            lines.extend([
                f"Project details held this check **{self.held_details}**, new or changed holds **{self.new_holds}**, "
                f"released **{self.released}**.",
                f"Outstanding reversed ranges: both years explicit **{self.explicit}**, "
                f"source unconfirmed **{self.unconfirmed}**.",
            ])
        if self.corroborated:
            lines.append(f"Periods confirmed by a separate publication **{self.corroborated}**.")
        if self.independent_updates:
            lines.append(f"Independent updates on held pages **{self.independent_updates}**.")
        if self.pdfs.targeted is not None:
            lines.append(f"PDF content new or changed **{self.pdfs.changed}** and unchanged "
                         f"**{self.pdfs.succeeded - self.pdfs.changed}**, including HTTP 304 "
                         f"**{self.pdf_not_modified}**.")
        if self.changes is not None:
            outcome, new, updated, originals, validators = self.changes
            lines.extend([
                f"Observation **{outcome}**.",
                f"Project records new **{new}** and updated **{updated}**.",
                f"Archive evidence changes **{originals}**. PDF validator changes with identical content "
                f"**{validators}**.",
            ])
        return "\n".join(lines)


def pdf_content(fingerprint):
    if fingerprint is not None:
        return fingerprint.get("sha256"), fingerprint.get("bytes")
    return None


def project_record(row):
    # Exclude observation timestamps and the pending final-fetch flag from project changes.
    record = {key: value for key, value in row.items() if key not in {"firstObservedAt", "finalDetailUrl"}}
    if "detail" in record:
        record["detail"] = {key: value for key, value in record["detail"].items() if key != "factsObservedAt"}
    return record


def observation_changes(previous, state):
    prior = {row["id"]: row for row in previous.get("projects", [])}
    current = {row["id"]: row for row in state["projects"]}
    new = len(current.keys() - prior.keys())
    updated = sum(project_record(current[key]) != project_record(prior[key]) for key in current.keys() & prior.keys())
    earlier = {row["url"]: row for row in previous.get("originals", [])}
    originals = {row["url"]: row for row in state["originals"]}
    archive_changes = sum(earlier.get(url) != originals.get(url) for url in earlier.keys() | originals.keys())
    old_pdfs = previous.get("pdfFingerprints", {})
    pdfs = state["pdfFingerprints"]
    pdf_changes = sum(pdf_content(old_pdfs.get(url)) != pdf_content(pdfs.get(url))
                      for url in old_pdfs.keys() | pdfs.keys())
    validators = sum(old_pdfs[url] != pdfs[url] and pdf_content(old_pdfs[url]) == pdf_content(pdfs[url])
                     for url in old_pdfs.keys() & pdfs.keys())
    if previous == state:
        outcome = "unchanged"
    elif new or updated:
        outcome = "project records changed"
    elif pdf_changes or archive_changes:
        outcome = "evidence changed"
    elif validators and all(previous.get(key) == value for key, value in state.items() if key != "pdfFingerprints"):
        outcome = "HTTP validators only"
    else:
        outcome = "collector metadata changed"
    return outcome, new, updated, archive_changes, validators


def immutable_write(dest, data):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
        name = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            try:
                os.link(name, dest)
            except FileExistsError:
                if dest.read_bytes() != data:
                    raise ValueError(f"conflicting contents at {dest}")
        finally:
            name.unlink(missing_ok=True)


def natural_id(value):
    return tuple((1, int(part)) if part.isdecimal() else (0, part) for part in re.split(r"(\d+)", value))


def selection(keys, urgent, slot, limit):
    """Reserve half the budget for a rotating slice even while new projects arrive."""
    if not keys:
        return []
    width = max(1, limit // 2)
    start = (slot * width) % len(keys)
    rotated = keys[start:] + keys[:start]
    return list(dict.fromkeys([*rotated[:width], *urgent, *rotated[width:]]))[:limit]


def linked_pdfs(row):
    sources = [row, row.get("detail", {}).get("facts", {})]
    for obj in sources:
        urls = [doc["url"] for doc in obj.get("documents", [])]
        if obj.get("documentUrl"):
            urls.append(obj["documentUrl"])
        for url in urls:
            p = urlsplit(url)
            if p.path.lower().endswith(".pdf") or (p.netloc == "www.toshiseibi.metro.tokyo.lg.jp"
                                                   and p.path.startswith("/documents/")):
                yield url


def pdf_bytes(get, url):
    body = get(url)
    if not body.startswith(b"%PDF-"):
        raise ValueError("official link no longer serves a PDF")
    return body


def osaka_originals(source, urls, get, folder, counts=None):
    if counts is None:
        counts = CheckCounts()
    counts.targeted = len(urls)
    originals = []
    for url in sorted(urls):
        counts.selected += 1
        try:
            p = urlsplit(url)
            # These two city-authored tabular registers contain official notice names and dates.
            if (source != "osaka-city-planning-inspections" or p.netloc != "www.city.osaka.lg.jp"
                    or not re.fullmatch(r"/toshikeikaku/cmsfiles/contents/0000444/444122/[\w.-]+\.pdf", p.path)):
                raise ValueError("unapproved original register URL")
            body = pdf_bytes(get, url)
            digest = sha256(body).hexdigest()
            immutable_write(folder / source / f"{digest}.pdf", body)
        except Exception:
            counts.failed += 1
            raise
        counts.succeeded += 1
        originals.append({"url": url, "sha256": digest, "bytes": len(body), "publisher": "大阪市",
                          "reuseTerms": OSAKA_LICENSE,
                          "path": f"data/raw/development-discovery/{source}/{digest}.pdf"})
    return originals


def collect_register(source, previous, observed, get):
    rows = list(PARSER[source].collect(source, get))
    # A register with a bad identity/date cannot establish which notices disappeared.
    if reversed_periods({"source": source, "projects": rows}):
        raise ValueError(PERIOD_ERROR)
    prior = {row["id"]: row for row in previous.get("projects", [])}
    current = {}
    archive_urls = set()
    urgent_details = []
    for row in rows:
        key = row["id"]
        if not isinstance(key, str) or not key or not row["title"] or key in current:
            raise ValueError("invalid or duplicate source-local identifier")
        if url := row.pop("archiveIndexUrl", None):
            archive_urls.add(url)
        old = prior.get(key, {})
        row["firstObservedAt"] = old.get("firstObservedAt", observed)
        row["listed"] = True
        if source == discovery_notice_scope.HAKOZAKI and any(
                old.get(field) != row.get(field) for field in ("recordSha256", "announcedOn", "trackUrl")):
            if row.get("trackUrl") and old:
                urgent_details.append(key)
        elif "detail" in old:
            row["detail"] = old["detail"]
        for key_name in ("periodHold", "periodEvidence"):
            if key_name in old:
                row[key_name] = old[key_name]
        if not row.get("trackUrl") and (last_url := old.get("trackUrl") or old.get("finalDetailUrl")):
            row["finalDetailUrl"] = last_url
            urgent_details.append(key)
        if row.get("trackUrl") and previous and (
                not old or old.get("trackUrl") != row["trackUrl"]
                or (old["firstObservedAt"] > previous["baselineObservedAt"] and
                    row.get("detail", {}).get("url") != row["trackUrl"])):
            urgent_details.append(key)
        current[key] = row
    for key, old in prior.items():
        if key not in current:
            current[key] = {**old, "listed": False}
            current[key].pop("finalDetailUrl", None)
    return current, prior, urgent_details, archive_urls


def build(source, previous, observed, get, folder, warn, coverage=None):
    if coverage is None:
        coverage = ObservationCoverage()
    coverage.register.selected = 1
    try:
        current, prior, urgent_details, archive_urls = collect_register(source, previous, observed, get)
    except Exception:
        coverage.register.failed = 1
        raise
    coverage.register.succeeded = 1
    coverage.listed_projects = sum(row["listed"] for row in current.values())
    module = PARSER[source]
    baseline = previous.get("baselineObservedAt", observed)
    slot = (datetime.fromisoformat(observed) - datetime.fromisoformat(baseline)) // CHECK_INTERVAL
    keys = sorted((k for k, row in current.items() if row["listed"] and (row.get("trackUrl") or row.get("finalDetailUrl"))),
                  key=natural_id, reverse=True)
    selected_details = selection(keys, sorted(urgent_details, key=natural_id, reverse=True), slot, DETAIL_LIMIT)
    coverage.details.targeted = len(keys)
    coverage.details.selected = len(selected_details)

    def confirm(record):
        # Only reviewed URLs are retrieved, through the same bounded publisher client.
        try:
            return reference_matches(record, get(record["reference"]["url"]))
        except OPTIONAL_ERRORS as error:
            warn(f"{source} corroborating document — {safe_observation_error(error)}")
            return False

    refreshed = set()
    for k in selected_details:
        row = current[k]
        url = row.get("trackUrl") or row["finalDetailUrl"]
        try:
            body = get(url)
            detail = module.extract_detail(source, url, body)
            detail, citations = apply_citations(source, row, detail, body, url, observed, confirm)
            hold = detail_hold(source, row, detail, body)
            previous_period = "periodHold" in row or "periodEvidence" in row
            identity_matches = not (hold or previous_period) or matches_detail(source, row, detail, body)
            if previous_period and not identity_matches:
                raise ValueError("Unconfirmed project detail identity")
            if source == discovery_notice_scope.HAKOZAKI and detail["publishedOn"] != row["announcedOn"]:
                raise ValueError("Different publication dates in the notice and its detail")
        except OPTIONAL_ERRORS as error:
            coverage.details.failed += 1
            warn(f"{source} project detail — {safe_observation_error(error)}")
            continue
        prior_citations = row.pop("periodEvidence", [])
        confirmed = {proof["record"] for proof in citations}
        if hold:
            coverage.held_details += 1
            if hold != row.get("periodHold"):
                coverage.new_holds += 1
                warn(f"{source} project detail — reversed inspection period held for review")
            row["periodHold"] = hold
            independent = (partial_detail(source, row, detail, body, url, observed, citations)
                           if identity_matches else None)
            if independent is not None:
                row["detail"] = independent
                coverage.independent_updates += 1
            else:
                # The stored facts did not change. Only keep their original provenance.
                citations = prior_citations
            withheld = {r["field"] for r in hold["ranges"]}
            citations = [c for c in citations if c["field"] not in withheld]
        else:
            released = row.pop("periodHold", None) is not None
            coverage.released += released
            coverage.details.succeeded += 1
            refreshed.add(k)
            last_detail = row.get("detail", {})
            changed = last_detail.get("facts") != detail
            coverage.details.changed += changed
            if changed or released or prior_citations != citations or last_detail.get("url") != url:
                row["detail"] = {"url": url, "facts": detail, "factsObservedAt": observed}
            row.pop("finalDetailUrl", None)
        if citations:
            row["periodEvidence"] = citations
            coverage.corroborated += sum(proof["record"] in confirmed for proof in citations)

    for row in current.values():
        if not row["listed"]:
            continue
        for item in row.get("periodHold", {}).get("ranges", []):
            if item["evidence"] == "explicit":
                coverage.explicit += 1
            else:
                coverage.unconfirmed += 1

    # Track the binary even when an issuing authority reuses the URL for a revised PDF.
    documents = dict(previous.get("pdfFingerprints", {}))
    links = sorted({url for row in current.values() if row["listed"] for url in linked_pdfs(row)})
    if source in discovery_notice_scope.SOURCES:
        # Walk the most recent meetings/notices first, without growing the recurring cap.
        recent = sorted((row for row in current.values() if row["listed"]),
                        key=lambda row: row.get("meetingOn", row.get("announcedOn", "")), reverse=True)
        # A detail carried over from a review branch is not a fresh authorization to fetch its links.
        links = list(dict.fromkeys(url for row in recent
                                   if "detail" not in row or row["id"] in refreshed
                                   for url in linked_pdfs(row)))
    prior_links = {url for row in prior.values() if row["listed"] for url in linked_pdfs(row)}
    # Retry uncaptured links even if a prior snapshot already listed the document.
    new_links = [url for url in links if url not in prior_links]
    new_links.extend(url for url in links if url in prior_links and url not in documents)
    selected_pdfs = selection(links, new_links, slot, DOCUMENT_LIMIT)
    coverage.pdfs.targeted = len(links)
    coverage.pdfs.selected = len(selected_pdfs)
    for url in selected_pdfs:
        prior_pdf = documents.get(url)
        not_modified = False
        try:
            if hasattr(get, "observe_pdf"):
                fingerprint, not_modified = get.observe_pdf(url, prior_pdf)
            elif hasattr(get, "fingerprint"):
                fingerprint = get.fingerprint(url, prior_pdf)
            else:
                body = pdf_bytes(get, url)
                fingerprint = {"sha256": sha256(body).hexdigest(), "bytes": len(body)}
        except OPTIONAL_ERRORS as error:
            coverage.pdfs.failed += 1
            warn(f"{source} linked PDF — {safe_observation_error(error)}")
            continue
        coverage.pdfs.succeeded += 1
        coverage.pdfs.changed += pdf_content(prior_pdf) != pdf_content(fingerprint)
        coverage.pdf_not_modified += not_modified
        documents[url] = fingerprint

    return {"schemaVersion": 1, "source": source, **SOURCES[source], "baselineObservedAt": baseline,
            "projects": [current[k] for k in sorted(current, key=natural_id)],
            "pdfFingerprints": documents, "originals": osaka_originals(source, archive_urls, get, folder, coverage.originals)}


def validate_notice(source, content, name):
    if source == discovery_yokohama.SOURCE_ID:
        discovery_yokohama.validate_candidate(content, name)
    elif source in discovery_notice_scope.SOURCES:
        discovery_notice_scope.validate_candidate(source, content, name)


def transport(source):
    if source in discovery_notice_scope.SOURCES:
        start = discovery_notice_scope.START_PAGES[source][0]
        return OfficialFetch(start, (), scope=lambda link: discovery_notice_scope.approved(source, link))
    extra_hosts = ("www.kankyo.metro.tokyo.lg.jp",) if source == "tokyo-eia" else ()
    return official_fetch(SOURCES[source]["url"], extra_hosts)


def collect(source, history, originals, now, get, coverage=None):
    directory = history / source
    directory.mkdir(parents=True, exist_ok=True)
    lock = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        latest = max(directory.glob("*.json"), default=None)
        content = latest.read_bytes() if latest else None
        if latest:
            # A pending review's carry-over state must not opt into detail or PDF fetching.
            validate_notice(source, content, latest.name)
        previous = json.loads(content) if latest else {}
        if latest and (previous.get("source") != source or latest.stem != previous["observedAt"].replace(":", "-")):
            raise ValueError("previous snapshot does not match the source or timestamp")
        if latest and reversed_periods(previous):
            raise ValueError("Recheck the pending observation against the accepted history before collecting")
        for row in previous.get("projects", []):
            if "periodEvidence" in row:
                check_citations(source, row, previous["observedAt"])
        observed = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        state = build(source, previous, observed, get, originals,
                      lambda message: print(f"Warning — {message}", file=sys.stderr), coverage)
        by_id = {r["id"]: r for r in previous.get("projects", [])}
        for row in state["projects"]:
            check_citations(source, row, observed, by_id.get(row["id"], {}))
        if latest:
            last_stamp = previous.pop("observedAt")
            if previous == state:
                if coverage is not None:
                    coverage.changes = observation_changes(previous, state)
                return None
            if observed <= last_stamp:
                raise ValueError("new observation must follow the latest snapshot")
        changes = observation_changes(previous, state) if coverage is not None else None
        state["observedAt"] = observed
        destination = directory / (observed.replace(":", "-") + ".json")
        content = (json.dumps(state, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
        validate_notice(source, content, destination.name)
        immutable_write(destination, content)
        if coverage is not None:
            coverage.changes = changes
        return destination
    finally:
        os.close(lock)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--source", choices=sorted(SOURCES))
    action.add_argument("--list-sources", choices=["all", "daily", "weekly"])
    parser.add_argument("--history-dir", type=Path, default=HISTORY)
    parser.add_argument("--originals-dir", type=Path, default=ORIGINALS)
    parser.add_argument("--record-coverage", action="store_true",
                        help="Mark complete checks in an isolated, temporary history directory")
    args = parser.parse_args()
    if args.list_sources:
        # Retain the legacy selectors for callers listing by frequency.
        print(json.dumps([] if args.list_sources == "daily" else sorted(SOURCES)))
        return
    coverage = ObservationCoverage()
    marker = args.history_dir / ".complete"
    if args.record_coverage and (args.history_dir.resolve() == HISTORY.resolve() or marker.exists()):
        parser.error("Recording coverage requires a fresh, temporary directory")
    try:
        get = transport(args.source)
        path = collect(args.source, args.history_dir, args.originals_dir, datetime.now(timezone.utc), get, coverage)
    except Exception as error:
        record_retry_hint(error)
        report_observation(coverage.summary(args.source, failed=True))
        parser.exit(1, f"{args.source}: {safe_observation_error(error)}\n")
    if args.record_coverage and path and not coverage.partial:
        immutable_write(marker, f"{args.source}\n".encode())
    report_observation(coverage.summary(args.source, failed=False))
    print(path or f"{args.source}: no changed observations")


if __name__ == "__main__":
    main()
