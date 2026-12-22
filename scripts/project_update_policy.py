"""Admit routine project observations after the independent public data verifier."""

from datetime import date, datetime, timedelta, timezone
import json
import re
from urllib.parse import urlsplit

from collect_project_history import SOURCES as HISTORY_SOURCES
from discovery_fetch import MAX_PDF_BYTES, PDF_HEADER, validators
from osaka_city_retail import SOURCE_ID as OSAKA_CITY_RETAIL
from osaka_retail_notices import FISCAL_YEAR, OPINIONS, SOURCE_ID as RETAIL
from project_history_review import PUBLISHED, SNAPSHOT, accepted_files, append_only_changes
from project_period_evidence import check_citations, registry
from project_periods import REASON as PERIOD_ERROR, reversed_periods
from project_sources import COLLECTOR_DOMAINS
from source_update_pr import UpdateError, git


IDENTITY = {"source", "project", "publisher", "areaCodes", "url", "observedAt"}
DISCOVERY_FIELDS = IDENTITY | {"schemaVersion", "baselineObservedAt", "projects", "pdfFingerprints", "originals"}
HISTORY_FIELDS = IDENTITY | {"pageSha256", "sourceUpdatedOn", "facts"}
SHA256 = re.compile(r"[0-9a-f]{64}")
MONTH = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")
PROGRESS = "tokyo-yurakucho-progress"
JAPAN = timezone(timedelta(hours=9))


class ProjectReviewRequired(ValueError):
    """A fixed reason safe to report from an untrusted candidate."""


def require(condition, reason):
    if not condition:
        raise ProjectReviewRequired(reason)


def unique_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "Malformed project observation")
    return result


def invalid_constant(_):
    raise ProjectReviewRequired("Malformed project observation")


def snapshot(path, blob):
    try:
        data = json.loads(git("cat-file", "blob", blob), object_pairs_hook=unique_object,
                          parse_constant=invalid_constant)
        stamp = data["observedAt"]
        require(datetime.fromisoformat(stamp).strftime("%Y-%m-%dT%H:%M:%SZ") == stamp
                and path.endswith("/" + stamp.replace(":", "-") + ".json"), "Invalid project observation time")
    except (KeyError, TypeError, ValueError, RecursionError, UpdateError):
        raise ProjectReviewRequired("Malformed project observation") from None
    return data


def canonical(value):
    return json.dumps(value, sort_keys=True, allow_nan=False)


def linked_evidence(projects, hosts):
    links = set()
    for row in projects:
        if row["listed"] is not True:
            continue
        for facts in (row, row.get("detail", {}).get("facts", {})):
            urls = [item["url"] for item in facts.get("documents", [])]
            if facts.get("documentUrl"):
                urls.append(facts["documentUrl"])
            for url in urls:
                parts = urlsplit(url)
                if (parts.scheme == "https" and parts.netloc in hosts and not parts.fragment
                        and (parts.path.lower().endswith(".pdf") or (
                            parts.netloc == "www.toshiseibi.metro.tokyo.lg.jp"
                            and parts.path.startswith("/documents/")))):
                    links.add(url)
    return links


def evidence_only(source, before, after):
    """Attest only a previously held, unchanged fact now backed by a reviewed citation."""
    if len(before["projects"]) != len(after["projects"]):
        return False
    changed = False
    for old, new in zip(before["projects"], after["projects"], strict=True):
        if canonical(old) == canonical(new):
            continue
        if ("periodHold" not in old or "periodEvidence" in old or "periodEvidence" not in new
                or "detail" not in old or "detail" not in new or not new.get("listed")
                or new.get("trackUrl") != new["detail"]["url"]):
            return False
        check_citations(source, new, after["observedAt"])
        _, retired = registry()
        if any(p["record"] in retired for p in new["periodEvidence"]):
            return False
        waiting = {(r["field"], r["start"], r["end"]) for r in old["periodHold"]["ranges"]}
        if waiting != {(p["field"], *p["reported"]) for p in new["periodEvidence"]}:
            return False
        expected = {key: value for key, value in old.items() if key != "periodHold"}
        expected["detail"] = {**old["detail"], "factsObservedAt": after["observedAt"]}
        expected["detail"].pop("partialObservedAt", None)
        expected["periodEvidence"] = new["periodEvidence"]
        if canonical(expected) != canonical(new):
            return False
        changed = True
    return changed


