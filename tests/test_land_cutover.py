"""Use only disposable Git repositories and a simulated HTTP endpoint."""
from contextlib import chdir
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import land_archive as archive
import land_restore as restore
import land_sources as sources
import land_updates as updates
from land_release_fixture import Fixture
from source_update_errors import ManualReview, RetrySource
from source_update_pr import UpdateError, git, patch_tree, sha, validate_paths


def write(root, filename, obj):
    path = root / filename
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(obj), encoding="utf-8")


def edition(series, body, year=2023):
    digest = sha256(body).hexdigest()
    stem = f"{series}-{year%100:02}_GML"
    url = f"https://nlftp.mlit.go.jp/ksj/gml/data/{series}/{stem[:6]}/{stem}.zip"
    if series == "L01":
        return dict(year=year, valuation_date=f"{year}-01-01", file=stem + ".zip", size_bytes=len(body),
                    source_url=url, sha256=digest)
    return dict(year=year, asOf=f"{year}-07-01", file=f"{stem}-{digest[:12]}.zip",
                archiveBytes=len(body), archiveSource=url, archiveSha256=digest)


def terms(item, year):
    return f"https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-{item['series']}-{year}.html", archive.CC


class LandStorageTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.root = self.work / "repo"
        self.root.mkdir()
        self.enterContext(chdir(self.root))
        self.store = Fixture(self.work / "release", archive.LAND)
        self.enterContext(patch("release_download.build_opener", return_value=self.store))
        self.enterContext(patch("release_download.time.sleep"))
        self.store.body = "credit"
        self.payload = {"L01": b"first", "L02": b"other"}
        (self.root / "docs").mkdir()
        (self.root / "docs/land-sources.md").write_text("credit\n")
        write(self.root, "data/archive/groups.json", {archive.LAND.tag: {
            "title": archive.LAND.title, "sources": list(sources.SERIES)}})
        write(self.root, sources.L01 / "historical/manifest.json", {"archives": []})
        for series, payload in self.payload.items():
            self.revise(series, payload)
        self.items = sources.manifests(self.root)
        for item in self.items:
            catalog, license_url = terms(item, 2023)
            row = dict(item, revision=1, catalog=catalog, license=license_url, publisherNotice=None,
                       retrievedOn="2023-10-01", reviewedOn="2023-10-01", verifiedAt=None)
            number = self.store.seed(archive.blob(item).name, archive.label(row), self.payload[item["series"]])["id"]
            write(self.root, f"data/archive/{item['series']}.json", dict(
                tag=archive.LAND.tag, releaseId=archive.LAND.releaseId, records=[dict(row, assetId=number)]))
        self.records = archive.index(self.root)
        self.verified = self.work / "sealed"
        self.patch = self.work / "data.patch"
        self.git_dir()

    def git_dir(self):
        git("init", "-q")
        git("config", "user.name", "fixture")
        git("config", "user.email", "fixture@example.invalid")
        git("add", ".")
        git("commit", "-qm", "adopted")
        self.base = sha(git("rev-parse", "HEAD"))

    def revise(self, series, content, *, following=False):
        annual = [edition(series, self.payload[series])] if following else []
        current = edition(series, content, 2024 if following else 2023)
        if series == "L01":
            write(self.root, sources.L01 / "manifest.json", {"archives": [*annual, current]})
        else:
            write(self.root, sources.L02 / "manifest.json", current)
            write(self.root, sources.L02 / "history-manifest.json", {"sources": [*annual, current]})

    def build(self, name, body=b"second", *, following=False, fetch=None, license_check=terms):
        series = sources.SERIES[name]
        self.revise(series, body, following=following)
        self.patch.write_bytes(git("diff", "--binary", "--full-index"))
        git("restore", "--", "data/raw")
        updates.verify(self.root, name, self.base, self.patch, self.verified,
                       fetch=fetch or (lambda item, path: path.write_bytes(body)), terms=license_check)
        return patch_tree(name, self.base, self.patch)[0]

    def bind(self, name, tree):
        env = dict(GITHUB_REPOSITORY=archive.LAND.repository, GITHUB_REF="refs/heads/main", GH_TOKEN="fixture-only",
                   RUNNER_TEMP=str(self.work))
        with (patch.dict(os.environ, env), patch.object(updates, "ROOT", self.root),
              patch.object(updates, "GitHub", side_effect=lambda token, permit:
                           self.store.client(*permit[1:]) if permit else self.store.client())):
            return updates.finalize(name, tree, git, sha)

    def test_correction_then_same_patch_only_appends_once(self):
        name = sources.L01.name
        tree = self.build(name)
        self.verified.rename(self.work / "verified-land")
        self.store.fault = "timeout"
        bound = self.bind(name, tree)
        self.assertNotEqual(tree, bound)
        self.assertEqual(bound, self.bind(name, tree))
        self.assertEqual(len(self.store.writes), 1)
        self.assertEqual(self.store.assets[-1]["label"], "2023/地価公示/L01-23_GML.zip|r2")
        self.assertEqual(self.store.assets[-1]["name"], sha256(b"second").hexdigest() + ".zip")
        path = "data/archive/L01.json"
        self.assertEqual(set(validate_paths(name, self.base, bound, allow_receipt=True)),
                         {path, "data/raw/land-prices/manifest.json"})
        with self.assertRaises(UpdateError):
            validate_paths(name, self.base, bound)
        original = json.loads(git("show", self.base + ":" + path))["records"]
        booked = json.loads(git("show", bound + ":" + path))["records"]
        self.assertEqual(booked[:-1], original)
        self.assertEqual(booked[-1]["assetId"], self.store.assets[-1]["id"])
        self.assertEqual(git("status", "--porcelain"), b"")
        # Model acceptance in this local fixture only.
        git("read-tree", "--reset", "-u", bound)
        with self.assertRaisesRegex(ManualReview, "returned to stored r1"):
            archive.reject_reversion(self.root, "L01", 2023, sha256(b"first").hexdigest())
        self.assertEqual(len(self.store.assets), 3)
        # A second revision on disk must not mask an explicitly requested first revision.
        first = booked[0]
        local = self.root / first["path"]
        local.write_bytes(b"second")
        requests = restore.resolve(self.root, [first], archive.index(self.root))
        earlier = self.work / "earlier"
        restore.restore(self.root, earlier, requests, transport=self.store.client())
        self.assertEqual((earlier / first["path"]).read_bytes(), b"first")
        self.assertEqual(local.read_bytes(), b"second")

    def test_new_year_shares_the_release_and_omits_revision_suffix(self):
        tree = self.build(sources.L02.name, following=True)
        self.verified.rename(self.work / "verified-land")
        bound = self.bind(sources.L02.name, tree)
        self.assertEqual(self.store.assets[-1]["label"], "2024/都道府県地価調査/L02-24_GML.zip")
        self.assertEqual(git("diff", "--name-only", tree, bound), b"data/archive/L02.json\n")
        self.assertNotIn(b".zip", git("diff", "--name-only", self.base, bound))
        # Retain the receipt alone. Re-proposing the same new year must not create r2.
        path = "data/archive/L02.json"
        write(self.root, path, json.loads(git("show", bound + ":" + path)))
        with self.assertRaisesRegex(ManualReview, "returned to stored r1"):
            updates.candidates(self.root, sources.L02.name, tree, git)

    def test_same_content_metadata_only_does_not_call_storage(self):
        manifest = sources.L02 / "history-manifest.json"
        original = archive.read(self.root, manifest)
        original["sources"][0]["archiveEtag"] = "changed"
        write(self.root, manifest, original)
        self.patch.write_bytes(git("diff"))
        git("restore", "--", "data/raw")
        updates.verify(self.root, sources.L02.name, self.base, self.patch, self.verified,
                       fetch=lambda *args: self.fail(), terms=lambda *a: self.fail())
        self.verified.rename(self.work / "verified-land")
        tree, _ = patch_tree(sources.L02.name, self.base, self.patch)
        self.assertEqual(tree, self.bind(sources.L02.name, tree))
        self.assertFalse(self.store.calls)

    def test_changed_url_suspicious_terms_and_changed_official_content_are_blocked(self):
        for mode in ("terms", "mismatch"):
            self.verified = self.work / mode
            def restricted(*_):
                raise ManualReview("terms changed")
            with self.subTest(mode=mode), self.assertRaises(ManualReview if mode == "terms" else RetrySource):
                self.build(sources.L01.name, license_check=restricted if mode == "terms" else terms,
                           fetch=lambda _, path: path.write_bytes(b"swapped"))
            self.assertFalse((self.verified / "verified.json").exists())
        with self.assertRaisesRegex(ValueError, "upstream"):
            sources.entry("L01", dict(edition("L01", b"x"), source_url="https://other.invalid"), sources.L01)
        self.assertFalse(self.store.writes)

    def test_prepared_patch_never_supplies_receipts_or_old_zip_directories(self):
        for path in ("data/archive/L01.json", "data/archive/L01.json.bak",
                     "data/derived/land-prices/data.zip", "data/raw/land-prices/L01-24_GML.zip", "data/raw/land-prices/revisions/2023/a/manifest.json"):
            with self.subTest(path=path):
                write(self.root, path, {})
                git("add", str(path))
                self.patch.write_bytes(git("diff", "--cached", "--binary"))
                with self.assertRaises(UpdateError):
                    patch_tree(sources.L01.name, self.base, self.patch)
                git("restore", "--staged", "--", path)

    def test_unresolved_proposal_and_changed_proof_do_not_publish(self):
        source = sources.L01.name
        tree = self.build(source)
        self.verified.rename(self.work / "verified-land")
        self.store.body = "changed"
        with self.assertRaisesRegex(ValueError, "attribution"):
            self.bind(source, tree)
        self.store.body = "credit"
        self.store.seed("another.zip", "2023/地価公示/L01-23_GML.zip|r2", b"unresolved")
        with self.assertRaisesRegex(ValueError, "unresolved"):
            self.bind(source, tree)
        next((self.work / "verified-land").glob("*.zip")).write_bytes(b"swapped")
        with self.assertRaisesRegex(ValueError, "verified land ZIP"):
            self.bind(source, tree)
        self.assertFalse(self.store.writes)

    def test_separate_year_is_independent_of_an_unadopted_upload(self):
        tree = self.build(sources.L01.name, following=True)
        self.verified.rename(self.work / "verified-land")
        self.store.seed("previous.zip", "2023/地価公示/L01-23_GML.zip|r2", b"pending")
        self.bind(sources.L01.name, tree)
        self.assertEqual(len(self.store.writes), 1)

    def test_restore_commits_only_a_complete_batch_and_refuses_any_replacement(self):
        files = restore.resolve(self.root, self.items, self.records)
        destination = self.work / "restored"
        second = self.store.folder / str(files[-1]["assetId"])
        body = second.read_bytes()
        for fault in (b"", body[::-1], body + b"x"):
            second.write_bytes(fault)
            with self.assertRaises(ValueError):
                restore.restore(self.root, destination, files, transport=self.store.client())
            self.assertFalse(destination.exists())
        second.write_bytes(body)
        restore.restore(self.root, destination, files, transport=self.store.client())
        for item in self.items:
            self.assertEqual((destination / item["path"]).read_bytes(), self.payload[item["series"]])
        with self.assertRaises(ValueError):
            restore.restore(self.root, destination, files, transport=self.store.client())
        conflict = self.root / self.items[-1]["path"]
        conflict.parent.mkdir(exist_ok=True, parents=True)
        conflict.write_bytes(b"conflict")
        with self.assertRaisesRegex(ValueError, "different ZIP"):
            restore.install(self.root, files, transport=self.store.client())
        self.assertFalse((self.root / self.items[0]["path"]).exists())
        self.assertEqual(conflict.read_bytes(), b"conflict")

    def test_cache_and_index_must_match_even_offline(self):
        cache = self.work / "cache"
        cache.mkdir()
        with self.assertRaisesRegex(ValueError, "offline ZIP"):
            restore.resolve(self.root, self.items, self.records, cache=cache, offline=True)
        for item in self.items:
            (cache / archive.blob(item).name).write_bytes(self.payload[item["series"]])
        files = restore.resolve(self.root, self.items, self.records, cache=cache)
        self.assertEqual({r["storage"] for r in files}, {"cache"})
        restore.install(self.root, files, cache=cache)
        self.assertEqual({r["storage"] for r in restore.resolve(self.root, self.items, self.records)}, {"local"})
        with self.assertRaisesRegex(ValueError, "unregistered"):
            restore.resolve(self.root, self.items, {})
        restore.verify_checkout(self.root, self.records, self.base)
        first = self.items[0]
        git("add", first["path"])
        with self.assertRaisesRegex(ValueError, "ZIP"):
            restore.verify_checkout(self.root, self.records, self.base)
        git("restore", "--staged", first["path"])
        self.records[archive.key(first)]["assetId"] += 9000
        with self.assertRaisesRegex(ValueError, "history"):
            restore.verify_checkout(self.root, self.records, self.base)


