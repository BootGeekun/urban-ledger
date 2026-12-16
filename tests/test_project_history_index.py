"""Exercise the reader-facing projection independently from the collectors."""

from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import project_history_index as index


SOURCE = "osaka-naniwasuji"
FIRST = ("2026-12-11T07-18-22Z.json", b'{ "sample": 1 }\n')
SECOND = ("2026-12-12T10-10-43Z.json", b'{"sample": 2}')


class ProjectIndexTests(unittest.TestCase):
    def test_incremental_projection_matches_rebuild_preserving_exact_bytes(self):
        initial = index.index_bytes(SOURCE, [FIRST])
        result = index.index_bytes(SOURCE, [SECOND], initial)
        self.assertEqual(result, index.index_bytes(SOURCE, [FIRST, SECOND]))
        self.assertEqual(json.loads(result), {
            "schemaVersion": 1, "source": SOURCE, "observations": [
                {"observedAt": "2026-12-11T07:18:22Z", "sha256": sha256(FIRST[1]).hexdigest()},
                {"observedAt": "2026-12-12T10:10:43Z", "sha256": sha256(SECOND[1]).hexdigest()},
            ],
        })

    def test_inconsistent_or_backdated_inputs_are_refused(self):
        for items in ([], [FIRST, FIRST], [SECOND, FIRST], [("2026-02-30T00-00-00Z.json", b"")],
                      [("../" + FIRST[0], b"")]):
            with self.subTest(items=items), self.assertRaises(ValueError):
                index.index_bytes(SOURCE, items)
        prior = json.loads(index.index_bytes(SOURCE, [FIRST]))
        items = prior["observations"]
        for invalid in ({"source": "nagoya-eia"}, {"schemaVersion": True}, {"observations": []},
                        {"observations": items + items}, {"observations": [{**items[0], "sha256": "x"}]}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                index.index_bytes(SOURCE, [SECOND], json.dumps({**prior, **invalid}))
        with self.assertRaises(ValueError):
            index.index_bytes(SOURCE, [FIRST], index.index_bytes(SOURCE, [SECOND]))

    def test_roster_and_contents_are_verified_even_for_unchanged_sources(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        for source in index.COLLECTOR_DOMAINS:
            raw = root / index.PUBLISHED / source / FIRST[0]
            raw.parent.mkdir(parents=True)
            raw.write_bytes(FIRST[1])
            path = root / index.index_path(source)
            path.parent.mkdir(parents=True)
            path.write_bytes(index.rebuild(root, source))
        index.verify_indexes(root)
        target = root / index.index_path(SOURCE)
        target.chmod(0o755)
        with self.assertRaises(ValueError):
            index.verify_indexes(root)
        target.chmod(0o644)
        extra = target.parent / "extra.json"
        extra.write_bytes(target.read_bytes())
        with self.assertRaises(ValueError):
            index.verify_indexes(root)
        extra.unlink()
        target.write_bytes(index.index_bytes(SOURCE, [SECOND]))
        with self.assertRaises(ValueError):
            index.verify_indexes(root)
        target.unlink()
        with self.assertRaises(ValueError):
            index.verify_indexes(root)
        original = root / "otherwise-valid"
        original.write_bytes(index.rebuild(root, SOURCE))
        target.symlink_to(original)
        with self.assertRaises(ValueError):
            index.verify_indexes(root)
