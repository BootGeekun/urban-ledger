"""One-time copy of reviewed inputs. Never edits a Release, tag or existing attachment."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import time

from land_archive import ARCHIVE, LAND, grouping, read
from land_sources import ROOT, check, digest, safe_file
from osaka_city_retail import WARD_CODES
from release_assets import GitHub, Release, Target
from table_archive import CREDITS, TABLES, blob, credit, label as prior_label, ledger, validate_ledger, verify_file


SOURCES = {
    "raw-road-values": ("osaka-standard-roads", "大阪市・標準宅地", 25, True),
    "raw-station-passengers": ("station-passengers", "駅別乗降客数", 1, True),
    "raw-family": ("family-medical-aid", "こどもの医療費助成", 2, False),
    "raw-housing-market": ("residential-condo-price-index", "不動産価格指数（住宅）", 2, False),
}


def plan(root):
    config = ARCHIVE / "groups.json"
    groups, by_source = read(root, config), grouping(root)
    result, inputs = {}, [config]
    wards = {code: name for name, code in WARD_CODES.items()} | {"案内": "案内"}
    for tag, (source, title, count, draft) in SOURCES.items():
        group = groups[tag]
        target = Target(LAND.repository, LAND.repositoryId, group["releaseId"], LAND.commit, tag,
                        group["title"], draft, LAND.visibility)
        receipt_path = ARCHIVE / "tables" / (source + ".json")
        doc = read(root, receipt_path)
        check(doc["tag"] == by_source[source] == tag and doc["source"] == source
              and doc["terms"] in credit(root, target) and len(doc["records"]) == count, "unexpected proposal")
        inputs.extend([receipt_path, CREDITS / (tag + ".md")])
        files = []
        for row in doc["records"]:
            relative = Path(row["path"])
            check(relative.is_relative_to(Path("data/raw") / source) and row["assetId"] is None
                  and row["revision"] == 1 and row["sha256"] == row["sourceSha256"]
                  and row["bytes"] == row["sourceBytes"], "expected a new original")
            path = safe_file(root, relative)
            verify_file(path, row)
            category = title + ("・" + wards[row["part"]] if source == "osaka-standard-roads" else "")
            label = f"{row['period']}/{category}/{row['name']}"
            files.append((blob(row), label, path, None))
        result[target] = files
    receipt = [(str(p), digest(safe_file(root, p))) for p in inputs]
    labels = [(t.tag, b.name, label) for t, rows in result.items() for b, label, _, _ in rows]
    return result, sha256(json.dumps([receipt, labels]).encode()).hexdigest()


def previous(root, target):
    """Account for every adopted attachment in an existing public Release."""
    prior = []
    for source, tag in grouping(root).items():
        if tag == target.tag and source in TABLES:
            doc = read(root, ledger(source))
            validate_ledger(source, tag, doc)
            prior.extend((blob(r), r["assetId"], prior_label(source, r)) for r in doc["records"])
    check(bool(prior) != target.draft, "unexpected existing inventory")
    return prior


def snapshot(remote, body, rows, prior, *, complete=False):
    target = remote.target
    ref = remote.http.get(f"{remote.repo}/git/ref/tags/{target.tag}")
    check(ref["ref"] == "refs/tags/" + target.tag and ref["object"]["type"] == "commit"
          and ref["object"]["sha"] == target.commit, "archive tag changed")
    detail = remote.identity(writing=True)
    check(detail["body"].replace("\r\n", "\n").strip() == body, "incorrect credits")
    names = {data.name for data, *_ in rows}
    for data, number, title in prior:
        existing = remote.checked_asset(data, number)
        check(existing["label"] == title, "retained label changed")
        names.add(data.name)
    check(remote.assets.keys() <= names and (not complete or remote.assets.keys() == names),
          "incorrect attachment inventory")


def copy(root, target, rows, client, pause):
    remote = Release(target, client(target))
    body = credit(root, target)
    prior = previous(root, target)
    snapshot(remote, body, rows, prior)
    receipts = remote.append_batch(rows, authorize=lambda data, label: client(target, data, label),
                                   credit=body, pause=pause)
    snapshot(remote, body, rows, prior, complete=True)
    check(len(receipts) == len(rows), "incomplete copy")
    print(f"Verified {target.tag} · {len(rows)} files · {sum(b.size for b, *_ in rows)} bytes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=sorted(SOURCES))
    parser.add_argument("--review")
    args = parser.parse_args()
    batches, receipt = plan(ROOT)
    print(f"Reviewed {sum(map(len, batches.values()))} inputs · {receipt}", flush=True)
    if args.stage is None and args.review is None:
        return
    check(args.stage and args.review == receipt and os.environ.get("GITHUB_REPOSITORY") == LAND.repository
          and os.environ.get("GITHUB_REF") == "refs/heads/main"
          and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch", "unreviewed run")

    def client(target, data=None, label=None):
        permit = (target, data, label) if data else None
        return GitHub(token=os.environ["GH_TOKEN"], permit=permit)

    target = next(t for t in batches if t.tag == args.stage)
    copy(ROOT, target, batches[target], client, lambda: time.sleep(1.5))


if __name__ == "__main__":
    main()
