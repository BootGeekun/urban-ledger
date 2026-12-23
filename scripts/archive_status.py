"""Compare all nine public inventories with the receipts in a trusted checkout. Metadata GETs only."""
import argparse
from collections import defaultdict
import os
from pathlib import Path

import land_archive as land
from land_sources import ROOT, check, safe_file
from release_assets import GitHub, MAX_ASSETS, Release
from release_download import Snapshot
import table_archive as tables


def references(root):
    groups = defaultdict(list)
    for row in land.index(root).values():
        groups[land.LAND].append((land.blob(row), row["assetId"], land.label(row)))
    targets, docs = tables.inventory(root)
    for source, doc in docs.items():
        for row in doc["records"]:
            groups[targets[source]].append((tables.blob(row), row["assetId"], tables.label(source, row)))
    return groups


def inspect(remote, rows, credit):
    """A file can have several logical uses and just one display label."""
    tag = remote.target.tag
    check((remote.detail.get("body") or "").replace("\r\n", "\n").strip() == credit,
          f"{tag} 出典・利用条件とRelease本文が一致しません")
    labels = defaultdict(set)
    for data, asset_id, label in rows:
        remote.checked_asset(data, asset_id)
        labels[data.name].add(label)
    extras = len(remote.assets.keys() - labels.keys())
    renamed = sum(remote.assets[name].get("label") not in valid for name, valid in labels.items())
    notes = []
    if len(remote.assets) >= 800:
        notes.append("次の保管先を検討")
    if extras:
        notes.append(f"台帳外 {extras} 件")
    if renamed:
        notes.append(f"表示名の差 {renamed} 件")
    if remote.detail.get("immutable") is not False:
        notes.append("追記可否を確認")
    size = sum(remote.assets[name]["size"] for name in labels)
    link = f"[{tag}](https://github.com/{remote.target.repository}/releases/tag/{tag})"
    return (f"| {link} | {len(labels):,} | {size:,} | {len(remote.assets):,} / {MAX_ASSETS:,} | "
            f"{'、'.join(notes) or '照合済み'} |")


def report(root, client):
    print("## 原本の保管状況\n")
    print("| 保管先 | 台帳の実ファイル | 保管バイト | 公開先の添付数 / 上限 | 確認事項 |")
    print("| --- | ---: | ---: | ---: | --- |")
    snapshot = Snapshot(client)
    for target, rows in references(root).items():
        credit = (safe_file(root, Path("docs/land-sources.md")).read_text(encoding="utf-8").strip()
                  if target == land.LAND else tables.credit(root, target))
        # Always paginate. A complete list is needed to detect unrecorded attachments.
        print(inspect(Release(target, snapshot), rows, credit))
    print("\n同一添付の複数利用は1件として計上します。台帳外の添付は、審査中のPRや提出の中断を確認してください。\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--github-token", action="store_true", help="read GitHub metadata using GH_TOKEN")
    args = parser.parse_args()
    report(ROOT, GitHub(token=os.environ["GH_TOKEN"]) if args.github_token else GitHub())
