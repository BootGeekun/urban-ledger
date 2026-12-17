"""Prepare a private queue from the adopted MLIT certification register."""

import argparse
from collections import Counter, defaultdict
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit

from project_history_index import DIGEST, PUBLISHED, accepted_observations, index_path

from .inputs import Ledger, regions
from .projects import ROOT, private_location, write_private


SOURCE = "mlit-urban-certifications"
INDEX_URL = "https://www.mlit.go.jp/toshi/crd_machi_tk_000016.html"
REGISTRY = "resident-registry"
PREFECTURE_CODE = re.compile(r"(?:0[1-9]|[1-3][0-9]|4[0-7])000")
LOCATION = re.compile(r"([^()]+?)(?:\s*\([^()]+\))?")
CATEGORIES = ("initial_inventory", "newly_listed", "changed_listing", "possible_withdrawal", "relisted", "unchanged_listing")
FIELDS = ("title", "region", "certifiedOn", "changedOn", "sourceLinks")


def _strict_json(body):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate field in adopted project JSON")
        return result

    def invalid_constant(value):
        raise ValueError(f"Invalid JSON constant in adopted project data: {value}")

    return json.loads(body, object_pairs_hook=unique, parse_constant=invalid_constant)


def _read_file(root, relative):
    path = root / relative
    if any(part.is_symlink() for part in (path, *path.parents) if part.is_relative_to(root)) or not path.is_file():
        raise ValueError(f"Invalid adopted project file: {relative}")
    return path.read_bytes()


