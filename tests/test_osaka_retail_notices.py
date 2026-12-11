from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from osaka_retail_notices import HEADERS, extract


def notice(name, filed, address="東大阪市岩田町四丁目", opinion="審査中", pdf="/documents/123/summary.pdf"):
    return (
        f"<tr><td><p>{name}</p><p>{address}</p></td><td>{filed}</td>"
        f'<td>届出概要<br><a href="{pdf}">PDFファイル</a></td>'
        f"<td></td><td></td><td></td><td>{opinion}</td></tr>"
    )


def page(rows, headers=HEADERS):
    header = "".join(f"<th>{label}</th>" for label in headers)
    return (
        '<p id="tmp_update">更新日：2026年12月4日</p>'
        "<h1>令和８年度 新設（５条１項関係）届出状況</h1>"
        f"<table><tbody><tr>{header}</tr>{rows}</tbody></table>"
    ).encode()


class OsakaRetailNoticesTest(unittest.TestCase):
    def test_extracts_minimal_facts_and_sorts_distinct_rows(self):
        first = notice("（仮称）試験店", "令和８年４月１日")
        second = notice("別の試験店", "令和9年3月31日", "南河内郡千早赤阪村大字水分", "なし")
        facts, updated = extract(b"\xef\xbb\xbf" + page(second + first + first))
        self.assertEqual(updated, "2026-12-04")
        self.assertEqual(facts["fiscalYear"], 2026)
        self.assertEqual(facts["notices"], [
            {
                "storeName": "（仮称）試験店", "municipality": "東大阪市", "filedOn": "2026-04-01",
                "prefecturalOpinion": "審査中", "summaryUrl": "https://www.pref.osaka.lg.jp/documents/123/summary.pdf",
            },
            {
                "storeName": "別の試験店", "municipality": "南河内郡千早赤阪村", "filedOn": "2027-03-31",
                "prefecturalOpinion": "なし", "summaryUrl": "https://www.pref.osaka.lg.jp/documents/123/summary.pdf",
            },
        ])

    def test_explicit_empty_register_and_missing_update_date(self):
        body = page('<tr><td colspan="7">届出なし</td></tr>').replace(b'id="tmp_update"', b"")
        self.assertEqual(extract(body), ({"fiscalYear": 2026, "notices": []}, None))

    def test_rejects_unavailable_pages_and_unverified_rows(self):
        valid_row = notice("試験店", "令和8年4月1日")
        for invalid in (
            b"\xff",
            b"<h1>Service unavailable</h1>",
            page(""),
            page(valid_row, HEADERS[:-1] + ("不明",)),
            page(valid_row).replace(b"</table>", b""),
            page(notice("試験店", "令和8年2月30日")),
            page(notice("試験店", "令和8年3月31日")),
            page(notice("試験店", "令和9年4月1日")),
            page(notice("試験店", "令和8年4月1日", pdf="https://example.net/documents/123/summary.pdf")),
            page(valid_row + notice("試験店", "令和8年4月1日", opinion="なし")),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                extract(invalid)
