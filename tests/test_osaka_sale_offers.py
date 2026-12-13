from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from osaka_sale_offers import TITLE, parse, validate
import osaka_sale_offers as osaka


def table_row(property_id, area, price="21,234,500", status="受付中", use="居宅", ward="阿倍野区"):
    return (
        f"<tr><td>{property_id}</td><td>{ward}架空町<br>架空棟・000号</td>"
        f"<td>{area}<br>（登記）<br>99.00<br>（壁芯）</td><td>{use}</td>"
        f"<td>参考テキスト</td><td>{price}</td><td><strong>{status}</strong></td></tr>"
    )


HEADERS = (
    "<tr><th>物件番号</th><th>所在地（住居表示・建物の名称）</th><th>専有面積（㎡）</th>"
    "<th>建物の種類</th><th>建物概要</th><th>売払価格（円）</th><th>申込状況</th></tr>"
)
ROWS = (table_row("2", "70.38"), table_row("3", "70.66"), table_row("4", "72.38"))


def page(*rows, title=TITLE, headers=HEADERS):
    return (f"<h1><span>{title}</span></h1><table>{headers}{''.join(rows)}</table>"
            "<p>令和8年10月22日（木曜日）から令和8年12月28日（月曜日）まで</p>"
            "<table><tr><th>添付資料</th></tr></table>").encode()


class OsakaSaleOffersTest(unittest.TestCase):
    def test_selects_only_the_three_homes_and_public_fields(self):
        rows = parse(page(
            table_row("4", "72.38", "２２，２３４，５００", "申込あり"),
            table_row("7", "90.78", use="倉庫", ward="北区"),
            ROWS[0], table_row("3", "70.66", "21000000", "受付終了"),
        ))
        self.assertEqual(rows, [
            {"id": "2", "areaSqm": "70.38", "priceYen": 21234500, "status": "open"},
            {"id": "3", "areaSqm": "70.66", "priceYen": 21000000, "status": "closed"},
            {"id": "4", "areaSqm": "72.38", "priceYen": 22234500, "status": "closed"},
        ])
        validate(rows)

    def test_offer_specific_restrictions_and_changed_deadline_are_held(self):
        body = page(*ROWS)
        with self.assertRaisesRegex(ValueError, "利用条件"):
            parse(body + "<p>この表の無断<span>転</span>載を禁じます。</p>".encode())
        with self.assertRaisesRegex(ValueError, "受付期間"):
            parse(body.replace("12月28日".encode(), "12月29日".encode()))

    def test_missing_or_changed_homes_require_review(self):
        for replacement in (
            "", table_row("5", "72.38"), table_row("4", "72.39"),
            table_row("4", "72.38", use="倉庫"), table_row("4", "72.38", ward="北区"),
            table_row("4", "72.38", price="12,34,500"),
            table_row("4", "72.38", status="受付状況不明"),
            table_row("4", "72.38").replace("（登記）", "（壁芯）"), ROWS[0],
        ):
            with self.subTest(replacement=replacement), self.assertRaises(ValueError):
                parse(page(*ROWS[:2], replacement))

    def test_unexpected_page_or_table_requires_review(self):
        for body in (
            page(*ROWS, title=TITLE.replace("10月16日", "10月17日")),
            page(*ROWS, headers=HEADERS.replace("売払価格", "落札価格")),
            page(*ROWS, headers=HEADERS.replace("<th>", '<th colspan="2">', 1)),
            page(*ROWS) + page(*ROWS),
            page(*ROWS).replace(b"</table>", b"", 1),
        ):
            with self.subTest(body=body), self.assertRaises(ValueError):
                parse(body)

    def test_public_observations_reject_extra_fields_and_invalid_values(self):
        rows = parse(page(*ROWS))
        for invalid in (
            {"privateField": "sample"}, {"priceYen": True}, {"areaSqm": 70.38},
            {"status": "sold"}, {"id": "3"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate([dict(rows[0], **invalid), *rows[1:]])

    def test_checks_the_links_and_reuse_clauses(self):
        pages = {
            osaka.SOURCE: (
                f'<a href="{osaka.URL}"><span>{TITLE}</span></a>'
                f'<a href="{osaka.OVERVIEW}">掲載データを使う</a>'
            ).encode(),
            osaka.OVERVIEW: f'<a href="{osaka.TERMS}">ページ「著作権」</a>'.encode(),
            osaka.TERMS: "".join(f"<p>{clause}</p>" for clause in osaka.REUSE_CLAUSES).encode(),
        }

        def fetch(url, limit):
            self.assertEqual(limit, 1024 * 1024)
            return pages[url]

        osaka.check_terms(fetch)
        pages[osaka.TERMS] += b"<p>New footer copy</p>"
        osaka.check_terms(fetch)

        for url, original, changed in (
            (osaka.SOURCE, osaka.URL, "https://example.invalid/replaced.html"),
            (osaka.OVERVIEW, osaka.TERMS, "https://example.invalid/terms"),
            (osaka.TERMS, "商用利用も可能です。", "私的利用に限ります。"),
            (osaka.TERMS, "加工等を行ったことを記載", "加工することは不可と記載"),
        ):
            previous = pages[url]
            pages[url] = previous.replace(original.encode(), changed.encode())
            with self.subTest(url=url, changed=changed), self.assertRaises(ValueError):
                osaka.check_terms(fetch)
            pages[url] = previous


if __name__ == "__main__":
    unittest.main()
