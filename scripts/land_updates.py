"""Recheck official bytes without credentials, then append them in the trusted publisher."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import land_archive as archive
from land_sources import ROOT, SERIES, check, digest, manifests, safe_file
from release_assets import GitHub, MAX_ASSETS, Release
from source_update_errors import ManualReview, RetrySource, archive_transport, fail


def changes(root, series, proposed):
    """Compare only known manifest fields. Never accept an asset ID or a URL override from the patch."""
    stored = archive.index(root)
    before = {row["date"]: row for row in manifests(root) if row["series"] == series}
    after = {row["date"]: row for row in proposed if row["series"] == series}
    latest = int(max(before)[:4])
    next_date = f"{latest+1}-" + ("01-01" if series == "L01" else "07-01")
    check(before.keys() <= after.keys() <= before.keys() | {next_date}, "missing or unexpected edition")
    result = []
    for period, item in sorted(after.items()):
        old = before.get(period)
        if old:
            archive.adopted(stored, old)
        if old == item:
            continue
        if old:
            check(item["sha256"] != old["sha256"] and item["official"] == old["official"],
                  "land metadata does not match the stored ZIP")
        # A receipt may exist for a year that was stored but never adopted.
        archive.reject_reversion(root, series, int(period[:4]), item["sha256"])
        previous = [r for r in stored.values() if r["series"] == series and r["date"] == period]
        record = {k: v for k, v in item.items() if k != "candidateName"}
        result.append(dict(record, revision=1 + len(previous)))
    return result, int(max(after)[:4])


def candidates(root, source, tree, git):
    proposed = manifests(root, reader=lambda path: git("show", f"{tree}:{path}"))
    return changes(root, SERIES[source], proposed)


def fetch_official(item, path):
    # Reuse the bounded, no-redirect national ZIP reader for both series.
    from prepare_land_prices_update import download
    download(dict(source_url=item["official"], size_bytes=item["bytes"], last_modified=None, etag=None), path)


def verify(root, source, base, patch, folder, *, fetch=fetch_official, terms=None):
    """Run with no publishing token. The review artifact supplies no executable code or ZIPs."""
    from land_redistribution import check_terms
    from source_update_pr import git, patch_tree, sha
    check(sha(git("rev-parse", "HEAD")) == base, "wrong review base")
    tree, _ = patch_tree(source, base, patch)
    rows, year = candidates(root, source, tree, git)
    folder.mkdir(mode=0o700)
    for row in rows:
        catalog, license_url = (terms or check_terms)(row, year)
        data = archive.blob(row)
        path = folder / data.name
        fetch(row, path)
        if path.stat().st_size != data.size or digest(path) != data.sha256:
            raise RetrySource("official land ZIP changed after preparation")
        now = datetime.now(timezone.utc)
        day = now.astimezone(archive.JST).date().isoformat()
        row.update(catalog=catalog, license=license_url, verifiedAt=now.isoformat(),
                   reviewedOn=day, retrievedOn=day, publisherNotice=None, assetId=None)
        archive.validate(row)
    (folder / "verified.json").write_text(json.dumps(dict(tree=tree, records=rows)), encoding="utf-8")
    print(f"Checked {len(rows)} changed official ZIPs for {source}.")


def append(root, series, desired, tree, folder, client):
    """Append only the separately verified copies. Every retry reads the Release first."""
    checked = archive.read(folder, Path("verified.json"))
    rows = checked["records"]
    check(checked["tree"] == tree and len(desired) == len(rows), "verified land tree changed")
    if not rows:
        return None
    for row, expected in zip(rows, desired, strict=True):
        check(row["assetId"] is None and row["series"] == series and
              all(row[k] == v for k, v in expected.items()), "unexpected verified edition")
        archive.validate(row)
        data = archive.blob(row)
        path = safe_file(folder, Path(data.name))
        check(path.stat().st_size == data.size and digest(path) == data.sha256, "verified land ZIP changed")
    doc = archive.read(root, archive.ARCHIVE / f"{series}.json")
    remote = Release(archive.LAND, client())
    detail = remote.http.get(remote.endpoint)
    credit = safe_file(root, Path("docs/land-sources.md")).read_text(encoding="utf-8").strip()
    check(detail["body"].replace("\r\n", "\n").strip() == credit, "release attribution changed")
    known = set()
    for row in doc["records"]:
        data = archive.blob(row)
        remote.checked_asset(data, row["assetId"])
        known.add(data.name)
    labels = {archive.label(row): archive.blob(row).name for row in rows}
    new_names = set(labels.values()) - remote.assets.keys()
    if len(remote.assets) + len(new_names) > MAX_ASSETS:
        raise ManualReview("Insufficient Release capacity for the complete proposal")
    periods = {title.split("|", 1)[0] for title in labels}
    for name, asset in remote.assets.items():
        title = asset.get("label") or ""
        if name not in known and title.split("|", 1)[0] in periods and labels.get(title) != name:
            raise ManualReview(f"{title}: a different land proposal is still unresolved. "
                               "Verify its receipt before assigning the next revision.")
    for row in rows:
        data, title = archive.blob(row), archive.label(row)
        remote.http = client(data, title)
        number, outcome = remote.append(data, title, folder / data.name)
        row["assetId"] = number
        print(title, outcome, number, flush=True)
    remote.confirm((archive.blob(row), row["assetId"]) for row in rows)
    doc["records"].extend(rows)
    return doc


def finalize(source, tree, git, sha):
    """Create the receipt in a private Git index. Do not modify the reusable patch."""
    check(os.environ.get("GITHUB_REPOSITORY") == archive.LAND.repository
          and os.environ.get("GITHUB_REF") == "refs/heads/main", "land storage requires trusted main")
    series = SERIES[source]
    wanted, _ = candidates(ROOT, source, tree, git)

    def client(data=None, title=None):
        permission = (archive.LAND, data, title) if data else None
        return GitHub(token=os.environ["GH_TOKEN"], permit=permission)

    folder = Path(os.environ["RUNNER_TEMP"]) / "verified-land"
    with archive_transport():
        doc = append(ROOT, series, wanted, tree, folder, client)
    if not doc:
        return tree
    path = archive.ARCHIVE / f"{series}.json"
    content = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode()
    with TemporaryDirectory() as temp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(temp) / "index")}
        git("read-tree", tree, env=env)
        oid = sha(git("hash-object", "-w", "--stdin", input=content, env=env))
        git("update-index", "--cacheinfo", "100644", oid, str(path), env=env)
        return sha(git("write-tree", env=env))


if __name__ == "__main__":
    from source_update_pr import UpdateError
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=SERIES, required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--patch", type=Path, required=True)
    args = parser.parse_args()
    try:
        check(not os.environ.get("GH_TOKEN"), "disable publisher credentials before checking official sources")
        verify(ROOT, args.source, args.base, args.patch, Path(os.environ["RUNNER_TEMP"]) / "verified-land")
    except (KeyError, TypeError, OSError, ValueError, UpdateError) as error:
        fail(parser, error)
