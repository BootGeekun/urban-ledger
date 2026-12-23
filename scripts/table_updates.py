"""Convert the temporary workbook patch into a verified, append-only Release receipt."""
from __future__ import annotations

import argparse
from datetime import date
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from land_sources import ROOT, check, safe_file, unique
from release_assets import GitHub, MAX_ASSETS, Release
from source_update_errors import ManualReview, RetrySource, archive_transport, fail, validate_source
import table_archive as archive
from table_proposal import RESIDENTS, authorizations, changes, reader, verify_files
from table_sources import adapter, manifest_paths


def verify_listing(source, observed, listing):
    if source == "housing-starts":
        # Midnight and a reused patch can put the two checks on different days, in either order.
        for record in (observed, listing):
            day = record.get("observedOn")
            check(isinstance(day, str), "missing housing observation date")
            parsed = date.fromisoformat(day)
            check(day == parsed.isoformat() and parsed <= date.today(), "invalid housing observation date")
        observed = observed | {"observedOn": listing["observedOn"]}
    check(json.dumps(observed, sort_keys=True) == json.dumps(listing, sort_keys=True),
          "listing observation differs from discovery")


def verify(root, source, base, patch, folder, plan, revision, **kwargs):
    from source_update_pr import git, patch_tree, sha

    check(sha(git("rev-parse", "HEAD")) == base, "unexpected table patch base")
    check(plan["changed"] is True and plan["revision"] == revision, "unexpected table plan")
    tree, paths = patch_tree(source, base, patch)
    with validate_source(IndexError, AttributeError):
        rows, _ = changes(root, source, tree, paths, git)
        if module := adapter(source):
            count = module.verify_official(root, tree, paths, git, plan, rows)
            verify_files(source, rows, [], tree, git, folder, **kwargs)
            print(f"Verified {len(rows)} new originals for {source}, including {count} official rechecks.")
            return count
        path = manifest_paths(source)[-1]
        manifest = reader(tree, git)(path)
        reread = authorizations(source, plan, manifest, rows, before=archive.read(root, path))
        if source in RESIDENTS | {"housing-starts"}:
            observed = reader(tree, git)(path.with_name("listing-observation.json"))
            verify_listing(source, observed, plan["observation"])
        verify_files(source, rows, reread, tree, git, folder, **kwargs)
    print(f"Verified {len(rows)} new table(s) for {source}, including {len(reread)} official rechecks.")
    return len(reread)


def check_credit(remote, body):
    detail = remote.http.get(remote.endpoint)
    check(detail["body"].replace("\r\n", "\n").strip() == body and detail.get("immutable") is False,
          "Release attribution or landing page changed")


def append(root, source, desired, tree, folder, client):
    """Check the whole proposal before the first POST. A retry reuses complete uploads."""
    checked = archive.read(folder, Path("verified.json"))
    check(checked["tree"] == tree and checked["source"] == source and
          json.dumps(checked["records"], sort_keys=True, allow_nan=False) ==
          json.dumps(desired, sort_keys=True, allow_nan=False), "verified table proposal changed")
    if not desired:
        return None
    verified_at = checked.get("verifiedAt")
    archive.check_verified_at(verified_at)
    targets, docs = archive.inventory(root)
    target, doc = targets[source], docs[source]
    body = archive.credit(root, target)
    check(doc["terms"] in body, "missing reuse terms")
    for row in desired:
        archive.verify_file(safe_file(folder, Path(archive.blob(row).name)), row)
    remote = Release(target, client(target))
    check_credit(remote, body)
    stored = {}
    for owner, history in docs.items():
        if targets[owner] != target:
            continue
        for row in history["records"]:
            data = archive.blob(row)
            remote.checked_asset(data, row["assetId"])
            stored[data.name] = row["assetId"]

    labels = {}
    for row in desired:
        name = archive.blob(row).name
        title = archive.label(source, row)
        if labels.setdefault(title, name) != name:
            raise ManualReview("two new originals have the same display label")
    if len(remote.assets) + len(set(labels.values()) - remote.assets.keys()) > MAX_ASSETS:
        raise ManualReview("not enough Release capacity for the entire table update")
    periods = {label.rsplit("/", 1)[0] for label in labels}
    for name, asset in remote.assets.items():
        title = asset.get("label")
        if title in labels and name != labels[title]:
            raise ManualReview("a different original already has this revision label")
        if name not in stored and labels.get(title) != name and (
                name in labels.values() or (title or "").rsplit("/", 1)[0] in periods):
            # The publisher may rename a replacement file. Do not create two |r2 proposals.
            raise ManualReview("verify the unresolved table receipt for this period before uploading")

    # One public file can serve several references. Its first human-readable label survives.
    uploads = {}
    for row in desired:
        data = archive.blob(row)
        if data.name not in stored:
            uploads.setdefault(data.name, (data, archive.label(source, row), folder / data.name, None))
    posted = remote.append_batch(
        uploads.values(), authorize=lambda data, title: client(target, data, title),
        credit=body, pause=lambda: time.sleep(1.5),
    )
    receipts = []
    for row in desired:
        name = archive.blob(row).name
        number, result = posted[name] if name in posted else (stored[name], "reused")
        receipts.append(row | {"assetId": number, "verifiedAt": verified_at})
        print(source, row["period"], result, number, flush=True)
    for row in receipts:
        remote.checked_asset(archive.blob(row), row["assetId"])
    check_credit(remote, body)
    updated = doc | {"records": doc["records"] + receipts}
    archive.validate_ledger(source, target.tag, updated)
    return updated


def receipt_tree(source, tree, originals, doc, git, sha):
    """Do not commit the intermediate tree. No original may be reachable from the new commit."""
    with TemporaryDirectory() as temp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(temp) / "index")}
        git("read-tree", tree, env=env)
        if originals:
            git("update-index", "--force-remove", "--", *originals, env=env)
        if doc:
            payload = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode()
            oid = sha(git("hash-object", "-w", "--stdin", input=payload, env=env))
            git("update-index", "--cacheinfo", "100644", oid, str(archive.ledger(source)), env=env)
        return sha(git("write-tree", env=env))


def finalize(source, tree, paths, git, sha):
    check(os.environ.get("GITHUB_REPOSITORY") == archive.LAND.repository
          and os.environ.get("GITHUB_REF") == "refs/heads/main", "table storage requires trusted main")
    rows, originals = changes(ROOT, source, tree, paths, git)

    def client(target, data=None, title=None):
        permit = (target, data, title) if data else None
        return GitHub(token=os.environ["GH_TOKEN"], permit=permit)

    folder = Path(os.environ["RUNNER_TEMP"]) / "verified-tables"
    with archive_transport():
        doc = append(ROOT, source, rows, tree, folder, client)
    return receipt_tree(source, tree, originals, doc, git, sha)


if __name__ == "__main__":
    from source_update_pr import TABLE_UPDATES, UpdateError

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=sorted(TABLE_UPDATES), required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--patch", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    args = parser.parse_args()
    try:
        check(not os.environ.get("GH_TOKEN") and not os.environ.get("GITHUB_TOKEN"),
              "disable publisher credentials before checking official sources")
        count = verify(ROOT, args.source, args.base, args.patch, Path(os.environ["RUNNER_TEMP"]) / "verified-tables",
                       json.loads(args.plan.read_bytes(), object_pairs_hook=unique), args.revision)
        if count and os.environ.get("GITHUB_OUTPUT"):
            with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
                print("reread=true", file=output)
    except (KeyError, TypeError, OSError, ValueError, UpdateError, RetrySource) as exc:
        fail(parser, exc)