class ScopeTests(unittest.TestCase):
    def test_collection_scope_and_separation_from_parser_repairs(self):
        from repair_plan import modules
        items = sources.manifests(sources.ROOT)
        for name, series in sources.SERIES.items():
            self.assertEqual(restore.preparation(items, name, {}), [x for x in items if x["series"] == series])
            self.assertFalse({"land_updates", "release_assets", "land_restore", "land_redistribution"} & modules(name))
        roads = restore.preparation(items, "appraisal-roads", {"candidate": {"year": 2023}})
        self.assertEqual([(r["series"], r["date"]) for r in roads], [("L01", "2023-01-01")])
        with self.assertRaises(ValueError):
            restore.preparation(items, "appraisal-roads", {"candidate": {"year": 1900}})

    def test_only_selected_inputs_are_required(self):
        items = sources.manifests(sources.ROOT)
        self.assertEqual(restore.selected(items, ["retail-rent"]), [])
        self.assertEqual(len(restore.selected(items, ["land-station"])), 1)
        self.assertEqual({x["series"] for x in restore.selected(items, ["land-prices"])}, {"L01"})
        self.assertEqual(len(restore.selected(items, ["prefecture-land-price-survey"])), 1)
        fixtures = restore.selected(items, [], include_tests=True)
        self.assertLess(len(fixtures), len(items))
        self.assertTrue({2018, 2026} <= {int(i["date"][:4]) for i in fixtures if i["series"] == "L02"})
        self.assertFalse(any(i["date"] < "2026-01-01" for i in fixtures if i["series"] == "L01"))
