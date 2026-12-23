"""Temporary one-time copy into existing drafts. No tag, release or publication writes."""
import argparse
from collections import defaultdict
from hashlib import sha256
from http.client import HTTPException
import json
import os
from pathlib import Path
from tempfile import TemporaryFile
import time

import table_archive as tables
from land_sources import ROOT, check, digest, safe_file
from release_assets import GitHub, Release


FIRST = {"raw-housing-survey", "raw-census"}


def plan(root):
    targets, docs = tables.inventory(root, draft=True)
    result = defaultdict(dict)
    for source, doc in docs.items():
        for row in doc["records"]:
            target = targets[source]
            data = tables.blob(row)
            check(data.name not in result[target], "ambiguous draft attachment")
            tables.verify_file(safe_file(root, Path(row["path"])), row)
            result[target][data.name] = source, row
    files = [tables.ARCHIVE / "groups.json", *map(tables.ledger, sorted(docs))]
    files += [tables.CREDITS / (tag + ".md") for tag in sorted({t.tag for t in result})]
    review = sha256(json.dumps([(str(p), digest(safe_file(root, p))) for p in files]).encode()).hexdigest()
    return result, review


def check_tag(release):
    t = release.target
    ref = release.http.get(f"{release.repo}/git/ref/tags/{t.tag}")
    check(ref["ref"] == "refs/tags/" + t.tag and ref["object"]["type"] == "commit" and
          ref["object"]["sha"] == t.commit, "unexpected archive tag")


def check_draft(release, body):
    t = release.target
    detail = release.http.get(release.endpoint)
    check(detail["draft"] is True and detail["prerelease"] is False and detail["id"] == t.releaseId
          and detail["tag_name"] == t.tag and detail["target_commitish"] == t.commit and detail["name"] == t.title
          and detail.get("immutable") is False and detail["body"].replace("\r\n", "\n").strip() == body,
          "draft identity, terms or mutability changed")


def check_inventory(release, expected, body, *, complete):
    release.refresh()
    check_tag(release)
    check_draft(release, body)
    check(release.assets.keys() <= expected.keys() and
          (not complete or release.assets.keys() == expected.keys()), "unexpected draft inventory")
    for name, found in release.assets.items():
        source, row = expected[name]
        check(found["label"] == tables.label(source, row), "unexpected draft label")
        release.checked_asset(tables.blob(row), found["id"])


def stage_group(root, target, expected, client, *, pause=time.sleep):
    """Pin a batch, validate each receipt, refresh the full inventory before and after readback."""
    check(target.draft and 0 < len(expected) <= 200, "only a bounded draft batch can be staged")
    release = Release(target, client(target))
    body = tables.credit(root, target)
    check_inventory(release, expected, body, complete=False)
    pinned = {}
    for name, (source, row) in sorted(expected.items()):
        data, title = tables.blob(row), tables.label(source, row)
        found = release.assets.get(name)
        if found is None:
            # At most one POST per unique name. A lost response needs fresh evidence.
            with TemporaryFile() as copy:
                with safe_file(root, Path(row["path"])).open("rb") as stream:
                    data.copy(stream, copy)
                copy.seek(0)
                if pinned and len(pinned) % 20 == 0:
                    check_tag(release)
                check_draft(release, body)
                try:
                    found = client(target, data, title).post(target, data, title, copy)
                except (OSError, HTTPException, json.JSONDecodeError):
                    check_inventory(release, expected, body, complete=False)
                    found = release.assets.get(name)
                    check(found, "upload unconfirmed, inspect the draft before resuming")
                check(found["name"] == name and found["label"] == title
                      and found["size"] == data.size and found["state"] == "uploaded"
                      and found["digest"] == "sha256:" + data.sha256, "unexpected upload receipt")
            pause(1.5)
        pinned[name] = found["id"]
        if len(pinned) % 20 == 0:
            print(f"{target.tag} · {len(pinned)} / {len(expected)} staged", flush=True)
    check_inventory(release, expected, body, complete=True)
    for name, (_, row) in sorted(expected.items()):
        with TemporaryFile() as output:
            release.download(tables.blob(row), pinned[name], output)
    check_inventory(release, expected, body, complete=True)
    check(all(release.assets[k]["id"] == v for k, v in pinned.items()), "replaced draft asset")
    print(f"Verified draft {target.tag} · {len(pinned)} files · {sum(r['bytes'] for _, r in expected.values())} bytes",
          flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage")
    parser.add_argument("--batch", choices=("first", "second"))
    args = parser.parse_args()
    batches, fingerprint = plan(ROOT)
    print(f"Reviewed {sum(map(len, batches.values()))} inputs · {fingerprint}", flush=True)
    if not args.stage and not args.batch:
        return
    check(args.stage == fingerprint and args.batch and
          os.environ.get("GITHUB_REPOSITORY") == tables.LAND.repository and
          os.environ.get("GITHUB_REF") == "refs/heads/main" and
          os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch", "unapproved run")

    def client(target, data=None, label=None):
        permit = (target, data, label) if data else None
        return GitHub(token=os.environ["GH_TOKEN"], permit=permit)

    for target, items in batches.items():
        if (target.tag in FIRST) == (args.batch == "first"):
            stage_group(ROOT, target, items, client)


if __name__ == "__main__":
    main()
