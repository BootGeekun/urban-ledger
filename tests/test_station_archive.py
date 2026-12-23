"""Exercise S12 storage without Git, network access or an installed nationwide ZIP."""
from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_station_passengers_update as observer
from land_archive import read
from land_release_fixture import Fixture
from land_sources import ROOT
from publish_retail_rent import json_bytes
from source_update_errors import ManualReview, RetrySource
import source_update_pr as pr
import station_archive as station
import table_archive as archive
import table_proposal as proposal
import table_restore as restore
import table_updates as updates
from table_sources import TABLES, ledger
from test_station_passenger_updates import detail


def receipt(item, number, revision=1):
    return item | dict(bytes=item["sourceBytes"], sha256=item["sourceSha256"], revision=revision, assetId=number)


def manifest(previous, year, content, released):
    return previous | dict(archive=observer.stem(year) + "_GML.zip", source=observer.catalog_url(year),
                           years=list(range(2011, year + 1)), archiveSource=observer.archive_url(year),
                           archiveBytes=len(content), archiveSha256=sha256(content).hexdigest(), releasedOn=released)


class StationArchiveTests(unittest.TestCase):
    def setUp(self):
        # Include a synthetic next-year archive, independent of the runner's clock.
        from datetime import datetime
        self.enterContext(patch("release_calendar.datetime")).now.return_value = datetime(2030, 5, 16)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / station.RAW).mkdir(parents=True)
        active = json.loads((observer.RAW / "manifest.json").read_bytes())
        self.year = active["years"][-1]
        self.old = b"original"
        self.before = manifest(active, self.year, self.old, active["releasedOn"])
        baseline = json.loads((observer.RAW / observer.OBSERVATION).read_bytes())
        baseline["activeArchiveSha256"] = self.before["archiveSha256"]
        baseline["archives"][-1]["size_bytes"] = len(self.old)
        self.baseline = baseline
        (self.root / station.MANIFEST).write_bytes(json_bytes(self.before))
        (self.root / station.OBSERVATION).write_bytes(json_bytes(baseline))
        self.items = station.adopted(lambda p: read(self.root, p))
        self.first = receipt(next(iter(self.items.values())), 10)
        self.doc = {"records": [self.first]}
        self.details = {observer.catalog_url(y): detail(y) for y in (self.year, self.year + 1)}
        self.pages = self.enterContext(patch.object(observer, "read_page", side_effect=self.details.__getitem__))
        self.download = self.enterContext(patch("prepare_land_prices_update.download", side_effect=self.official))

    def git(self, *args):
        self.assertEqual(args[:2], ("cat-file", "blob"))
        self.assertTrue(args[2].startswith("tree:"))
        name = args[2].split(":", 1)[1]
        return self.files[name] if name in self.files else (self.root / name).read_bytes()

    def official(self, entry, path):
        self.assertEqual(entry["source_url"], observer.archive_url(entry["year"]))
        path.write_bytes(self.remote[entry["year"]])

    def propose(self, *, current=None, following=None, earlier=False):
        self.files, self.remote = {}, {}
        active, data = self.before, self.old
        observed = deepcopy(self.baseline["archives"])
        candidates = []
        if earlier:
            observed[-2]["etag"] = '"old-edition-correction"'
            candidates.append(observed[-2] | dict(source_url=observer.archive_url(self.year - 1), action="observe"))
        for year, content in ((self.year, current), (self.year + 1, following)):
            if content is None:
                continue
            self.remote[year] = content
            if year > self.year:
                observed.append(dict(year=year, releasedOn=f"{year + 2}-04-01", notices=[], last_modified=None))
            observed[-1].update(etag='"new"', size_bytes=len(content))
            candidates.append(observed[-1] | dict(source_url=observer.archive_url(year), action="download"))
            if content == data:
                continue
            retained = station.RAW / "revisions" / str(active["years"][-1]) / active["archiveSha256"]
            self.files[str(retained / "manifest.json")] = json_bytes(active)
            self.files[str(retained / active["archive"])] = data
            active = manifest(active, year, content, observed[-1]["releasedOn"])
            data = content
            self.files[str(station.RAW / active["archive"])] = content
            self.files[str(station.MANIFEST)] = json_bytes(active)
        self.plan = dict(changed=True, acceptedYear=self.year, latestYear=active["years"][-1],
                         candidates=candidates, observed=observed, activeArchiveSha256=self.before["archiveSha256"])
        self.plan["revision"] = observer.revision_for(self.plan)
        self.files[str(station.OBSERVATION)] = json_bytes(dict(activeArchiveSha256=active["archiveSha256"],
                                                               archives=observed))

    def changes(self):
        return station.changes(self.root, "tree", sorted(self.files), self.git, self.doc)

    def verify(self, rows):
        return station.verify_official(self.root, "tree", sorted(self.files), self.git, self.plan, rows)

    def test_year_matches_edition_not_the_file_code_and_rejects_wrong_terms(self):
        self.assertEqual(self.first["period"], str(self.year))
        self.assertEqual(station.TERMS, observer.TERMS)
        self.assertTrue(station.valid_origin(self.first["url"]))
        for url in (self.first["url"] + "?file=x", self.first["url"].replace("/S12-", "/L01-")):
            self.assertFalse(station.valid_origin(url))
        for change in (dict(period=str(self.year + 1)), dict(name="alternate.zip"), dict(originalName=False),
                       dict(part="other"), dict(sourceBytes=observer.MAX_DOWNLOAD + 1), dict(path="../alternate.zip")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                station.validate(self.first | change)
        for change in (dict(terms="other"), dict(license="other"), dict(specification="other"),
                       dict(archiveSource=observer.archive_url(self.year - 1))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                station.adopted(lambda _: self.before | change)

    def test_old_observation_only_needs_no_official_zip(self):
        self.propose(earlier=True)
        self.assertEqual(self.changes(), ([], []))
        self.assertEqual(self.verify([]), 0)
        self.pages.assert_not_called()
        self.download.assert_not_called()

    def test_current_header_change_rechecks_even_an_unchanged_zip(self):
        self.propose(current=self.old)
        self.assertEqual(self.changes(), ([], []))
        self.assertEqual(self.verify([]), 1)
        self.remote[self.year] = b"replaced"
        with self.assertRaises(RetrySource):
            self.verify([])

    def test_correction_and_new_year_preserve_intermediate_edition_and_strip_every_zip(self):
        self.propose(current=b"correction", following=b"next year", earlier=True)
        rows, originals = self.changes()
        self.assertEqual([(r["period"], r["revision"], r["assetId"]) for r in rows],
                         [(str(self.year), 2, None), (str(self.year + 1), 1, None)])
        self.assertEqual(len(originals), 4)
        self.assertEqual(originals, sorted(name for name in self.files if name.endswith(".zip")))
        self.assertEqual(self.verify(rows), 2)
        self.assertEqual([call.args[0]["year"] for call in self.download.call_args_list], [self.year, self.year + 1])
        for name, data in self.files.items():
            if name.endswith(".json"):
                destination = self.root / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data)
        records = [self.first, rows[0] | {"assetId": 11}, rows[1] | {"assetId": 12}]
        items = station.adopted(lambda p: read(self.root, p))
        restored = list(station.placements(self.root, {"records": records}, items))
        self.assertEqual(len({r["path"] for r in restored}), 3)
        self.assertEqual(restored[-1]["path"], rows[-1]["path"])
        for old in restored[:2]:
            self.assertIn(f"/revisions/{self.year}/{old['sha256']}/", old["path"])
        (self.root / restored[1]["path"]).with_name("manifest.json").write_bytes(json_bytes(self.before))
        with self.assertRaises(ValueError):
            list(station.placements(self.root, {"records": records}, items))

    def test_pending_revision_never_becomes_the_active_input(self):
        self.propose(current=b"revised")
        rows, originals = self.changes()
        self.assertEqual((len(rows), len(originals), self.verify(rows)), (1, 2, 1))
        pending = rows[0] | {"assetId": 11}
        self.doc["records"].append(pending)
        current, extra = station.placements(self.root, self.doc, self.items)
        self.assertEqual(current, self.first)
        self.assertTrue(extra["path"].startswith("archive-only/station-passengers/"))
        with self.assertRaises(ManualReview):
            self.changes()
        with self.assertRaises(ValueError):
            station.reconcile({"records": [pending]}, self.items)

    def test_earlier_accepted_bytes_cannot_replace_the_latest_correction(self):
        self.propose(current=b"correction")
        rows, _ = self.changes()
        self.doc["records"].append(rows[0] | {"assetId": 11})
        self.before = json.loads(self.files[str(station.MANIFEST)])
        self.baseline = json.loads(self.files[str(station.OBSERVATION)])
        for path in (station.MANIFEST, station.OBSERVATION):
            (self.root / path).write_bytes(self.files[str(path)])
        self.old = b"correction"
        self.propose(current=b"original")
        with self.assertRaisesRegex(ManualReview, "previous S12"):
            self.changes()
        self.download.assert_not_called()

    def test_approved_station_selection_and_existing_observations_are_not_editable(self):
        self.propose(current=b"correction", following=b"following")
        for name in [p for p in self.files if p.endswith("/manifest.json")]:
            edited = json.loads(self.files[name]) | {"stations": []}
            with self.subTest(name=name), patch.dict(self.files, {name: json_bytes(edited)}), self.assertRaises(ValueError):
                self.changes()
        self.propose(earlier=True)
        self.files["data/published/station-directory/current.json"] = b"{}"
        with self.assertRaises(ValueError):
            self.changes()

    def test_unrelated_or_tampered_copies_never_reach_publication(self):
        self.propose(current=b"correction", following=b"following")
        for name in [path for path in self.files if path.endswith(".zip") or path.endswith("/manifest.json")]:
            with self.subTest(name=name), patch.dict(self.files, {name: b"{}"}), self.assertRaises((ValueError, KeyError)):
                self.changes()
        for path in [name for name in self.files if name.endswith(".zip")]:
            with self.subTest(path=path), patch.dict(self.files), self.assertRaises(ValueError):
                del self.files[path]
                self.changes()
        self.files[str(station.RAW / "S12-99_GML.zip")] = b"extra"
        with self.assertRaises(ValueError):
            self.changes()
        self.download.assert_not_called()

    def test_cannot_publish_a_future_edition_even_if_the_download_is_available(self):
        notice = {"field": "releasedOn", "date": "2030-05-17"}
        with self.assertRaisesRegex(ValueError, "invalid S12 release date"):
            station.validate(self.first | {"notice": notice})

    def test_fresh_year_is_bound_to_checked_size_url_and_release(self):
        self.propose(following=b"new")
        rows, originals = self.changes()
        self.assertEqual((len(rows), len(originals), rows[0]["revision"]), (1, 2, 1))
        self.assertEqual(self.verify(rows), 1)
        self.download.reset_mock()
        with patch.dict(self.plan, revision="0" * 64), self.assertRaises(ValueError):
            self.verify(rows)
        with patch.dict(self.files, {str(station.OBSERVATION): b"{}"}), self.assertRaises(ValueError):
            self.verify(rows)
        for key, value in (("source_url", observer.archive_url(self.year)), ("size_bytes", 1), ("action", "observe")):
            with self.subTest(key=key), patch.dict(self.plan["candidates"][0], {key: value}), self.assertRaises(ValueError):
                self.plan["revision"] = observer.revision_for(self.plan)
                self.verify(rows)
        self.plan["revision"] = observer.revision_for(self.plan)
        self.details[observer.catalog_url(self.year + 1)] = detail(self.year + 1, terms="転載不可")
        with self.assertRaises(ManualReview):
            self.verify(rows)
        self.download.assert_not_called()

    def test_preparation_selects_stations_for_active_land_and_changed_downloads(self):
        source = station.SOURCE
        self.assertEqual(restore.sources_for(["land-station"]), {source})
        for changed, expected in ((2024, set()), (2025, {source})):
            plan = {"latest_year": 2025, "candidates": [{"year": changed}]}
            self.assertEqual(restore.preparation("land-prices", plan), expected)
        self.propose(earlier=True)
        self.assertEqual(restore.preparation(source, self.plan), set())
        self.propose(earlier=True, current=self.old)
        self.assertEqual(restore.preparation(source, self.plan), {source})

    def test_shared_verification_and_receipts_recover_two_lost_upload_replies(self):
        source = station.SOURCE
        self.enterContext(patch.dict(TABLES, {source: TABLES[source]}, clear=True))
        target = archive.targets(ROOT)[source]
        server = Fixture(self.root / "server", target)
        server.body = station.TERMS
        self.first["assetId"] = server.seed(archive.blob(self.first).name, archive.label(source, self.first),
                                            self.old)["id"]
        self.doc.update(source=source, tag=target.tag, terms=station.TERMS)
        for path, content in ((ledger(source), json_bytes(self.doc)),
                              (Path("data/archive/groups.json"), (ROOT / "data/archive/groups.json").read_bytes()),
                              (archive.CREDITS / (target.tag + ".md"), server.body.encode())):
            dest = self.root / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)

        self.propose(current=b"corrected", following=b"next year")
        checked = self.root / "checked"
        base, paths = "a" * 40, sorted(self.files)

        def git(*args):
            return base.encode() if args == ("rev-parse", "HEAD") else self.git(*args)

        def client(selected, *args):
            self.assertEqual(selected, target)
            return server.client(*args)

        self.enterContext(patch.object(pr, "git", git))
        self.enterContext(patch.object(pr, "patch_tree", return_value=("tree", paths)))
        self.enterContext(patch("table_updates.time.sleep"))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.assertEqual(updates.verify(self.root, source, base, None, checked, self.plan, self.plan["revision"]), 2)
        rows, originals = proposal.changes(self.root, source, "tree", paths, git)
        self.assertEqual((len(rows), len(originals)), (2, 4))
        self.assertEqual(read(checked, Path("verified.json"))["records"], rows)
        server.fault = "timeout"
        result = updates.append(self.root, source, rows, "tree", checked, client)
        server.fault = None
        self.assertEqual(updates.append(self.root, source, rows, "tree", checked, client), result)
        self.assertEqual(len(server.writes), 2)
        self.assertEqual([r["assetId"] for r in result["records"]], [2001, 2002, 2003])

    def test_retry_after_same_size_replacement_prepares_the_new_zip(self):
        from find_source_patch import for_collection

        self.propose(current=b"new version A")
        stale, _ = self.changes()
        revision = self.plan["revision"]
        self.remote[self.year] = b"new version B"
        with self.assertRaises(RetrySource):
            self.verify(stale)
        with patch("find_source_patch.github_api") as api:
            result = for_collection(station.SOURCE, revision, "a" * 40, "own/data")
            self.assertIsNone(result["artifact_id"])
            api.assert_not_called()
        self.propose(current=self.remote[self.year])
        self.assertEqual(revision, self.plan["revision"])
        fresh, _ = self.changes()
        self.assertNotEqual(fresh[0]["sha256"], stale[0]["sha256"])
        self.assertEqual(self.verify(fresh), 1)

    def test_remote_replacement_of_the_intermediate_zip_is_not_skipped(self):
        self.propose(current=b"correction", following=b"next year")
        rows, _ = self.changes()
        self.remote[self.year] = b"tampered!!"
        with self.assertRaises(RetrySource):
            self.verify(rows)
        self.assertEqual(self.download.call_count, 1)


if __name__ == "__main__":
    unittest.main()
