from collections import Counter
from datetime import timedelta
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import project_collection_schedule as schedule
from project_sources import COLLECTOR_DOMAINS, PROJECT_SOURCES, collector_domains, verify_collector_urls


NOTICE = "nagoya-planning-notices"
RAIL = "tokyo-yurakucho-progress"
REF = "refs/heads/main"


NOW = schedule.timestamp("2026-12-11T09:13:00Z")


def marker(source, time, ref=REF, run=123, outcome="success"):
    return {"key": f"project-collection-{outcome}-v1-{source}-{run}-1",
            "ref": ref, "created_at": time.isoformat()}


class ScheduleTest(unittest.TestCase):
    def test_manual_history_can_target_just_the_city_notice_list(self):
        target = "osaka-city-retail-inspections"
        workflow = (SCRIPTS.parent / ".github/workflows/collect-project-history.yml").read_text()
        self.assertIn("history_only: true", workflow)
        self.assertIn("source: ${{ inputs.source }}", workflow)
        self.assertEqual(schedule.selected_sources("history", target), [target])
        self.assertIn(target, schedule.selected_sources("history", None))
        with self.assertRaises(ValueError):
            schedule.selected_sources("history", NOTICE)
        with self.assertRaises(ValueError):
            schedule.selected_sources("discovery", target)

    def test_source_family_coverage_and_balanced_bootstrap(self):
        import collect_development_discovery as discovery
        import collect_project_history as history

        self.assertEqual(set(schedule.DISCOVERY_SOURCES), set(discovery.SOURCES))
        self.assertEqual(schedule.HISTORY_SOURCES, set(history.SOURCES))
        self.assertEqual(Counter(schedule.BOOTSTRAP_PHASES.values()),
                         dict.fromkeys(range(10), 2))
        domain_slots = {(COLLECTOR_DOMAINS[key], phase) for key, phase in schedule.BOOTSTRAP_PHASES.items()}
        self.assertEqual(len(domain_slots), len(COLLECTOR_DOMAINS))
        publishers = set()
        hosts = set()
        specs = discovery.SOURCES | history.SOURCES
        for source, phase in schedule.BOOTSTRAP_PHASES.items():
            with self.subTest(source=source):
                self.assertIn(phase, range(schedule.BOOTSTRAP_TICKS))
                publisher_slot = (specs[source]["publisher"], phase)
                host_slot = (urlsplit(specs[source]["url"]).netloc, phase)
                self.assertNotIn(publisher_slot, publishers)
                self.assertNotIn(host_slot, hosts)
                publishers.add(publisher_slot)
                hosts.add(host_slot)

    def test_registered_domains_match_live_adapters_and_reject_lookalikes(self):
        import collect_development_discovery as discovery
        import collect_project_history as history

        specs = discovery.SOURCES | history.SOURCES
        verify_collector_urls(specs)
        self.assertEqual((len(PROJECT_SOURCES), len(COLLECTOR_DOMAINS)), (13, 20))
        tokyo = PROJECT_SOURCES["metro.tokyo.lg.jp"]
        self.assertEqual(set(tokyo.collectors), {"tokyo-eia", "tokyo-planning-council"})
        self.assertEqual(len({urlsplit(specs[key]["url"]).hostname for key in tokyo.collectors}), 2)
        with self.assertRaisesRegex(ValueError, "Duplicate project collector"):
            collector_domains({**PROJECT_SOURCES, "duplicate.example": tokyo})
        with self.assertRaisesRegex(ValueError, "differ"):
            verify_collector_urls({**specs, "unknown": specs["tokyo-eia"]})
        for host in ("fakemetro.tokyo.lg.jp", "metro.tokyo.lg.jp.example", "city.koto.lg.jp"):
            with self.subTest(host=host), self.assertRaisesRegex(ValueError, "tokyo-eia"):
                verify_collector_urls({**specs, "tokyo-eia": {"url": f"https://{host}/"}})

    def test_same_domain_retries_only_failed_collector(self):
        success, failure = "tokyo-planning-council", "tokyo-eia"
        pages = [{"actions_caches": [marker(success, NOW), marker(failure, NOW, outcome="retry")]}]
        next_tick = NOW + schedule.TICK
        successes, attempted = schedule.cache_history(pages, REF, next_tick)
        due = schedule.due_sources([success, failure], successes, next_tick, attempted)
        self.assertEqual(due, [failure])
        plan = schedule.plan_summary(due, "due")
        self.assertIn("1出典・1収集対象", plan)
        self.assertIn(failure, plan)
        self.assertNotIn(success, plan)

    def test_summary_groups_the_flat_collector_matrix_without_changing_it(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / "summary.md"
            result = subprocess.check_output([
                sys.executable, "-B", str(SCRIPTS / "project_collection_schedule.py"),
                "--mode", "force", "--family", "all", "--summary", str(target),
            ])
            text = target.read_text()
        active = sorted(COLLECTOR_DOMAINS.keys() - schedule.PENDING_PROJECTS)
        self.assertEqual(json.loads(result), active)
        sites = {COLLECTOR_DOMAINS[key] for key in active}
        self.assertIn(f"今回 **{len(sites)}出典・{len(active)}収集対象**", text)
        self.assertIn("登録全体 13出典・20収集対象", text)
        self.assertEqual(text.count("metro.tokyo.lg.jp"), 1)
        self.assertIn("| 東京都 | `metro.tokyo.lg.jp` | `tokyo-eia`、`tokyo-planning-council` |", text)
        self.assertIn("| 横浜市 | `city.yokohama.lg.jp` | `yokohama-eia`、`yokohama-planning-inspections` |", text)
        self.assertIn("今回 **0出典・0収集対象**", schedule.plan_summary([], "due"))

    def test_zero_jobs_after_success(self):
        now = schedule.timestamp("2026-12-11T00:13:00Z")
        sources = schedule.selected_sources("all", None)
        self.assertEqual(schedule.due_sources(sources, dict.fromkeys(sources, now), now), [])

    def test_every_source_waits_157_hours_from_actual_last_success(self):
        last = schedule.timestamp("2026-12-28T16:57:49Z")
        deadline = last + timedelta(days=6, hours=13)
        for source in schedule.selected_sources("all", None):
            with self.subTest(source=source):
                self.assertEqual(schedule.due_sources([source], {source: last},
                                                      deadline - timedelta(microseconds=1)), [])
                self.assertEqual(schedule.due_sources([source], {source: last}, deadline), [source])

    def test_three_hour_ticks_and_manual_success_reset(self):
        sources = [NOTICE, RAIL]
        last = NOW
        successes = dict.fromkeys(sources, last)
        first_due = last + timedelta(hours=159)
        self.assertEqual(schedule.due_sources(sources, successes, first_due - schedule.TICK), [])
        self.assertEqual(schedule.due_sources(sources, successes, first_due), sources)
        successes[NOTICE] = first_due - timedelta(hours=1)
        self.assertEqual(schedule.due_sources(sources, successes, first_due), [RAIL])
        self.assertEqual(schedule.due_sources(sources, successes, first_due + schedule.TICK), [RAIL])

    def test_sources_without_markers_bootstrap_in_their_own_time_slot(self):
        ticks = [NOW + n * schedule.TICK for n in range(schedule.BOOTSTRAP_TICKS)]
        batches = [schedule.due_sources(sorted(schedule.BOOTSTRAP_PHASES), {}, t) for t in ticks]
        self.assertEqual(list(map(len, batches)), [2] * schedule.BOOTSTRAP_TICKS)
        self.assertEqual(sorted(s for batch in batches for s in batch), sorted(schedule.BOOTSTRAP_PHASES))
        for t, batch in zip(ticks, batches):
            delayed = t + timedelta(hours=2, minutes=59)
            self.assertEqual(schedule.due_sources(batch, {}, delayed), batch)

    def test_an_empty_tick_recovers_one_missed_pair_and_rechecks_under_lock(self):
        now = schedule.EPOCH + schedule.TICK * 3
        known = {s: now - timedelta(hours=4) for s, group in schedule.BOOTSTRAP_PHASES.items()
                 if group in {2, 3, 5}}
        sources = sorted(schedule.BOOTSTRAP_PHASES)
        first = ["nagoya-eia", "osaka-city-eia"]
        self.assertEqual(schedule.due_sources(sources, known, now), first)
        known[first[0]] = now + timedelta(minutes=1)
        check = now + timedelta(minutes=2)
        self.assertEqual(schedule.due_sources([first[0]], known, check), [])
        self.assertEqual(schedule.due_sources([first[1]], known, check), [first[1]])
        known[first[1]] = check
        self.assertEqual(schedule.due_sources(sources, known, check), [])
        self.assertEqual(schedule.due_sources(sources, known, now + schedule.TICK),
                         ["osaka-naniwasuji", "tokyo-planning-council"])

    def test_repeated_missed_windows_cannot_starve_unchecked_sources(self):
        now = NOW
        known = {}
        sources = sorted(schedule.BOOTSTRAP_PHASES)
        # A sparse trigger sees only some phases directly. Empty slots must catch the rest.
        for _ in range(schedule.BOOTSTRAP_TICKS):
            due = schedule.due_sources(sources, known, now)
            # With 10 phases, a sparse 18h trigger can cross 157h before all first checks finish.
            # Renewals must not block or consume the bootstrap pair.
            renewals = {source for source, last in known.items() if now >= last + schedule.CHECK_INTERVAL}
            self.assertEqual(set(due) & known.keys(), renewals)
            self.assertIn(len(set(due) - renewals), (1, 2))
            known.update(dict.fromkeys(due, now))
            now += 6 * schedule.TICK
        self.assertEqual(sorted(known), sources)
        self.assertEqual(set(schedule.due_sources(sources, known, now)),
                         {key for key, last in known.items() if now >= last + schedule.CHECK_INTERVAL})

    def test_backup_retries_both_failed_first_attempts_without_adding_a_second_pair(self):
        sources = sorted(schedule.BOOTSTRAP_PHASES)
        for offset in range(schedule.BOOTSTRAP_TICKS):
            start = NOW + schedule.TICK * offset
            pair = schedule.due_sources(sources, {}, start)
            pages = [{"actions_caches": [marker(source, start, outcome="retry") for source in pair]}]
            backup = start + timedelta(hours=2, minutes=30)
            successes, attempted = schedule.cache_history(pages, REF, backup)
            self.assertEqual(schedule.due_sources(sources, successes, backup, attempted), pair)
            next_tick = start + schedule.TICK
            successes, attempted = schedule.cache_history(pages, REF, next_tick)
            first_attempts = schedule.due_sources(sources, {}, next_tick)
            self.assertEqual(schedule.due_sources(sources, successes, next_tick, attempted),
                             sorted(pair + first_attempts))

    def test_retry_after_first_failure_and_no_reset_on_failed_manual_run(self):
        failure = marker(NOTICE, NOW, outcome="retry")
        successes, _ = schedule.cache_history([{"actions_caches": [failure]}], REF, NOW)
        for n in range(1, 8):
            self.assertEqual(schedule.due_sources([NOTICE], successes, NOW + n * schedule.TICK), [NOTICE])
        success = marker(NOTICE, NOW - timedelta(days=1), run=122)
        for entries in ([failure, success], [success, failure]):
            successes, _ = schedule.cache_history([{"actions_caches": entries}], REF, NOW)
            self.assertEqual(schedule.due_sources([NOTICE], successes, NOW), [])

    def test_cache_list_filters_ref_version_source_and_future_markers(self):
        now = NOW
        old = marker(RAIL, NOW - timedelta(days=7))
        recent = marker(RAIL, now - timedelta(hours=2), run=124)
        pages = [
            {"actions_caches": [
                recent, marker(RAIL, now, "refs/heads/fix"), marker(RAIL, now + schedule.TICK),
                {**recent, "key": recent["key"].replace("-v1-", "-v0-"), "created_at": now.isoformat()},
            ]},
            {"actions_caches": [old, marker("unknown-source", now)]},
        ]
        successes, _ = schedule.cache_history(pages, REF, now)
        self.assertEqual(successes, {RAIL: schedule.timestamp(recent["created_at"])})

    def test_force_cli_bypasses_time_cache_and_gh(self):
        result = subprocess.check_output([
            sys.executable, "-B", str(SCRIPTS / "project_collection_schedule.py"),
            "--mode", "force", "--family", "history", "--source", RAIL,
            "--now", "not a time", "--cache-pages", "missing.json",
        ])
        self.assertEqual(json.loads(result), [RAIL])

    def test_unknown_source_in_family_exits_nonzero(self):
        result = subprocess.run([
            sys.executable, "-B", str(SCRIPTS / "project_collection_schedule.py"),
            "--mode", "force", "--family", "discovery", "--source", RAIL,
        ], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertIn(b"Unknown discovery source", result.stderr)

    def test_due_cli_reads_slurped_file_and_emits_empty_array(self):
        now = NOW
        with TemporaryDirectory() as directory:
            file = Path(directory) / "pages.json"
            file.write_text(json.dumps([{"actions_caches": [marker(RAIL, now)]}]))
            result = subprocess.check_output([
                sys.executable, "-B", str(SCRIPTS / "project_collection_schedule.py"),
                "--mode", "due", "--family", "history", "--source", RAIL,
                "--ref", REF, "--now", now.isoformat(), "--cache-pages", str(file),
            ])
        self.assertEqual(json.loads(result), [])

    def test_cache_api_uses_default_ref_prefix_and_pagination(self):
        first_slot = schedule.EPOCH + schedule.BOOTSTRAP_PHASES[RAIL] * schedule.TICK
        argv = ["schedule", "--mode", "due", "--family", "history", "--source", RAIL,
                "--now", first_slot.isoformat()]
        pages = [
            {"total_count": 101, "actions_caches": [
                {**marker("unknown-source", first_slot, run=number), "id": number} for number in range(1, 101)
            ]},
            {"total_count": 101, "actions_caches": [{**marker(RAIL, first_slot), "id": 101}]},
        ]
        response = "\n".join(json.dumps(page) for page in pages).encode()
        with (
            patch.dict(schedule.os.environ, {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_REF": REF}),
            patch.object(sys, "argv", argv),
            patch.object(schedule.subprocess, "check_output", return_value=response) as gh,
            patch("builtins.print") as output,
        ):
            schedule.main()
        gh.assert_called_once_with([
            "gh", "api", "--method", "GET", "--paginate", "/repos/owner/repo/actions/caches",
            "--jq", "{total_count, actions_caches} | @json",
            "-f", f"ref={REF}", "-f", f"key={schedule.MARKER_PREFIX}",
            "-f", "sort=created_at", "-f", "direction=desc", "-F", "per_page=100",
        ], timeout=30)
        output.assert_called_once_with("[]")

    def test_cache_api_accepts_explicitly_empty_history(self):
        with (
            patch.dict(schedule.os.environ, {"GITHUB_REPOSITORY": "owner/repo"}),
            patch.object(schedule.subprocess, "check_output", return_value=b'{"total_count": 0, "actions_caches": []}\n'),
        ):
            self.assertEqual(schedule.read_cache_pages(REF), [{"total_count": 0, "actions_caches": []}])

    def test_cache_api_rejects_incomplete_or_shifting_pages(self):
        first = {"total_count": 101, "actions_caches": [{"id": number} for number in range(1, 101)]}
        cases = {
            "no response": [],
            "missing count": [{"actions_caches": []}],
            "missing page": [first],
            "missing entries": [first, {"total_count": 101, "actions_caches": []}],
            "changed count": [first, {"total_count": 102, "actions_caches": [{"id": 101}]}],
            "overlapping pages": [first, {"total_count": 101, "actions_caches": [{"id": 100}]}],
            "missing cache ID": [{"total_count": 1, "actions_caches": [{}]}],
        }
        with patch.dict(schedule.os.environ, {"GITHUB_REPOSITORY": "owner/repo"}):
            for name, pages in cases.items():
                response = "\n".join(json.dumps(page) for page in pages).encode()
                with (
                    self.subTest(name=name),
                    patch.object(schedule.subprocess, "check_output", return_value=response),
                    self.assertRaises(ValueError),
                ):
                    schedule.read_cache_pages(REF)

    def test_cache_api_failure_aborts_plan_without_json(self):
        argv = ["schedule", "--mode", "due", "--family", "all", "--ref", REF]
        with (
            patch.dict(schedule.os.environ, {"GITHUB_REPOSITORY": "owner/repo"}),
            patch.object(sys, "argv", argv),
            patch.object(schedule.subprocess, "check_output",
                         side_effect=subprocess.CalledProcessError(1, "gh")),
            patch("builtins.print") as output,
            patch.object(sys, "stderr"),
        ):
            with self.assertRaises(SystemExit):
                schedule.main()
        output.assert_not_called()


if __name__ == "__main__":
    unittest.main()
