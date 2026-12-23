"""Integrity checks at the two boundaries of a Release restore. No external traffic."""
import io
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from land_release_fixture import Fixture
from land_sources import ROOT
import table_archive as archive
import release_download as network
import table_restore as restore
from table_sources import PRICE, ROADS, STATIONS


SOURCE = "resident-registry"


def entry(payload, **fields):
    digest = sha256(payload).hexdigest()
    return dict(path="data/raw/resident-registry/juki2026.xlsx", name="juki2026.xlsx",
                period="2026", part="", sourceSha256=digest, sourceBytes=len(payload),
                sha256=digest, bytes=len(payload), revision=1, assetId=2001) | fields


class Response(io.BytesIO):
    status = 200


class TableRestoreTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.target = archive.targets(ROOT)[SOURCE]
        self.mapping = {SOURCE: self.target}
        self.data = b"original"
        self.row = entry(self.data)
        self.blob = archive.blob(self.row)
        self.path = self.root / self.row["path"]
        self.cache = self.root / "cache"
        self.key = self.cache / self.blob.name

    def plan(self, **kwargs):
        return restore.resolve(self.root, [(SOURCE, self.row)], **kwargs)

    def test_offline_and_cache_require_verified_content(self):
        with self.assertRaisesRegex(ValueError, "offline"):
            self.plan(offline=True)
        self.cache.mkdir()
        self.key.write_bytes(self.data)
        files = self.plan(cache=self.cache, offline=True)
        self.assertEqual(files[0]["storage"], "cache")
        self.key.write_bytes(b"corrupt!")
        with self.assertRaisesRegex(ValueError, "digest"):
            restore.install(self.root, files, self.mapping, cache=self.cache)
        self.assertFalse(self.path.exists())
        self.key.write_bytes(self.data)
        restore.install(self.root, files, self.mapping, cache=self.cache)
        self.assertEqual(self.path.read_bytes(), self.data)
        self.assertEqual(self.plan(offline=True)[0]["storage"], "local")
        self.path.write_bytes(b"replaced")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            restore.install(self.root, files, self.mapping, cache=self.cache)
        self.assertEqual(self.path.read_bytes(), b"replaced")

    def test_individual_download_limits_inspection_to_one_recorded_id(self):
        docs = {SOURCE: {"records": [self.row]}}
        with patch.object(restore.archive, "inventory", return_value=(self.mapping, docs)), \
                patch.object(restore, "ROOT", self.root), \
                patch.object(restore, "adopted", return_value={self.row["path"]: self.row}), \
                patch("sys.stderr", new_callable=io.StringIO):
            args = ["table_restore", "--asset-id", str(self.row["assetId"])]
            with patch("sys.argv", args), patch("sys.stdout", new_callable=io.StringIO) as stream:
                restore.main()
            self.assertEqual(json.loads(stream.getvalue()), self.plan())
            with patch("sys.argv", [*args[:-1], "0"]), self.assertRaises(SystemExit):
                restore.main()
            with patch("sys.argv", [*args, "--install"]), self.assertRaises(SystemExit):
                restore.main()
            self.assertFalse(self.path.exists())

    def test_price_preparation_skips_the_regression_fixture_only_for_collection(self):
        doc = archive.read(ROOT, archive.ledger(PRICE))
        adopted = archive.adopted(PRICE, archive.local_reader(ROOT))
        current, = adopted
        fixture, = [r["path"] for r in doc["records"] if r["sourceSha256"] == restore.PRICE_FIXTURE]

        def paths(*args):
            with patch.object(restore.archive, "inventory", return_value=({}, {PRICE: doc})), \
                    patch("sys.argv", ["table_restore", *args]), patch("sys.stderr", io.StringIO()), \
                    patch("sys.stdout", new_callable=io.StringIO) as stream:
                restore.main()
            return {file["item"]["path"] for file in json.loads(stream.getvalue())}

        self.assertEqual(paths("--prepare", PRICE), {current})
        self.assertEqual(paths("--prepare", PRICE, "--include-tests"), {fixture, current})
        self.assertEqual(paths("--source", PRICE), {fixture, current})
        self.assertIn(fixture, paths("--all", "--via-release"))

    def test_preparation_preserves_older_adopted_paths_and_live_receipts(self):
        # One PDF is still used by two cycles. A superseded snapshot used it too.
        road = f"data/raw/{ROADS}"
        old = entry(self.data, path=f"{road}/revisions/2024/first/51.pdf")
        prior = old | {"path": f"{road}/revisions/2024/final/90.pdf"}
        active = old | {"path": f"{road}/revisions/2027/current/51.pdf"}
        zip_path = f"data/raw/{STATIONS}/S12-25_GML.zip"
        latest = entry(b"new", path=zip_path, assetId=2002)
        previous = entry(b"old", path=f"data/raw/{STATIONS}/revisions/2024/old/S12-25_GML.zip")
        for source, selected, retained in ((ROADS, [prior, active], old), (STATIONS, [latest], previous)):
            rows = [retained, *selected]
            docs = {source: {"records": rows}}
            with self.subTest(source=source), \
                    patch.object(restore, "adopted", return_value={r["path"]: r for r in selected}), \
                    patch.object(restore, "placements", return_value=rows):
                def requested(**opts):
                    return [r for _, r in restore.selection(self.root, docs, {source}, audit=False, **opts)]

                self.assertEqual(requested(prepare=True), selected)
                self.assertEqual(requested(prepare=True, live={(source, retained["assetId"])}), rows)
                self.assertEqual(requested(), rows)

    def test_registry_years_follow_the_report_and_its_next_candidate(self):
        source = "prefecture-land-price-survey"
        path = self.root / "data/raw" / source / "manifest.json"
        path.parent.mkdir(parents=True)
        path.write_text('{"year": 2026}')
        docs = {"urban-district-plans": {"records": [{"period": "2024"}, {"period": "2025"}]}}
        plans = "urban-district-plans-comparison"
        def required(*requested, **kwargs):
            return restore.required_periods(self.root, docs, requested, **kwargs)

        self.assertEqual(required(source), {SOURCE: {"2026"}})
        self.assertEqual(required(source, prepare=True), {SOURCE: {"2026", "2027"}})
        self.assertEqual(required(plans, verify=True), {SOURCE: {"2024", "2025"}})
        self.assertEqual(required(plans, source), {SOURCE: {"2024", "2025", "2026"}})
        self.assertEqual(required("urban-district-plans"), {SOURCE: {"2024", "2025"}})
        with patch("publish_urban_district_plans.AS_OF", "2025-03-31"):
            self.assertEqual(required("urban-district-plans", verify=True),
                             {"urban-district-plans": {"2025"}, SOURCE: {"2025"}})
        self.assertFalse(required(source, SOURCE))
        self.assertFalse(required())
        rows = [self.row, self.row | {"period": "2024", "assetId": 2002, "path": "juki2024.xlsx"}]
        docs = {SOURCE: {"records": rows}}
        with patch.object(restore, "adopted", return_value={row["path"]: row for row in rows}):
            def selected(**options):
                return [r["period"] for _, r in restore.selection(self.root, docs, [SOURCE],
                                                                  periods={SOURCE: {"2026"}}, **options)]
            self.assertEqual(selected(), ["2026"])
            self.assertEqual(selected(include_tests=True), ["2026", "2024"])
            self.assertEqual(selected(live={(SOURCE, 2002)}), ["2026", "2024"])

    def test_cache_by_digest_and_forced_live_read_for_new_ids(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(self.data)
        restore.seed_cache(self.root, self.cache, self.plan())
        self.assertEqual(self.key.read_bytes(), self.data)
        self.assertFalse(self.key.samefile(self.path))
        live = {(SOURCE, self.row["assetId"])}
        self.assertEqual(self.plan(cache=self.cache, live=live)[0]["storage"], "release")
        with self.assertRaisesRegex(ValueError, "live"):
            self.plan(offline=True, live=live)
        self.path.unlink()
        newer = entry(b"correction", revision=2, assetId=2002)
        self.assertEqual(restore.resolve(self.root, [(SOURCE, newer)], cache=self.cache)[0]["storage"], "release")
        self.key.unlink()
        self.key.symlink_to(self.root / "missing")
        with self.assertRaises((OSError, ValueError)):
            self.plan(cache=self.cache)

    def test_live_download_checks_pinned_metadata_before_and_after(self):
        server = Fixture(self.root / "remote", self.target)
        files = self.plan(via_release=True)
        dest = self.root / "restored"
        with patch.object(network, "download") as get:
            with self.assertRaisesRegex(ValueError, "asset"):
                restore.restore(self.root, dest, files, self.mapping, client=server.client())
            get.assert_not_called()
            stored = server.seed(self.blob.name, archive.label(SOURCE, self.row), self.data)

            def replaced(target, blob, path):
                path.write_bytes(self.data)
                stored["id"] += 1

            get.side_effect = replaced
            with self.assertRaisesRegex(ValueError, "asset"):
                restore.restore(self.root, dest, files, self.mapping, client=server.client())
            self.assertFalse(dest.exists())
            stored["id"] -= 1
            get.side_effect = lambda target, blob, path: path.write_bytes(self.data)
            restore.restore(self.root, dest, files, self.mapping, client=server.client())
            self.assertEqual((dest / self.row["path"]).read_bytes(), self.data)
            with self.assertRaisesRegex(ValueError, "fresh"):
                restore.restore(self.root, dest, files, self.mapping, client=server.client())

    def test_transport_retries_interrupted_streams_only_and_never_forwards_credentials(self):
        def redirect(host):
            return HTTPError("https://github.com", 302, "", {"Location": f"https://{host}/file?temporary"}, None)

        for replies, error in [
            ([Response(b"orig"), Response(self.data)], None),
            ([Response(b"or") for _ in range(3)], OSError),
            ([Response(b"replaced")], ValueError),
            ([Response(self.data + b"!")], ValueError),
            ([redirect("untrusted.invalid")], ValueError),
            ([redirect("release-assets.githubusercontent.com"), Response(self.data)], None),
        ]:
            with self.subTest(error=error), patch.object(network, "build_opener") as opener, patch.object(network.time, "sleep"):
                opener.return_value.open.side_effect = replies
                path = self.root / self.blob.name
                if error:
                    with self.assertRaises(error):
                        network.download(self.target, self.blob, path)
                else:
                    network.download(self.target, self.blob, path)
                    self.assertEqual(path.read_bytes(), self.data)
                self.assertEqual(opener.return_value.open.call_count, len(replies))
                for call in opener.return_value.open.call_args_list:
                    self.assertFalse(call.args[0].has_header("Authorization"))

    def test_history_and_target_are_pinned_and_new_receipts_are_selected(self):
        def git(*args):
            subprocess.run(["git", *args], cwd=self.root, check=True)

        git("init", "-q")
        groups = self.root / "data/archive/groups.json"
        ledger = self.root / archive.ledger(SOURCE)
        ledger.parent.mkdir(parents=True)
        group = {"releaseId": self.target.releaseId, "title": self.target.title}
        groups.write_text(json.dumps({self.target.tag: group}))
        old = dict(tag=self.target.tag, source=SOURCE, records=[self.row])
        ledger.write_text(json.dumps(old))
        git("add", "data/archive")
        git("-c", "user.name=Fixture", "-c", "user.email=test@invalid.local", "-c", "commit.gpgsign=false",
            "commit", "-qm", "Original receipt")
        self.assertFalse(restore.verify_checkout(self.root, {SOURCE: old}, "HEAD"))
        newer = entry(b"next", revision=2, assetId=2002)
        extended = old | {"records": [self.row, newer]}
        self.assertEqual(restore.verify_checkout(self.root, {SOURCE: extended}, "HEAD"), {(SOURCE, 2002)})
        for bad in ([], [newer], [self.row | {"revision": True}]):
            with self.assertRaises(ValueError):
                restore.verify_checkout(self.root, {SOURCE: old | {"records": bad}}, "HEAD")
        groups.write_text(json.dumps({self.target.tag: group | {"releaseId": 1}}))
        with self.assertRaisesRegex(ValueError, "target"):
            restore.verify_checkout(self.root, {SOURCE: old}, "HEAD")
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(self.data)
        git("add", "-f", "data/raw")
        with self.assertRaisesRegex(ValueError, "tracked"):
            restore.verify_checkout(self.root, {SOURCE: old})

    def test_unadopted_receipt_is_audited_but_never_installed_or_cached(self):
        for source in ("condo-transactions", "existing-home-sales-volume", "land-transaction-counts",
                       "property-tax-receipts", "housing-starts", SOURCE):
            current = entry(b"adopted", path=f"data/raw/{source}/active.xlsx")
            rejected = entry(b"withheld", revision=2, path=f"data/raw/{source}/other.xlsx", assetId=2002)
            docs = {source: {"records": [current, rejected]}}
            with self.subTest(source=source), patch.object(restore, "adopted", return_value={current["path"]: current}):
                self.assertEqual(list(restore.selection(self.root, docs, [source], audit=False)), [(source, current)])
                audit = list(restore.selection(self.root, docs, [source], audit=False, live={(source, 2002)}))
                self.assertEqual(len(audit), 2)
                self.assertEqual(audit, list(restore.selection(self.root, docs, [source])))
                self.assertTrue(restore.archive_only(audit[1][1]))
                self.assertEqual(archive.blob(audit[1][1]), archive.blob(rejected))
                cache = self.root / ("cache-" + source)
                cache.mkdir()
                for row, content in ((current, b"adopted"), (rejected, b"withheld")):
                    (cache / archive.blob(row).name).write_bytes(content)
                requests = restore.resolve(self.root, audit, cache=cache, offline=True)
                restore.install(self.root, requests, {}, cache=cache)
                self.assertEqual((self.root / current["path"]).read_bytes(), b"adopted")
                self.assertFalse((self.root / rejected["path"]).exists())
                self.assertFalse((self.root / "archive-only").exists())
                seeded = self.root / ("export-" + source)
                restore.seed_cache(self.root, seeded, requests)
                self.assertEqual([f.name for f in seeded.iterdir()], [archive.blob(current).name])

    def test_initial_census_file_remains_a_reference_after_correction(self):
        source = "census-small-areas"
        path = f"data/raw/{source}/2025/2025-27.csv"
        original = entry(b"original", path=path, period="2025", part="27")
        corrected = entry(b"next", path=f"data/raw/{source}/2025/revisions/27/new/2025-27.csv",
                          period="2025", part="27", revision=2, assetId=2002)
        rows = list(restore.placements(source, {"records": [original, corrected]}, {corrected["path"]: corrected}))
        self.assertEqual(rows, [original, corrected])
