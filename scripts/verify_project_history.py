"""Verify retained project history and its Osaka register originals offline."""

import argparse
from datetime import date, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import unicodedata
from urllib.parse import urlsplit

import osaka_city_retail
from collect_development_discovery import OSAKA_LICENSE, SOURCES as DISCOVERY_SOURCES
from collect_project_history import DATE_TEXT, SOURCES as HISTORY_SOURCES
from discovery_fetch import MAX_PDF_BYTES as MAX_FINGERPRINT_BYTES, PDF_HEADER, validators
from discovery_osaka import PLANNING
from osaka_retail_notices import FISCAL_YEAR, OPINIONS, SOURCE_ID as RETAIL
from project_history_review import MAX_PDF_BYTES, ORIGINALS, PUBLISHED, SNAPSHOT, validate_inspection
from project_history_index import verify_indexes
from project_period_evidence import check_citations, registry
from project_period_holds import check_hold
from project_periods import REASON as PERIOD_ERROR, reversed_periods
from project_sources import PROJECT_SOURCES, verify_collector_urls


ROOT = Path(__file__).resolve().parents[1]
SOURCES = DISCOVERY_SOURCES | HISTORY_SOURCES
DIGEST = re.compile(r"[0-9a-f]{64}")
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
OSAKA_REGISTER_PDF = re.compile(r"/toshikeikaku/cmsfiles/contents/0000444/444122/[\w.-]+\.pdf")
OPENING_TARGET = re.compile(rf"(?:{DATE_TEXT}(?:\s*\({DATE_TEXT}\))?|未定)")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def observation_time(value):
    require(isinstance(value, str) and STAMP.fullmatch(value), "invalid observation timestamp")
    return datetime.fromisoformat(value)


def iso_date(value):
    parsed = date.fromisoformat(value)
    require(parsed.isoformat() == value, "invalid ISO date")
    return parsed


def text(value):
    return isinstance(value, str) and bool(value.strip())


def digest(value):
    require(isinstance(value, str) and DIGEST.fullmatch(value), "invalid SHA-256 digest")
    return value


def https(url):
    parts = urlsplit(url)
    require(parts.scheme == "https" and parts.hostname and parts.netloc == parts.hostname and not parts.fragment,
            "invalid HTTPS source URL")
    return parts


def verify_identity(source, data):
    require(data["source"] == source and text(data["project"]) and text(data["publisher"]), "invalid source identity")
    https(data["url"])
    areas = data["areaCodes"]
    require(isinstance(areas, list) and all(isinstance(area, str) and re.fullmatch(r"[0-9]{5}", area) for area in areas)
            and len(areas) == len(set(areas)), "invalid source area codes")


def verify_facts(source, data):
    digest(data["pageSha256"])
    updated = data["sourceUpdatedOn"]
    if updated is not None or source in {"osaka-naniwasuji", "tokyo-yurakucho"}:
        iso_date(updated)
    facts = data["facts"]
    if source == osaka_city_retail.SOURCE_ID:
        osaka_city_retail.validate_record(data)
    elif source == RETAIL:
        require(facts["fiscalYear"] == FISCAL_YEAR and isinstance(facts["notices"], list), "invalid retail notices")
        for notice in facts["notices"]:
            filed = iso_date(notice["filedOn"])
            url = https(notice["summaryUrl"])
            require(text(notice["storeName"]) and text(notice["municipality"]) and notice["prefecturalOpinion"] in OPINIONS
                    and date(FISCAL_YEAR, 4, 1) <= filed < date(FISCAL_YEAR + 1, 4, 1)
                    and url.hostname == "www.pref.osaka.lg.jp" and not url.query
                    and re.fullmatch(r"/documents/[0-9]+/[^/]+\.pdf", url.path, re.I), "invalid retail notice")
    elif source == "tokyo-yurakucho-progress":
        reports = facts["listedReports"]
        require(isinstance(reports, list) and reports, "no progress reports")
        months = []
        for report in reports:
            month = report["asOfMonth"]
            iso_date(f"{month}-01")
            months.append(month)
            url = https(report["url"])
            require(url.hostname == "www.tokyometro-newline.jp" and not url.query and re.fullmatch(
                rf"/yurakucho/pdf/progress/{month.replace('-', '/')}(?:[_-][A-Za-z0-9_-]+)?\.pdf", url.path),
                "invalid progress report URL")
        require(months == sorted(set(months)), "duplicate or unordered progress report month")
    else:
        target = facts["openingTarget"]
        require(text(target) and OPENING_TARGET.fullmatch(unicodedata.normalize("NFKC", target)),
                "invalid opening target")