def check_discovery(source, before, after, publisher_host):
    require(type(after["schemaVersion"]) is int and after["schemaVersion"] == 1, "Project schema changed")
    require(not reversed_periods(after), PERIOD_ERROR)
    require(not any("periodHold" in row and row["listed"] for row in after["projects"]),
            "Project details held for review")
    unchanged = DISCOVERY_FIELDS - {"observedAt", "pdfFingerprints", "projects"}
    require(canonical({key: before[key] for key in unchanged}) == canonical({key: after[key] for key in unchanged}),
            "Project facts or archive changed")
    if canonical(before["projects"]) != canonical(after["projects"]):
        require(evidence_only(source, before, after)
                and canonical(before["pdfFingerprints"]) == canonical(after["pdfFingerprints"]),
                "Project facts or archive changed")
        return True
    previous, current = before["pdfFingerprints"], after["pdfFingerprints"]
    require(isinstance(current, dict) and previous.keys() <= current.keys(), "Prior project evidence was removed")
    require(previous != current, "Project observation has no evidence changes")
    hosts = {publisher_host}
    if source == "tokyo-eia":
        hosts.add("www.kankyo.metro.tokyo.lg.jp")
    links = linked_evidence(after["projects"], hosts)
    for url, proof in current.items():
        fields = {"sha256", "bytes"} | validators(proof.get("etag"), proof.get("lastModified")).keys()
        require(proof.keys() == fields and SHA256.fullmatch(proof["sha256"])
                and type(proof["bytes"]) is int and len(PDF_HEADER) <= proof["bytes"] <= MAX_PDF_BYTES,
                "Invalid project PDF fingerprint")
        if url in previous:
            require(all(proof[key] == previous[url][key] for key in ("sha256", "bytes")),
                    "Existing project PDF content changed")
        require(proof == previous.get(url) or url in links, "Project PDF is not linked from the official listing")
    return bool(current.keys() - previous.keys())


def official_date(value):
    return date.fromisoformat(value).isoformat() == value


def check_progress(before, after, observed_on):
    require(before.keys() == after.keys() == {"listedReports"}, "Progress report format changed")
    previous, current = before["listedReports"], after["listedReports"]
    require(isinstance(current, list) and len(current) == len(previous) + 1 and current[:-1] == previous,
            "Progress reports changed beyond a single append")
    item = current[-1]
    month = item["asOfMonth"]
    require(item.keys() == {"asOfMonth", "url"} and MONTH.fullmatch(month)
            and official_date(month + "-01") and previous[-1]["asOfMonth"] < month <= observed_on[:7]
            and re.fullmatch(rf"https://www\.tokyometro-newline\.jp/yurakucho/pdf/progress/"
                             rf"{month.replace('-', '/')}(?:[_-][A-Za-z0-9_-]+)?\.pdf", item["url"]),
            "Unexpected new progress report")


