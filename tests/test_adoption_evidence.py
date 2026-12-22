"""A corrected workbook may change cells outside the published regional summary."""

from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from observatory import editions
from observatory.adoptions import LINKS, adopted, inventory
from observatory.catalog import FEEDS
from observatory.inputs import raw_json
from observatory.quality import describe_change


def read_again(source, before, inputs):
    """Replay the extracted facts independently of the publisher's input identities."""
    payload = json.loads((ROOT / "data/published" / source / "current.json").read_bytes())

    def unchanged_facts(read, index):
        read.sources.update({item["url"]: item for item in inputs})
        return payload["through"], payload["rows"]

    with patch("observatory." + FEEDS[source].adapter, unchanged_facts):
        return editions.compute(source, before, planning=True)


class WorkbookEvidence(unittest.TestCase):
    def test_replaced_workbook_is_reviewed_even_when_published_rows_are_unchanged(self):
        for dataset in ("population-projections", "migration-by-age"):
            source = LINKS[dataset]
            with self.subTest(source=source):
                state = editions.verify(ROOT, source)
                inputs = deepcopy(state["history"][state["current"]]["inputs"])
                _, originals = inventory(adopted(ROOT, dataset), dataset)
                book = next(item for item in inputs if item["url"] in originals)
                # Reordered requests and unrelated landing-page edits do not require adoption.
                inputs[0]["sha256"] = "1" * 64
                inputs.reverse()
                self.assertFalse(read_again(source, state, inputs)[0]["changed"])
                book["sha256"] = "2" * 64
                plan, proof = read_again(source, state, inputs)
                self.assertTrue(plan["changed"])
                self.assertIn("原表", "".join(describe_change(source, proof["facts"], proof["facts"])))
                stamp = "2030-01-01T00:00:00+00:00"
                updates = editions.files(source, state, plan, proof, stamp)
                # The underlying observation evidence changes, not the approved statistics.
                for path, blob in updates.items():
                    if path.parts[:2] == ("data", "published"):
                        self.assertEqual(blob, (ROOT / path).read_bytes())
                with TemporaryDirectory() as temp:
                    folder = Path(temp)
                    editions.save(folder, updates)
                    saved = editions.verify(folder, source)
                    self.assertFalse(read_again(source, saved, inputs)[0]["changed"])
                    book["bytes"] += 1
                    next_plan, _ = read_again(source, state, inputs)
                    self.assertNotEqual(plan["revision"], next_plan["revision"])
                    with self.assertRaises(ValueError):
                        editions.files(source, state, plan, proof, stamp)
                    records = saved["history"][saved["current"]]["inputs"]
                    next(item for item in records if item["url"] == book["url"])["sha256"] = "3" * 64
                    (folder / "data/raw" / source / "manifest.json").write_bytes(raw_json(saved))
                    with self.assertRaises(ValueError):
                        editions.verify(folder, source)

    def test_changed_url_triggers_review_and_incomplete_evidence_is_rejected(self):
        source = LINKS["migration-by-age"]
        state = editions.verify(ROOT, source)
        inputs = state["history"][state["current"]]["inputs"]
        index = next(i for i, r in enumerate(inputs) if "file-download?" in r["url"])
        moved = deepcopy(inputs)
        moved[index]["url"] = moved[index]["url"].split("statInfId=")[0] + "statInfId=000000000001&fileKind=0"
        self.assertTrue(read_again(source, state, moved)[0]["changed"])
        with self.assertRaises(ValueError):
            read_again(source, state, inputs[:index] + inputs[index + 1:])

    def test_incomplete_adopted_inventory_cannot_appear_fully_matched(self):
        dataset = "population-projections"
        source = adopted(ROOT, dataset)
        books = source["sourceFiles"]
        books["hamamatsu"]["url"] = books["national"]["url"]
        with self.assertRaises(ValueError):
            inventory(source, dataset)
        del books["hamamatsu"]
        with self.assertRaises(ValueError):
            inventory(source, dataset)
        dataset = "census-rental-tenure"
        for key in ("prefecture_code", "statistical_table_id", "catalog_file_id"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                source = adopted(ROOT, dataset)
                source["archives"][1][key] = source["archives"][0][key]
                inventory(source, dataset)

    def test_economic_census_requires_the_complete_approved_table_set(self):
        dataset = "economic-census"
        for field in (None, "tableNumber", "statisticalTableId", "archiveSource"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                source = adopted(ROOT, dataset)
                tables = source["sources"]
                if field is None:
                    tables.pop()
                else:
                    tables[-1][field] = tables[0][field]
                inventory(source, dataset)