def verify_discovery(data, observed, baseline, previous):
    require(type(data["schemaVersion"]) is int and data["schemaVersion"] == 1, "invalid discovery schema")
    require(observation_time(data["baselineObservedAt"]) == baseline, "discovery baseline changed")
    require(isinstance(data["projects"], list), "invalid projects list")
    require(not reversed_periods(data), PERIOD_ERROR)
    current = {}
    for row in data["projects"]:
        key = row["id"]
        require(text(key) and key == key.strip() and key not in current, "invalid or duplicate project ID")
        require(text(row["title"]) and isinstance(row["listed"], bool), f"invalid project {key}")
        first = observation_time(row["firstObservedAt"])
        prior = previous.get(key, {})
        check_hold(data["source"], row, prior, data["observedAt"])
        check_citations(data["source"], row, data["observedAt"], prior)
        expected = observation_time(prior["firstObservedAt"]) if prior else observed
        require(first == expected, f"invalid first observation for project {key}")
        if "detail" in row:
            detail = row["detail"]
            require(first <= observation_time(detail["factsObservedAt"]) <= observed
                    and isinstance(detail["facts"], dict) and detail["facts"], f"invalid detail for project {key}")
            https(detail["url"])
        current[key] = row
    require(previous.keys() <= current.keys(), "discovery projects disappeared from history")
    for url, proof in data["pdfFingerprints"].items():
        https(url)
        digest(proof["sha256"])
        require(type(proof["bytes"]) is int and 0 < proof["bytes"] <= MAX_FINGERPRINT_BYTES,
                "invalid PDF fingerprint size")
        stored = {key: proof[key] for key in ("etag", "lastModified") if key in proof}
        require(stored == validators(proof.get("etag"), proof.get("lastModified")), "invalid PDF HTTP validators")
    return current


def verify_originals(source, originals, proofs):
    require(isinstance(originals, list) and len(originals) == (2 if source == PLANNING else 0),
            "expected both Osaka register originals and no other archived PDFs")
    urls, paths = set(), set()
    for row in originals:
        url = https(row["url"])
        require(url.hostname == "www.city.osaka.lg.jp" and not url.query and OSAKA_REGISTER_PDF.fullmatch(url.path)
                and row["url"] not in urls and row["publisher"] == "大阪市" and row["reuseTerms"] == OSAKA_LICENSE,
                "unapproved Osaka register original")
        urls.add(row["url"])
        checksum = digest(row["sha256"])
        path = f"{ORIGINALS}/{PLANNING}/{checksum}.pdf"
        require(type(row["bytes"]) is int and row["path"] == path and path not in paths
                and proofs.get(path) == (checksum, row["bytes"]),
                "Osaka register original path, size, or digest differs")
        paths.add(path)
        yield path


def read_proofs(root):
    originals = root / ORIGINALS
    directory = originals / PLANNING
    require(not originals.is_symlink() and not directory.is_symlink() and directory.is_dir()
            and list(originals.iterdir()) == [directory], "invalid Osaka originals directory")
    proofs = {}
    for path in directory.iterdir():
        require(not path.is_symlink() and path.is_file() and path.stat().st_size <= MAX_PDF_BYTES,
                f"invalid archived PDF {path.name}")
        body = path.read_bytes()
        require(body.startswith(PDF_HEADER), f"invalid archived PDF {path.name}")
        proofs[path.relative_to(root).as_posix()] = (sha256(body).hexdigest(), len(body))
    return proofs


