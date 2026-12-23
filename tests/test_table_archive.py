"""Archive invariants. No upstream workbooks are executed or fetched."""
from copy import deepcopy
from hashlib import sha256
import gzip
import lzma
from pathlib import Path
import tempfile
import unittest

import table_archive as storage
from land_sources import ROOT
from table_sources import TABLES, adopted, table_path, valid_origin


def packed_row(data, packed, suffix):
    return dict(path="data/raw/property-tax-receipts/2020-table-06-1" + suffix,
                sha256=sha256(packed).hexdigest(), bytes=len(packed),
                sourceSha256=sha256(data).hexdigest(), sourceBytes=len(data))


class TestTableArchive(unittest.TestCase):
    def test_both_compressed_and_original_hashes_and_sizes_are_required(self):
        original = b"complete table" * 120
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "file")
            for suffix, compress in ((".xls.xz", lzma.compress), (".csv.gz", gzip.compress)):
                packed = compress(original)
                path.write_bytes(packed)
                row = packed_row(original, packed, suffix)
                storage.verify_file(path, row)
                for field in ("sourceBytes", "sourceSha256", "bytes", "sha256"):
                    wrong = 2 if isinstance(row[field], int) else "1" * 64
                    with self.assertRaises(ValueError):
                        storage.verify_file(path, row | {field: wrong})
                for corrupt in (packed[:-4], packed + packed, packed + b"trailing", b"broken"):
                    path.write_bytes(corrupt)
                    with self.assertRaises(ValueError):
                        storage.verify_file(path, packed_row(original, corrupt, suffix))

    def test_all_adopted_inputs_have_an_unambiguous_record(self):
        targets, docs = storage.inventory(ROOT)
        self.assertEqual(len(set(targets.values())), 8)
        for source, target in targets.items():
            self.assertIn(TABLES[source][1], storage.credit(ROOT, target))
            for row in docs[source]["records"]:
                self.assertTrue(table_path(row["path"]))
        self.assertNotIn("residential-condo-price-index", docs)

    def test_table_extensions_do_not_capture_derived_files_or_other_permissions(self):
        for path in ("data/raw/family-after-school/originals/a.pdf", "data/derived/rent/monthly.csv",
                     "data/raw/condo-transactions/m.xlsx.json.gz", "data/raw/unapproved/x.xlsx",
                     "data/raw/rent/retail-prices/a.csv"):
            self.assertFalse(table_path(path))

    def test_statistical_identity_survives_a_format_change(self):
        previous = {"year": 2023, "archive": "table.xls", "tableNumber": "1-2", "part": 1,
                    "archiveSource": "https://www.e-stat.go.jp/stat-search/file-download?statInfId=000040506423&fileKind=0"}
        current = previous | {"archive": "renamed.xlsx", "archiveSource": previous["archiveSource"].replace("6423", "6424")}
        def key(item):
            rows = adopted("migration-by-age", lambda _: {"sources": [item]})
            return storage.slot(next(iter(rows.values())))
        self.assertEqual(key(previous), key(current))
        self.assertNotEqual(key(current), key(current | {"part": 2}))

    def test_download_origins_are_exact(self):
        url = "https://www.e-stat.go.jp/stat-search/file-download?statInfId=000040506423&fileKind=0"
        self.assertTrue(valid_origin("census-boundary-totals", url))
        for invalid in (url + "&key=1", url.replace("jp/", "jp.invalid/"), url.replace("https", "http"),
                        url + "#", url.replace("jp/", "jp@unrelated.example/")):
            self.assertFalse(valid_origin("census-boundary-totals", invalid))
        self.assertFalse(valid_origin("condo-transactions", url))

    def test_same_date_different_survey_and_same_table_new_edition(self):
        left, right = "census-small-areas", "census-rental-tenure"
        def first(source):
            return storage.read(ROOT, storage.ledger(source))["records"][0]
        a, b = first(left), first(right)
        self.assertEqual(a["name"], b["name"])
        self.assertNotEqual(storage.label(left, a), storage.label(right, b))
        self.assertEqual(storage.label(left, a | {"revision": 2}), storage.label(left, a) + "|r2")

    def test_tampering_and_repeated_content_are_not_new_editions(self):
        source = "resident-ages"
        target = storage.targets(ROOT)[source]
        doc = storage.read(ROOT, storage.ledger(source))
        row = doc["records"][0]
        for field, changed in (("path", "data/raw/resident-ages/../x.xlsx"), ("period", "2023-16"),
                               ("name", "h.xls|r2"), ("revision", 2), ("bytes", 2),
                               ("url", "https://example.org/t.xls")):
            with self.assertRaises(ValueError):
                storage.validate_ledger(source, target.tag, doc | {"records": [row | {field: changed}]})
        with self.assertRaises(ValueError):
            storage.validate_ledger(source, target.tag, doc | {"records": [row, row | {"revision": 2}]})
        items = adopted(source, lambda path: storage.read(ROOT, path))
        broken = deepcopy(items)
        broken[row["path"]]["sourceSha256"] = "1" * 64
        with self.assertRaises(ValueError):
            storage.reconcile(source, doc, broken)

    def test_decision_dates_and_original_name_are_not_invented(self):
        data = storage.read(ROOT, storage.ledger("resident-registry"))
        row = next(r for r in data["records"] if r["period"] == "2026")
        self.assertIsNone(row["retrieved"])
        self.assertTrue(row["originalName"])
        self.assertEqual(row["notice"]["field"], "catalog_release_or_updated_date")
        data = storage.read(ROOT, storage.ledger("housing-stock"))
        row = next(r for r in data["records"] if r["period"] == "2013")
        self.assertFalse(row["originalName"])
        self.assertIn("statInfId=", row["url"])

    def test_family_workbooks_cannot_override_the_fields_bound_to_discovery(self):
        from table_sources import manifest_paths
        for source in ("family-childcare", "family-schools"):
            doc = storage.read(ROOT, manifest_paths(source)[0])
            for extra in ({"path": "originals/different.xlsx"}, {"archiveSource": "https://example.org/other.xlsx"},
                          {"archiveSha256": "c" * 64}, {"file": "other.xlsx"}, {"archiveBytes": 2}):
                modified = deepcopy(doc)
                modified["originals"][0].update(extra)
                with self.subTest(source=source, fields=extra), self.assertRaisesRegex(ValueError, "family workbook"):
                    adopted(source, lambda _: modified)