def _date(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Invalid certification date")
    return value


def _official_url(value):
    if not isinstance(value, str) or re.search(r"[\s\x00-\x1f]", value):
        raise ValueError("Invalid MLIT document URL")
    url = urlsplit(value)
    if (url.scheme != "https" or url.netloc not in {"www.mlit.go.jp", "mlit.go.jp"}
            or not url.path.startswith("/") or url.query or url.fragment):
        raise ValueError("Invalid MLIT document URL")
    return value


def _snapshot(root, ref, stamps):
    observed = ref["observedAt"]
    path = Path(PUBLISHED) / SOURCE / (observed.replace(":", "-") + ".json")
    body = _read_file(root, path)
    if sha256(body).hexdigest() != ref["sha256"]:
        raise ValueError(f"Adopted observation checksum mismatch: {observed}")
    data = _strict_json(body)
    if (not isinstance(data, dict) or type(data.get("schemaVersion")) is not int or data["schemaVersion"] != 1
            or data.get("source") != SOURCE or data.get("url") != INDEX_URL or data.get("publisher") != "国土交通省"
            or data.get("project") != "認定民間都市再生事業計画一覧"
            or data.get("observedAt") != observed or data.get("baselineObservedAt") != stamps[0]
            or data.get("areaCodes") != [] or not isinstance(data.get("projects"), list) or not data["projects"]
            or not isinstance(data.get("pdfFingerprints"), dict)):
        raise ValueError(f"Invalid adopted MLIT observation: {observed}")

    fingerprints = {}
    for url, proof in data["pdfFingerprints"].items():
        _official_url(url)
        digest = proof.get("sha256") if isinstance(proof, dict) else None
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise ValueError("Invalid MLIT document fingerprint")
        fingerprints[url] = digest

    records = {}
    for row in data["projects"]:
        if not isinstance(row, dict):
            raise ValueError("Invalid MLIT certification row")
        number = row.get("id")
        first_seen = row.get("firstObservedAt")
        if (not isinstance(number, str) or not re.fullmatch(r"[1-9][0-9]{0,11}", number) or number in records
                or type(row.get("listed")) is not bool or first_seen not in stamps or first_seen > observed
                or row.get("url") != INDEX_URL or any(not isinstance(row.get(key), str) or not row[key].strip()
                                                       for key in ("title", "region"))):
            raise ValueError(f"Invalid or duplicate MLIT certification: {number!r}")
        certified = _date(row.get("certifiedOn"))
        changes = row.get("changedOn")
        if (not isinstance(changes, list) or any(_date(value) < certified for value in changes)
                or changes != sorted(set(changes))):
            raise ValueError(f"Invalid MLIT certification change dates: {number}")
        codes = row.get("areaCodes", [])
        if (not isinstance(codes, list) or any(not isinstance(code, str) or not PREFECTURE_CODE.fullmatch(code) for code in codes)
                or len(set(codes)) != len(codes)):
            raise ValueError(f"Invalid MLIT prefecture hints: {number}")
        links = row.get("sourceLinks", [])
        if not isinstance(links, list) or len({_official_url(link) for link in links}) != len(links):
            raise ValueError(f"Invalid MLIT primary sources: {number}")
        records[number] = {**row, "sourceLinks": links, "areaCodes": codes}
    return records, fingerprints


def _location_key(value):
    return unicodedata.normalize("NFKC", value).strip()


def _area_candidate(record, locations):
    # Only the municipality field preceding the final designated-zone label is
    # compared with the catalog. A name inside the label supplies no location.
    match = LOCATION.fullmatch(_location_key(record["region"]))
    areas = locations.get(match[1].strip(), ()) if match else ()
    if len(areas) != 1:
        return None
    area = areas[0]
    prefecture_code = area["areaCode"][:2] + "000"
    if record["areaCodes"] and prefecture_code not in record["areaCodes"]:
        return None
    return {key: area[key] for key in ("areaCode", "areaName", "prefectureName", "geographyType")}


def _classification(current, previous, has_prior, fingerprints, prior_fingerprints):
    if not has_prior:
        return "initial_inventory", []
    if not current or not current["listed"]:
        return "possible_withdrawal", []
    if not previous:
        return "newly_listed", []
    if not previous["listed"]:
        return "relisted", []
    changed = [key for key in FIELDS if current[key] != previous[key]]
    if any(url in prior_fingerprints and url in fingerprints and prior_fingerprints[url] != fingerprints[url]
           for url in current["sourceLinks"]):
        changed.append("primaryDocumentSha256")
    return ("changed_listing" if changed else "unchanged_listing"), changed


def collect_candidates(root=ROOT):
    """Read the two indexed observations and match explicit current city/ward names."""
    root = Path(root).absolute()
    index = _read_file(root, index_path(SOURCE))
    _strict_json(index)
    observations = accepted_observations(SOURCE, index)
    stamps = [ref["observedAt"] for ref in observations]
    current, fingerprints = _snapshot(root, observations[-1], stamps)
    previous, prior_fingerprints = _snapshot(root, observations[-2], stamps) if len(observations) > 1 else ({}, {})

    ledger = Ledger(root / "data/published")
    registry = ledger.manifest(REGISTRY)
    locations = defaultdict(list)
    for area in regions(ledger).values():
        locations[_location_key(area["prefectureName"] + area["areaName"])].append(area)

    candidates = []
    for number in sorted(current.keys() | previous.keys(), key=int):
        now, before = current.get(number), previous.get(number)
        if now and now["firstObservedAt"] != (before["firstObservedAt"] if before else stamps[-1]) and len(stamps) > 1:
            raise ValueError(f"MLIT first-seen date disagrees with preceding observation: {number}")
        if not any(record and record["listed"] for record in (now, before)):
            continue
        category, changed = _classification(now, before, len(stamps) > 1, fingerprints, prior_fingerprints)
        row = now or before
        candidates.append({
            "certificationNumber": number, "title": row["title"], "locationAsPublished": row["region"],
            "certifiedOn": row["certifiedOn"], "changedOn": row["changedOn"], "primaryUrls": row["sourceLinks"],
            "firstObservedAt": row["firstObservedAt"], "listedInLatest": now["listed"] if now else None,
            "status": category, "changedFields": changed, "areaCandidate": _area_candidate(row, locations),
        })

    covered = {area["areaCode"]: area for item in candidates if (area := item["areaCandidate"]) is not None}
    counts = Counter(item["status"] for item in candidates)
    matched = sum(item["areaCandidate"] is not None for item in candidates)
    return {
        "schemaVersion": 1, "visibility": "private_review", "kind": "editorial_project_candidates",
        "source": {"collector": SOURCE, "url": INDEX_URL, "indexSha256": sha256(index).hexdigest(),
                   "latest": observations[-1], "previous": observations[-2] if len(observations) > 1 else None},
        "registry": {"version": registry["version"], "catalogSha256": registry["catalog"]["sha256"],
                     "latestYear": max(registry["years"])},
        "summary": {
            "latestListedCount": sum(row["listed"] for row in current.values()), "candidateCount": len(candidates),
            "byStatus": {key: counts[key] for key in CATEGORIES}, "exactAreaMatchCount": matched,
            "unmatchedAreaCount": len(candidates) - matched, "matchedAreaCount": len(covered),
            "newDocumentFingerprints": len(fingerprints.keys() - prior_fingerprints.keys()) if len(stamps) > 1 else None,
            "matchedPrefectures": sorted({area["prefectureName"] for area in covered.values()}),
            "matchedAreas": [covered[code] for code in sorted(covered)],
        },
        "notes": [
            "編集候補の一覧です。初回一覧や新規掲載は観測上の区分で、認定日や着工日とは区別します。掲載が外れた場合は原典で理由を確認します。",
            "所在欄の市区名を現行住基目録と照合し、候補を記録します。括弧内の地域名や都道府県コードから市区を推定しません。",
            "既存リンクの資料ハッシュを今回初めて収録した場合は、変更と数えません。",
            "候補は認定番号・事業名・対象区域・事業主体・一次資料で確認し、別案件を分けたうえで非公開レポートの入力と照合に進みます。",
            "次の収集対象を加える際は、採用済みの索引と最新・直前観測を検証し、収集元固有の安定した識別子・所在欄・公表日の意味を定義します。",
        ],
        "candidates": candidates,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, required=True, help="Private JSON output outside any repository or deployment directory")
    args = parser.parse_args(argv)
    try:
        private_location(args.out, args.ledger)
        if args.out.suffix != ".json":
            raise ValueError("Candidate output must be a JSON file")
        result = collect_candidates(args.ledger)
        args.out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        write_private(args.out, json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    print(f"Prepared {result['summary']['candidateCount']} private editorial candidates")


if __name__ == "__main__":
    main()