def verify_base(root, base, snapshots, latest_identity):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, env={
            **os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1",
        })

    commit = git("rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}").decode().strip()
    changes = git("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "--diff-filter=DMRTUXB",
                  "-z", commit, "--", PUBLISHED, ORIGINALS)
    if changes:
        path = os.fsdecode(changes.split(b"\0", 1)[0])
        raise ValueError(f"retained history file was modified or deleted: {path}")
    tree = git("ls-tree", "-rz", "--name-only", commit, "--", PUBLISHED)
    prior = {os.fsdecode(path) for path in tree.split(b"\0") if path}
    latest = {}
    for path in sorted(prior):
        source, _, name = path.removeprefix(f"{PUBLISHED}/").partition("/")
        if source in SOURCES and SNAPSHOT.fullmatch(name):
            latest[source] = name
    for path in snapshots - prior:
        source, name = path.removeprefix(f"{PUBLISHED}/").split("/")
        require(name > latest.get(source, ""), f"backdated project history observation: {path}")
        # Only a PR's new latest observation can be tied to the current collector configuration.
        if path in latest_identity:
            require(latest_identity[path], f"new latest observation does not match its collector: {path}")


def verify(root=ROOT, base=None):
    verify_collector_urls(SOURCES)
    registry()  # Check registered publications even before their first use.
    history = root / PUBLISHED
    require(not history.is_symlink() and {path.name for path in history.iterdir()} == SOURCES.keys(),
            "project history source directories differ from the collector roster")
    proofs = read_proofs(root)
    referenced = set()
    snapshots = set()
    latest_identity = {}
    for source, identity in SOURCES.items():
        directory = history / source
        require(directory.is_dir() and not directory.is_symlink(), f"invalid source directory {source}")
        paths = sorted(directory.iterdir())
        require(paths, f"no observations for {source}")
        baseline = None
        previous = {}
        for path in paths:
            try:
                require(not path.is_symlink() and path.is_file() and SNAPSHOT.fullmatch(path.name), "invalid observation file")
                content = path.read_bytes()
                validate_inspection(source, content, path.name)
                data = json.loads(content)
                verify_identity(source, data)
                stamp = data["observedAt"]
                observed = observation_time(stamp)
                require(stamp.replace(":", "-") + ".json" == path.name, "filename differs from observedAt")
                if source in DISCOVERY_SOURCES:
                    baseline = baseline or observed
                    previous = verify_discovery(data, observed, baseline, previous)
                    referenced.update(verify_originals(source, data["originals"], proofs))
                else:
                    verify_facts(source, data)
                    if source == osaka_city_retail.SOURCE_ID:
                        if previous:
                            require(data["sourceUpdatedOn"] >= previous["sourceUpdatedOn"]
                                    and (data["facts"] != previous["facts"]
                                         or data["sourceUpdatedOn"] > previous["sourceUpdatedOn"])
                                    and data["workbook"]["sha256"] != previous["workbook"]["sha256"],
                                    "older or unchanged Osaka City retail list")
                        previous = data
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                raise ValueError(f"{source}/{path.name}: {error}") from error
            relative_path = path.relative_to(root).as_posix()
            snapshots.add(relative_path)
            if base is not None and path == paths[-1]:
                latest_identity[relative_path] = all(data.get(key) == value for key, value in identity.items())
    require(referenced == proofs.keys(), "unreferenced original PDF in the archive")
    if base is not None:
        verify_base(root, base, snapshots, latest_identity)
    return len(snapshots)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="Git revision whose retained history must remain append-only")
    args = parser.parse_args()
    try:
        count = verify(base=args.base)
        verify_indexes(ROOT)
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    print(f"Verified {count} project observations across {len(PROJECT_SOURCES)} sources and {len(SOURCES)} collectors")


if __name__ == "__main__":
    main()
