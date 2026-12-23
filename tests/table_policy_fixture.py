"""Simulate the publisher's checked, uncompressed receipts in disposable Git repositories."""
import json

from land_archive import grouping
from land_sources import ROOT
from table_archive import ledger, slot
from table_sources import TABLES, adopted


def append_receipts(source):
    path = ledger(source)
    if path.exists():
        doc = json.loads(path.read_bytes())
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = dict(source=source, tag=grouping(ROOT)[source], terms=TABLES[source][1], records=[])
    rows = doc["records"]
    items = adopted(source, lambda file: json.loads(file.read_bytes()))
    for name in sorted(items.keys() - {row["path"] for row in rows}):
        item = items[name]
        revision = 1 + sum(slot(row) == slot(item) for row in rows)
        rows.append(dict(item, bytes=item["sourceBytes"], sha256=item["sourceSha256"],
                         revision=revision, assetId=1000 + len(rows)))
    path.write_text(json.dumps(doc), encoding="utf-8")
    return doc
