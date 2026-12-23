"""One-time, reviewed migration into a fixed draft. Publication is a separate operation."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path

from land_archive import ARCHIVE, DRAFT, TITLES, adopted, blob, index, label
from land_sources import ROOT, check, digest, inventory, safe_file
from release_assets import GitHub, Release


def plan(root):
    records = index(root, draft=True)
    items = inventory(root)
    check(len(records) == len(items), "unexpected number of approved editions")
    for item in items:
        row = adopted(records, item)
        path = safe_file(root, Path(item["path"]))
        check(path.stat().st_size == row["bytes"] and digest(path) == row["sha256"], "local source changed")
    files = [ARCHIVE / f"{series}.json" for series in TITLES] + [Path("docs/land-sources.md")]
    hashes = [digest(safe_file(root, f)) for f in files]
    fingerprint = sha256(json.dumps(hashes).encode()).hexdigest()
    return list(records.values()), safe_file(root, files[-1]).read_text(encoding="utf-8").strip(), fingerprint


def check_inventory(release, rows, body, *, complete):
    release.refresh()
    target = release.target
    detail = release.http.get(release.endpoint)
    check(detail.get("immutable") is False and detail["body"].replace("\r\n", "\n").strip() == body,
          "release text or mutability changed")
    ref = release.http.get(f"{release.repo}/git/ref/tags/{target.tag}")
    check(ref["ref"] == "refs/tags/" + target.tag and ref["object"]["type"] == "commit"
          and ref["object"]["sha"] == target.commit, "release tag changed")
    expected = {blob(row).name: row for row in rows}
    check(len(expected) == len(rows) and set(release.assets) <= expected.keys(), "unapproved asset")
    if complete:
        check(release.assets.keys() == expected.keys(), "incomplete draft")
    for name, found in release.assets.items():
        row = expected[name]
        check(found["label"] == label(row), "unexpected display label")
        release.checked_asset(blob(row), found["id"])


def stage(root, approved, client):
    rows, body, fingerprint = plan(root)
    check(approved == fingerprint, "review digest changed")
    release = Release(DRAFT, client())
    check_inventory(release, rows, body, complete=False)
    stored = []
    for row in rows:
        data, title = blob(row), label(row)
        known = release.assets.get(data.name)
        release.http = client(data, title)
        number, result = release.append(data, title, root / row["path"], pinned_id=known and known["id"])
        stored.append((data, number))
        print(title, result, number, flush=True)
    check_inventory(release, rows, body, complete=True)
    for data, number in stored:
        release.checked_asset(data, number)
    return len(stored)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", metavar="REVIEW_SHA256")
    args = parser.parse_args()
    if not args.stage:
        rows, _, fingerprint = plan(ROOT)
        print(f"{len(rows)} archives, {sum(r['bytes'] for r in rows)} bytes, review {fingerprint}")
        return
    check(os.environ.get("GITHUB_REPOSITORY") == DRAFT.repository
          and os.environ.get("GITHUB_REF") == "refs/heads/main", "trusted main only")

    def client(data=None, title=None):
        return GitHub(token=os.environ["GH_TOKEN"], permit=(DRAFT, data, title) if data else None)

    count = stage(ROOT, args.stage, client)
    print(f"Verified {count} draft attachments. Nothing published.")


if __name__ == "__main__":
    main()
