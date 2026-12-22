"""An exact name in a news index is a review lead, never an approval."""

import json
from pathlib import Path
import sys
import unittest
from copy import deepcopy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from observatory import projects
from observatory.catalog import FEEDS
from observatory.contracts import check_fact
from observatory.inputs import Reader


def capture(text, month):
    feed = FEEDS["mitsui-project-news"]
    date = f"2026-{month:02}-01"
    _, rows = projects.signals([(date, feed.index + f"2026/{month:02}01/", text)], Reader(feed.roots))
    row = rows[0]
    check_fact("mitsui-project-news", "discovery", row)
    return row


class Announcements(unittest.TestCase):
    def test_flags_are_non_executable_and_contain_no_publication_text(self):
        row = capture("「月見駅再開発事業」開業延期のお知らせ", 5)
        self.assertNotIn("月見", json.dumps(row, ensure_ascii=False))
        self.assertTrue(row["review"]["terms"])
        self.assertEqual(row["status"], "candidate")
        for invalid in ({"terms": ["月見"], "flags": []},
                        {"terms": [], "flags": ["completed"]},
                        {"terms": ["a" * 64] * 2, "flags": []},
                        {"terms": [], "flags": [], "title": "leak"}):
            with self.assertRaises(ValueError):
                check_fact("mitsui-project-news", "discovery", {**row, "review": invalid})

    def test_nearby_and_non_construction_announcements_are_not_a_project_match(self):
        from observatory.announcements import compare
        rows = [capture(t, i) for i,t in enumerate((
            "「月見駅再開発事業基本計画」を策定",
            "「月見駅再開発事業」に近接した住宅を供用開始",
            "インド共和国での住宅開発計画",
            "地域アプリによる商業地区のまちづくりに向けた連携協定を締結",
        ), 1)]
        data = compare(rows, {"site:a": {"title": "月見駅再開発事業"}})
        self.assertEqual(data[0]["officialRecordCandidates"], ["site:a"])
        for r in data[1:]:
            self.assertEqual(r["officialRecordCandidates"], [])
            self.assertFalse(r["relatedNotices"])
            self.assertTrue(r["contextFlags"])
        self.assertNotIn("projectCount", data[0])

    def test_announced_opening_and_delay_match_only_by_direct_name(self):
        from observatory.announcements import compare
        rows = [
            capture("地区の歴史的建設物を活用した店舗MachiCaféが春に開業予定", 1),
            capture("MachiCaféの開業延期を発表・隣の「白山駅再開発事業」も見直し", 2),
            capture("「白山駅再開発事業」の工事に着工", 3),
        ]
        # All three are notices. The middle notice is not a bridge between the two projects.
        data = compare(rows, {})
        self.assertEqual([len(row["relatedNotices"]) for row in data], [1, 2, 1])
        self.assertEqual(data[1]["noticeType"], "delay_mentioned")
        self.assertEqual(data[0]["noticeType"], "plan_mentioned")
        self.assertEqual(data[0]["relatedNotices"][0]["url"], rows[1]["url"])
        self.assertEqual(data[0]["relatedNotices"][0]["noticeType"], "delay_mentioned")
        self.assertFalse(any("confirmed" in row for row in data))

    def test_registration_history_tracks_changed_headlines_and_relistings_only(self):
        from observatory.announcements import history
        a = capture("「令和駅再開発事業」開業予定", 1)
        b = {**a, "titleHash": "b" * 64, "signals": ["delay"]}
        editions = [('2026-01-01',[a]), ('2026-01-02',[a]), ('2026-01-03',[b]),
                    ('2026-01-04',[]),('2026-01-05',[]),('2026-01-06',[b])]
        snapshots = deepcopy(editions)
        row, = history(editions)
        self.assertEqual([x["event"] for x in row["events"]], ["first_record", "revision", "not_observed", "observed_again"])
        self.assertTrue(row["seenInLatest"])
        self.assertEqual(row["firstRecorded"], "2026-01-01")
        self.assertEqual(row["lastRecorded"], "2026-01-06")
        self.assertEqual(snapshots, editions)
        absent, = history(editions[:-1])
        self.assertFalse(absent["seenInLatest"])
        self.assertEqual(absent["lastRecorded"], "2026-01-03")
        self.assertEqual(absent["status"], "candidate")

    def test_unquoted_official_prefix_does_not_merge_similarly_named_projects(self):
        from observatory.announcements import compare
        name = "青葉駅南地区第一種市街地再開発事業"
        other = name.replace("第一種", "第二種")
        entries = [capture(name + "に着工", 3), capture(other + "に着工", 5)]
        first, second = compare(entries, {"site:007": {"title": name}})
        self.assertEqual(first["officialRecordCandidates"], ["site:007"])
        self.assertFalse(second["officialRecordCandidates"])
        self.assertEqual(first["relatedNotices"], [])

    def test_reclassifying_the_same_capture_is_not_a_new_publication(self):
        from observatory.quality import describe_change
        from observatory.announcements import history
        code = "mitsui-project-news"
        facts = json.loads((ROOT / "data/published" / code / "current.json").read_bytes())
        prior = deepcopy(facts)
        for r in prior["rows"]:
            r.pop("review", None)
        self.assertIn("分類", "".join(describe_change(code, prior, facts)))
        for item in history([("a",prior["rows"]), ("a",facts["rows"])]):
            self.assertEqual(len(item["events"]), 1)

    def test_generic_labels_and_slogans_cannot_link_sites_in_different_regions(self):
        from observatory.announcements import compare
        for quoted in ("次世代基幹物流施設", "魅力的で、持続可能なまちづくり", "複合商業施設"):
            rows = [capture(f"{area}初「{quoted}」開発計画", month)
                    for month, area in enumerate(("北関東", "近畿"), 1)]
            for row in compare(rows, {}):
                self.assertFalse(row["relatedNotices"])

    def test_inventory_does_not_join_to_a_single_ambiguous_project(self):
        from observatory.announcements import compare
        row = capture("「令和駅再開発事業」の着工", 3)
        ambiguous = {"site:1": {"title": "令和駅再開発事業"}, "site:2": {"title": "令和駅再開発事業"}}
        a, = compare([row], ambiguous)
        self.assertEqual(a["officialRecordCandidates"], ["site:1", "site:2"])
        self.assertEqual(a["status"], "candidate")
