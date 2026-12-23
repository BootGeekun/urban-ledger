from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import io
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from land_release_fixture import Fixture, TARGET
from release_assets import Blob, MAX_BYTES, Release


def blob(data):
    return Blob(hashlib.sha256(data).hexdigest(), len(data), ".zip")


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.store = Fixture(Path(work.name) / "server")
        self.path = self.store.folder.parent / "local"
        self.path.write_bytes(b"data")
        self.blob = blob(b"data")
        self.title = "地価公示/2023/L01-23_GML.zip"

    def append(self, *, target=None, label=None, pinned_id=None):
        target = target or self.store.target
        label = label or self.title
        service = Release(target, self.store.client(self.blob, label))
        return service.append(self.blob, label, self.path, pinned_id=pinned_id)

    def seed(self, count):
        for n in range(count):
            self.store.seed(f"extra-{n}", str(n), b"not the requested data")

    def test_31st_101st_and_full_release(self):
        for count in (30, 100, 999):
            with self.subTest(position=count + 1):
                self.store = Fixture(self.path.parent / str(count))
                self.seed(count)
                number, outcome = self.append()
                self.assertEqual(outcome, "uploaded")
                self.assertEqual(self.append(pinned_id=number), (number, "reused"))
                self.assertEqual(len(self.store.writes), 1)
                self.assertTrue(any("per_page=100" in q for m, p, q in self.store.calls))
        self.blob = blob(b"next")
        with self.assertRaisesRegex(ValueError, "full"):
            self.append(label=self.title + "|r2")
        self.assertEqual(len(self.store.writes), 1)

    def test_idempotent_after_reply_loss_or_already_exists_race(self):
        for error in ("timeout", "race"):
            with self.subTest(error=error):
                self.store = Fixture(self.path.parent / error)
                self.store.fault = error
                self.assertEqual(self.append(), (2001, "reconciled"))
                self.assertEqual(self.append(), (2001, "reused"))
                self.assertEqual(len(self.store.writes), 1)
                self.assertEqual(self.store.downloads, [2001, 2001])

    def test_in_flight_uploads_only_leave_one_asset(self):
        gate = Barrier(2, timeout=10)
        real = self.store.open

        def intercept(request, *, timeout):
            if request.get_method() == "POST":
                gate.wait()
            return real(request, timeout=timeout)

        self.store.open = intercept
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = [pool.submit(self.append) for _ in range(2)]
            self.assertEqual({first.result(), second.result()}, {(2001, "reconciled"), (2001, "uploaded")})
        self.assertEqual(len(self.store.assets), 1)
        self.assertEqual(len(self.store.writes), 2)
        self.assertEqual((self.store.folder / "2001").read_bytes(), b"data")

    def test_transient_failures_never_trigger_a_second_post(self):
        for error in ("starter", "not-sent", "list", "immutable"):
            with self.subTest(error=error):
                self.store = Fixture(self.path.parent / error)
                self.store.fault = error
                with self.assertRaises((ValueError, OSError)):
                    self.append()
                if error == "starter":
                    with self.assertRaises(ValueError):
                        self.append()
                    self.assertEqual(self.store.assets[0]["state"], "starter")
                self.assertEqual(len(self.store.writes), int(error in ("not-sent", "starter")))
                self.assertTrue(all(method in {"GET", "POST"} for method, path, query in self.store.calls))

    def test_invalid_bytes_redirect_and_credentials(self):
        with self.assertRaisesRegex(ValueError, "permit"):
            Release(TARGET, self.store.client()).append(self.blob, self.title, self.path)
        self.path.write_bytes(b"DATA")
        with self.assertRaisesRegex(ValueError, "digest"):
            self.append()
        self.assertFalse(self.store.writes)
        self.path.write_bytes(b"data")
        self.append()
        self.store.fault = "redirect"
        with self.assertRaisesRegex(ValueError, "redirect"):
            self.append()
        self.store.fault = None
        for data in (b"data!", b"dat", b"dAta"):
            (self.store.folder / "2001").write_bytes(data)
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.append()
        self.assertEqual(len(self.store.writes), 1)

    def test_asset_replaced_or_missing_does_not_authorize_recreation(self):
        number, _ = self.append()
        row, = self.store.assets
        for mutation in ({"digest": "sha256:" + "0" * 64}, {"size": 42}, {"state": "starter"},
                         {"id": number + 1}, {"id": False}, {"name": "another-name"}):
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                self.store.assets = [row | mutation]
                self.append(pinned_id=number)
        self.store.assets = [row, row]
        with self.assertRaises(ValueError):
            self.append()
        self.store.assets = []
        with self.assertRaises(ValueError):
            self.append(pinned_id=number)
        self.assertEqual(len(self.store.writes), 1)

    def test_mutation_during_readback_rejects_a_new_reference(self):
        n, status = self.append()
        self.assertEqual(status, "uploaded")
        original = self.store.assets[0].copy()
        for change in (dict(id=n+1), dict(size=1), dict(label="wrong"), dict(state="starter"),
                       dict(name="moved.zip"), dict(digest="sha256:" + "1"*64)):
            self.store.assets[0] = original.copy()
            client = self.store.client()
            read = client.open

            def modified(target, asset_id):
                response = read(target, asset_id)
                self.store.assets[0].update(change)
                return response

            client.open = modified
            with self.subTest(change=change), self.assertRaises(ValueError):
                Release(TARGET, client).append(self.blob, self.title, self.path, pinned_id=n)
        self.assertEqual(len(self.store.writes), 1)

    def test_published_tag_repo_and_release_pins(self):
        number, _ = self.append()
        target = self.store.published()
        for mutation in (dict(repositoryId=1), dict(commit="a" * 39 + "b"), dict(draft=True),
                         dict(visibility="public"), dict(title="renamed")):
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                self.append(target=replace(target, **mutation))
        self.assertEqual(self.append(), (number, "reused"))
        output = io.BytesIO()
        Release(target, self.store.client()).download(self.blob, number, output)
        self.assertEqual(output.getvalue(), b"data")
        self.assertEqual(len(self.store.writes), 1)

    def test_changed_bytes_and_same_label_require_reconciliation(self):
        self.append()
        self.path.write_bytes(b"next")
        self.blob = blob(b"next")
        with self.assertRaisesRegex(ValueError, "label"):
            self.append()
        self.assertEqual(self.append(label=self.title + "|r2"), (2002, "uploaded"))
        self.assertEqual([r["label"] for r in self.store.assets], [self.title, self.title + "|r2"])
        self.assertTrue(any("%7Cr2" in q and "%2F" in q for m, p, q in self.store.calls))
        self.assertEqual((self.store.folder / "2001").read_bytes(), b"data")

    def test_exact_size_limit_and_noninteger_ids(self):
        for size in (0, -1, True, MAX_BYTES, 2**31):
            with self.subTest(size=size), self.assertRaises(ValueError):
                replace(self.blob, size=size)
        with self.assertRaises(ValueError):
            replace(TARGET, releaseId=True)
        with self.assertRaises(ValueError):
            replace(TARGET, repository="BootGeekun/../../api")
