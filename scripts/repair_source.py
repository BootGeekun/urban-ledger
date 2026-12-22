"""Confirm the fault against a fresh official document without importing a PR module."""

from pathlib import Path
from tempfile import TemporaryDirectory
import json

from collection_domains import pending
from data_admission import require
from discovery_fetch import official_fetch
from project_periods import SOURCE, periods, reversed_periods
from project_sources import COLLECTOR_DOMAINS
from repair_proposal import PARSER
from repair_sandbox import sandbox
from report_data_defect import observations, trusted_run


# Official HTML and facts are data files, never interpolated into test code.
CHECK = """
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, '/suite/scripts')
import discovery_aichi as parser


class OfficialPage(unittest.TestCase):
    def test_full_detail(self):
        url, facts = json.loads(Path('expected.json').read_bytes())
        actual = parser.extract_detail(parser.AICHI_EIA, url, Path('official.html').read_bytes())
        self.assertEqual(actual, facts)

    def test_dates_outside_probe(self):
        for year in range(2000, 2033):
            seeds = (str(year) + "年", "平成" + str(year-1988) + "年" if year < 2019 else
                     "令和" + ("元" if year == 2019 else str(year-2018)) + "年")
            for seed in seeds:
                text = f"１月２日 {year-1}年１２月３１日 {seed}５月７日〜６月３日"
                self.assertEqual(parser._dates(text), [f"{year-1}-12-31", f"{year}-05-07", f"{year}-06-03"])
        with self.assertRaises(ValueError):
            parser._dates("2025年1月1日から2月29日")
"""


def isolated_detail(code, url, page, facts):
    with TemporaryDirectory() as name:
        root = Path(name)
        (root / "scripts").mkdir()
        (root / "tests").mkdir()
        (root / PARSER).write_text(code, encoding="utf-8")
        (root / "tests/test_aichi_official.py").write_text(CHECK, encoding="utf-8")
        (root / "official.html").write_bytes(page)
        (root / "expected.json").write_text(json.dumps([url, facts]), encoding="utf-8")
        sandbox(root)


def source_case(prior, current, evidence):
    import discovery_aichi as parser

    bad = evidence.period
    broken = [(key, start, end) for key, start, end in periods(current) if end < start]
    require(len(broken) == evidence.occurrences and not reversed_periods(prior)
            and evidence.accepted_end is not None, "期間の照合根拠が不足しています")
    affected = {key[0] for key, _, _ in broken}
    require(len(affected) == 1, "複数の事業にまたがるため保留します")
    project, = affected
    for key, start, end in broken:
        accepted = [last for known, first, last in periods(prior) if known == key and first == start]
        require(all(key) and (start, end) == (bad.start, bad.end)
                and accepted == [evidence.accepted_end], "同じ手続の終了日を確定できません")

    def detail(record):
        row, = [row for row in record["projects"] if row["id"] == project]
        require(row["listed"] is True and row["trackUrl"] == row["detail"]["url"],
                "事業の掲載先が変わりました")
        return row["detail"]

    old, new = detail(prior), detail(current)
    url = parser._official_page(old["url"])
    require(url == old["url"] == new["url"] and parser._item_id("", url) == project,
            "事業と公式URLが一致しません")
    return url, new["facts"], old["facts"]


def confirm(evidence, changes):
    import discovery_aichi as parser

    require(SOURCE in COLLECTOR_DOMAINS and SOURCE not in pending(COLLECTOR_DOMAINS),
            "この資料は定期取得の承認待ちです")
    run_id, candidate = trusted_run()
    require((run_id, candidate.number, candidate.head) == (evidence.run, evidence.pr, evidence.head),
            "元の観測が更新されました")
    prior, records = observations(candidate)
    current, = records
    url, broken, accepted = source_case(prior, current, evidence)
    page = official_fetch(parser.INDEX_URL)(url)
    require(parser.extract_detail(SOURCE, url, page) == broken,
            "公式ページで障害時の事実を再現できません")
    # Compare the complete accepted detail, including documents and other procedures.
    # A legitimate concurrent source change is also a reason to ask for review.
    isolated_detail(changes[PARSER], url, page, accepted)
