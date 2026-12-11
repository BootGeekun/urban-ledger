import copy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collect_development_discovery as discovery


class ExampleRegister:
    def __init__(self):
        self.rows = [{"id": "1", "title": "建設計画", "trackUrl": "https://official.test/1"}]

    def collect(self, source, get):
        return copy.deepcopy(self.rows)

    def extract_detail(self, source, url, body):
        return {"stage": body.decode(), "documents": [{"title": "公表資料", "url": "https://official.test/file.pdf"}]}


class DiscoveryTests(unittest.TestCase):
    def test_register_detail_and_same_url_pdf_revisions(self):
        registry = ExampleRegister()
        contents = {"https://official.test/1": b"plan", "https://official.test/file.pdf": b"%PDF-first"}
        with TemporaryDirectory() as tmp, patch.dict(discovery.PARSER, {"tokyo-eia": registry}):
            history = Path(tmp) / "history"
            originals = Path(tmp) / "raw"
            start = datetime(2026, 1, 1, tzinfo=timezone.utc)

            def collect(step):
                path = discovery.collect("tokyo-eia", history, originals, start + timedelta(hours=step), contents.__getitem__)
                return json.loads(path.read_bytes()) if path else None

            baseline = collect(0)
            self.assertEqual(baseline["projects"][0]["firstObservedAt"], baseline["baselineObservedAt"])
            self.assertIsNone(collect(1))
            contents["https://official.test/file.pdf"] = b"%PDF-revision"
            revised = collect(2)
            self.assertEqual(revised["pdfFingerprints"]["https://official.test/file.pdf"]["sha256"],
                             sha256(b"%PDF-revision").hexdigest())
            registry.rows.append({"id": "2", "title": "新計画", "trackUrl": "https://official.test/2"})
            contents["https://official.test/2"] = b"proposal"
            new = collect(3)
            self.assertEqual(new["projects"][1]["detail"]["facts"]["stage"], "proposal")
            self.assertEqual(new["projects"][1]["firstObservedAt"], new["observedAt"])
            del registry.rows[0]
            missing = collect(4)
            self.assertFalse(missing["projects"][0]["listed"])
            self.assertEqual(missing["projects"][0]["detail"], baseline["projects"][0]["detail"])

    def test_transient_detail_error_preserves_last_good_facts(self):
        registry = ExampleRegister()
        with TemporaryDirectory() as tmp, patch.dict(discovery.PARSER, {"tokyo-eia": registry}):
            def get(url):
                return b"%PDF-one" if url.endswith(".pdf") else b"proposal"
            at = "2026-01-01T00:00:00Z"
            previous = discovery.build("tokyo-eia", {}, at, get, Path(tmp), self.fail)
            warnings = []
            def failing(url):
                raise OSError("temporary timeout")
            current = discovery.build("tokyo-eia", previous, at, failing, Path(tmp), warnings.append)
            self.assertEqual(current, previous)
            self.assertEqual(len(warnings), 2)

    def test_bounded_rotation_reaches_every_item_with_repeated_new_entries(self):
        keys = [str(i) for i in range(70)]
        covered = set()
        for slot in range(14):
            selected = discovery.selection(keys, keys[-15:], slot, 12)
            self.assertEqual(len(selected), 12)
            covered.update(selected)
        self.assertEqual(covered, set(keys))

    def test_latest_public_observations_reference_their_actual_originals(self):
        for source, metadata in discovery.SOURCES.items():
            with self.subTest(source=source):
                latest = max((discovery.HISTORY / source).glob("*.json"))
                state = json.loads(latest.read_bytes())
                self.assertEqual(state["source"], source)
                self.assertEqual(state["url"], metadata["url"])
                self.assertEqual(latest.stem, state["observedAt"].replace(":", "-"))
                self.assertLessEqual(state["baselineObservedAt"], state["observedAt"])
                identifiers = [row["id"] for row in state["projects"]]
                self.assertEqual(len(identifiers), len(set(identifiers)))
                for raw in state["originals"]:
                    path = discovery.ORIGINALS / source / (raw["sha256"] + ".pdf")
                    self.assertEqual(raw["path"], path.relative_to(discovery.ROOT).as_posix())
                    body = path.read_bytes()
                    self.assertTrue(body.startswith(b"%PDF-"))
                    self.assertEqual(len(body), raw["bytes"])
                    self.assertEqual(sha256(body).hexdigest(), raw["sha256"])

    def test_archived_registers_are_content_addressed(self):
        url = "https://www.city.osaka.lg.jp/toshikeikaku/cmsfiles/contents/0000444/444122/kakonotosikeikakuan_R8.11.12.pdf"
        with TemporaryDirectory() as tmp:
            prefix = Path(tmp)
            state = discovery.osaka_originals("osaka-city-planning-inspections", {url}, lambda _: b"%PDF-test", prefix)
            digest = state[0]["sha256"]
            self.assertEqual((prefix / "osaka-city-planning-inspections" / (digest + ".pdf")).read_bytes(), b"%PDF-test")
            with self.assertRaises(ValueError):
                discovery.osaka_originals("tokyo-eia", {url}, lambda _: b"%PDF-test", prefix)
