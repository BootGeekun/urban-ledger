from datetime import date
from hashlib import sha256
from html import escape
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from collect_census_rental_tenure import QUERY, RAW, TITLE, collect, parse_catalog, stage_csv


TODAY = date(2026, 12, 11)
PREFECTURES = {"27": "大阪府"}
FILENAME = "2025-27.csv"


def listing(*, year="2025", revision=1):
    classification = (
        "令和７年国勢調査 / 参考表：不詳補完値　※原数値の不詳を補完した結果 / "
        "令和７年国勢調査に関する不詳補完値 / 小地域集計（主な内容：基本単位区別、町丁・字別人口など） / 27：大阪府"
    )
    identifier = "000040528753"
    detail = escape(urlencode(dict(QUERY, stat_infid=identifier)))
    return f"""
<span class="js-total_resource">1</span>
<article class="stat-resource_list-item-dataset">
    <li class="stat-resource_list-detail-item">国勢調査</li>
    <li class="stat-resource_list-detail-item">{classification}</li>
    <li class="stat-resource_list-detail-item">調査年月 {year}年10月</li>
    <li class="stat-resource_list-detail-item">公開（更新）日 2026-12-01</li>
    <li class="stat-resource_list-detail-item">
        <a data-file_type="CSV" href="/stat-search/file-download?statInfId={identifier}&amp;fileKind=1"
            data-file_id="000011035682" data-release_count="{revision}">CSV</a>
    </li>
    <span class="stat-separator">人口等基本集計に関する集計</span>
    <span class="stat-separator">7-1</span>
    <span class="stat-separator">{TITLE}</span>
    <a href="/stat-search/files?{detail}" data-key="uid" data-value="{identifier}">表の詳細</a>
</article>
"""


class CensusRentalTenureCollectionTest(unittest.TestCase):
    def test_rejects_wrong_survey_and_a_catalogue_change_during_collection(self):
        with self.assertRaisesRegex(ValueError, "survey date"):
            parse_catalog(listing(year="2020"), PREFECTURES, TODAY)
        pages = iter([listing(), listing(revision=2)])
        data = (RAW / FILENAME).read_bytes()
        with TemporaryDirectory() as directory:
            output = Path(directory) / "2025"
            with self.assertRaisesRegex(ValueError, "changed during collection"):
                collect(output, PREFECTURES, TODAY, observe=lambda *args, **kwargs: next(pages), fetch=lambda entry: data)
            self.assertFalse(output.exists())

    def test_checks_retained_bytes_before_skipping_an_unchanged_catalogue_record(self):
        entry, = parse_catalog(listing(), PREFECTURES, TODAY)
        data = (RAW / FILENAME).read_bytes()
        prior = dict(entry, file=FILENAME, retrieved_date=TODAY.isoformat(), size_bytes=len(data),
                     sha256=sha256(data).hexdigest())

        def unexpected_fetch(entry):
            self.fail("An unchanged catalogue entry triggered a download")

        with TemporaryDirectory() as directory:
            output = Path(directory)
            target = output / FILENAME
            target.write_bytes(data)
            self.assertEqual(stage_csv(entry, prior, output, output, TODAY, unexpected_fetch), prior)
            target.write_bytes(data[:-1])
            with self.assertRaisesRegex(ValueError, "size or SHA-256"):
                stage_csv(entry, prior, output, output, TODAY, unexpected_fetch)