def check_retail(before, after, observed_on):
    require(before.keys() == after.keys() == {"fiscalYear", "notices"}
            and type(after["fiscalYear"]) is int and after["fiscalYear"] == FISCAL_YEAR,
            "Retail notice format changed")
    previous, current = before["notices"], after["notices"]
    require(isinstance(current, list) and len(current) == len(previous) + 1 and current[:-1] == previous,
            "Retail notices changed beyond a single append")
    item = current[-1]
    filed = item["filedOn"]
    require(item.keys() == {"storeName", "municipality", "filedOn", "prefecturalOpinion", "summaryUrl"}
            and all(isinstance(item[key], str) and item[key].strip() for key in ("storeName", "municipality"))
            and official_date(filed) and filed <= observed_on
            and f"{FISCAL_YEAR}-04-01" <= filed < f"{FISCAL_YEAR + 1}-04-01"
            and (not previous or filed > previous[-1]["filedOn"]) and item["prefecturalOpinion"] in OPINIONS
            and all(item["summaryUrl"] != notice["summaryUrl"] for notice in previous)
            and re.fullmatch(r"https://www\.pref\.osaka\.lg\.jp/documents/[0-9]+/[^/?#]+\.(?i:pdf)",
                             item["summaryUrl"]),
            "Unexpected new retail notice")


def check_legacy(source, before, after):
    require(SHA256.fullmatch(after["pageSha256"]) and after["pageSha256"] != before["pageSha256"],
            "Project page evidence did not change")
    observed_on = datetime.fromisoformat(after["observedAt"]).astimezone(JAPAN).date().isoformat()
    old_date, new_date = before["sourceUpdatedOn"], after["sourceUpdatedOn"]
    if source == PROGRESS:
        require(old_date is None and new_date is None, "Progress source date format changed")
        check_progress(before["facts"], after["facts"], observed_on)
    elif source == RETAIL:
        require((new_date is None and old_date is None) or (
            new_date is not None and official_date(new_date) and new_date <= observed_on
            and (old_date is None or new_date >= old_date)),
            "Retail source update date changed unexpectedly")
        check_retail(before["facts"], after["facts"], observed_on)
    else:
        raise ProjectReviewRequired("Rail opening targets require review")
    return True


def check_project(source: str, base: str, head: str) -> None:
    """Raise a constant reason unless the changes are routine for this collector."""
    require(isinstance(source, str) and source in COLLECTOR_DOMAINS, "Unknown project collector")
    require(all(isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit) for commit in (base, head)),
            "Invalid project revision")
    require(source != OSAKA_CITY_RETAIL, "Osaka City retail inspection changes require review")
    directory = f"{PUBLISHED}/{source}"
    paths = {directory: SNAPSHOT}
    try:
        common = git("merge-base", base, head).decode().strip()
        additions = append_only_changes(common, head, paths, source)
        accepted = accepted_files(base, paths)
    except (UpdateError, ValueError):
        raise ProjectReviewRequired("Project branch includes changes outside append-only observations") from None
    require(accepted and additions, "Project history has no comparable observations")
    last_path = max(accepted)
    before = snapshot(last_path, accepted[last_path])
    discovery = source not in HISTORY_SOURCES
    fields = DISCOVERY_FIELDS if discovery else HISTORY_FIELDS
    material = False
    try:
        url = urlsplit(before["url"])
        publisher_host = url.hostname
        domain = COLLECTOR_DOMAINS[source]
        require(before["source"] == source and publisher_host and url.scheme == "https" and url.netloc == publisher_host
                and not url.fragment and (publisher_host == domain or publisher_host.endswith("." + domain)),
                "Project source identity changed")
        require(discovery or all(before[key] == value for key, value in HISTORY_SOURCES[source].items()),
                "Project source identity changed")
        for path, blob in sorted(additions.items()):
            require(path > last_path, "Project observation is not newer than accepted history")
            after = snapshot(path, blob)
            require(before.keys() == after.keys() == fields, "Project schema changed")
            require(all(before[key] == after[key] for key in IDENTITY - {"observedAt"}), "Project source identity changed")
            if discovery:
                material |= check_discovery(source, before, after, publisher_host)
            else:
                material |= check_legacy(source, before, after)
            last_path, before = path, after
    except ProjectReviewRequired:
        raise
    except (KeyError, TypeError, AttributeError, IndexError, OverflowError, RecursionError, ValueError):
        raise ProjectReviewRequired("Malformed project observation") from None
    require(material, "Project observations only refresh HTTP validators")
