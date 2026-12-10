from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_resident_registry as registry
import publish_urban_redevelopment as redevelopment
import publish_urban_district_plans as district_plans
import publish_urban_district_plans_comparison as district_comparison
from publish_retail_rent import verify_flat


def registry_after_correction(target, years):
    root = redevelopment.REGISTRY
    accepted = {}
    catalog = json.loads((root / "manifest.json").read_bytes())
    for entry in catalog["files"]:
        year = int(entry["reference_date"][:4])
        if year not in years:
            continue
        digest = entry["sha256"]
        revision = target / "revisions" / str(year) / digest
        revision.mkdir(parents=True)
        (revision / "manifest.json").write_bytes(registry.json_bytes(entry))
        shutil.copyfile(root / entry["file"], revision / entry["file"])
        accepted[year] = (digest, revision)
        # Simulate the update publisher replacing the official year file and catalog entry.
        revised = b"new independent edition for the same year"
        (target / entry["file"]).write_bytes(revised)
        entry.update(sha256=sha256(revised).hexdigest(), size_bytes=len(revised))
    (target / "manifest.json").write_bytes(registry.json_bytes(catalog))
    return accepted


def restore_current_bytes_with_changed_locator(target, revision):
    entry = json.loads((revision / "manifest.json").read_bytes())
    manifest = target / "manifest.json"
    catalog = json.loads(manifest.read_bytes())
    replacement = "000040999999"
    stat_id = entry["statistical_table_id"]
    entry["statistical_table_id"] = replacement
    for key in ("source_url", "catalog_url"):
        entry[key] = entry[key].replace(stat_id, replacement)
    catalog["files"] = [entry if item["reference_date"] == entry["reference_date"] else item for item in catalog["files"]]
    manifest.write_bytes(registry.json_bytes(catalog))
    shutil.copyfile(revision / entry["file"], target / entry["file"])
    shutil.rmtree(revision)


class PinnedResidentRegistry(unittest.TestCase):
    def test_resolved_editions_leave_all_existing_geography_publications_byte_identical(self):
        with TemporaryDirectory() as directory:
            raw = Path(directory)
            registry_after_correction(raw, {2024, 2025})
            for publisher in (redevelopment, district_plans, district_comparison):
                with self.subTest(dataset=publisher.DATASET):
                    index, payloads = publisher.build_release(publisher.RAW, raw)
                    verify_flat(publisher.PUBLISHED, index, payloads)

    def test_changed_download_locator_with_same_bytes_keeps_the_reviewed_geography_source(self):
        with TemporaryDirectory() as directory:
            raw = Path(directory)
            _, revision = registry_after_correction(raw, {2025})[2025]
            restore_current_bytes_with_changed_locator(raw, revision)
            self.assertEqual(redevelopment.read_geography(raw, "2025-03-31"),
                             redevelopment.read_geography(redevelopment.REGISTRY, "2025-03-31"))

    def test_missing_or_misidentified_pinned_edition_is_refused(self):
        with TemporaryDirectory() as directory:
            raw = Path(directory)
            digest, revision = registry_after_correction(raw, {2025})[2025]
            with self.assertRaisesRegex(ValueError, "pinned resident registry edition .* is missing"):
                registry.read_pinned_source(raw, 2025, "a" * 64)
            manifest = revision / "manifest.json"
            entry = json.loads(manifest.read_bytes())
            manifest.write_bytes(registry.json_bytes({**entry, "reference_date": "2024-01-01"}))
            with self.assertRaisesRegex(ValueError, "does not match.*edition pin"):
                registry.read_pinned_source(raw, 2025, digest)
            manifest.write_bytes(registry.json_bytes({**entry, "source_url": "https://example.com/"}))
            with self.assertRaisesRegex(ValueError, "unexpected nationwide stock table source metadata"):
                registry.read_pinned_source(raw, 2025, digest)
