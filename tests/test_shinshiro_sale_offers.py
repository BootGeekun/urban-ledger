import json
from pathlib import Path
import sys
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import shinshiro_sale_offers as shinshiro


HEADER = "宅地番号,面積（㎡）,分譲価格（円）\r\n"
OFFER = {"id": "12", "areaSqm": "265.40", "priceYen": 4123000, "status": "listed"}
HTML_TABLE = """<h2>分譲価格表</h2><table>
<tr><th>宅地番号</th><th>面積<br>(平方メートル)</th><th>分譲価格<br>(円)</th></tr>
<tr><th scope="row">12</th><td><p>265.40</p></td><td>4,123,000</td></tr>
<tr><th scope="row">13</th><td>301</td><td>5,081,000</td></tr>
</table>"""


def terms_responses():
    source = (
        f'<a href="{shinshiro.CATALOG_LICENSE}">CC BY 4.0　（表示）</a>'
        f'<a href="{shinshiro.CATALOG_TERMS}">利用規約</a>'
        f'<a href="{shinshiro.DATASET_API}">API</a><a href="/API">API</a>'
    ).encode()
    terms = "".join(f"<p>{clause}</p>" for clause in shinshiro.REUSE_CLAUSES).encode()
    metadata = {
        "success": True,
        "result": [{
            "id": shinshiro.DATASET_ID,
            "url": shinshiro.SOURCE,
            "state": "Active",
            "title": shinshiro.ATTRIBUTION,
            "license_title": shinshiro.CATALOG_LICENSE,
            "groups": [{"title": "新城市"}],
            "resources": [{
                "id": shinshiro.PRICE_TABLE_ID, "url": shinshiro.URL, "state": "Active",
                "name": "長者平団地分譲価格表", "mimetype": "text/csv",
            }],
        }],
    }
    return {
        shinshiro.SOURCE: source,
        shinshiro.CATALOG_TERMS: terms,
        shinshiro.DATASET_API: json.dumps(metadata, ensure_ascii=False).encode(),
    }


class ShinshiroSaleOffersTest(unittest.TestCase):
    def test_parses_the_city_csv_and_canonicalizes_area(self):
        body = (HEADER + "12,265.4,4123000\r\n13,301,5081000\r\n").encode("utf-8-sig")

        self.assertEqual(shinshiro.parse(body), [
            OFFER,
            {"id": "13", "areaSqm": "301.00", "priceYen": 5081000, "status": "listed"},
        ])

    def test_rejects_malformed_source_data(self):
        for text in (
            "物件番号,面積（㎡）,分譲価格（円）\n12,265.40,4123000\n",
            HEADER,
            HEADER + "12,265.40,4123000,受付中\n",
            HEADER + "12,265.40,4123000\n12,265.41,4123000\n",
            HEADER + "12,265.402,4123000\n",
            HEADER + "12,265.40,412.3\n",
            HEADER + "12,265.40,\"4123000\n",
            HEADER + "12,265.40,0\n",
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                shinshiro.parse(text.encode("utf-8"))

    def test_validates_saved_offers_without_fetching(self):
        shinshiro.validate([OFFER])
        for rows in (
            [],
            [OFFER, OFFER],
            [{**OFFER, "id": "012"}],
            [{**OFFER, "areaSqm": "265.4"}],
            [{**OFFER, "areaSqm": "0.00"}],
            [{**OFFER, "priceYen": True}],
            [{**OFFER, "status": "sold"}],
            [{**OFFER, "address": "対象外の列"}],
        ):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                shinshiro.validate(rows)

    def test_confirms_the_city_page_without_requiring_the_same_row_order(self):
        rows = shinshiro.parse((HEADER + "13,301,5081000\r\n12,265.40,4123000\r\n").encode())
        body = "<table><tr><td>対象外の欄</td></tr></table>" + HTML_TABLE

        self.assertIsNone(shinshiro.confirm(body.encode(), rows))

    def test_rejects_unconfirmed_csv_data(self):
        rows = shinshiro.parse((HEADER + "12,265.40,4123000\r\n13,301,5081000\r\n").encode())
        for body in (
            HTML_TABLE.replace("4,123,000", "4,321,000"),
            HTML_TABLE.replace("265.40", "266.40"),
            HTML_TABLE.replace('scope="row">12', 'scope="row">15'),
            HTML_TABLE.replace("<tr><th scope=\"row\">13</th><td>301</td><td>5,081,000</td></tr>", ""),
            HTML_TABLE.replace("<td>4,123,000</td>", ""),
            HTML_TABLE.replace("4,123,000", "4,12,3000"),
            HTML_TABLE.replace("宅地番号", "物件番号"),
            HTML_TABLE.replace("</table>", ""),
            HTML_TABLE + HTML_TABLE,
        ):
            with self.subTest(body=body), self.assertRaises(ValueError):
                shinshiro.confirm(body.encode(), rows)

    def test_rechecks_license_terms_and_csv_resource(self):
        pages = terms_responses()

        def fetch(url, limit):
            self.assertEqual(limit, 1024 * 1024)
            return pages[url]

        shinshiro.check_terms(fetch)
        pages[shinshiro.SOURCE] += b"<!-- An unrelated catalogue revision -->"
        shinshiro.check_terms(fetch)

        for url, original, changed in (
            (shinshiro.SOURCE, "/by/4.0/", "/by-nc/4.0/"),
            (shinshiro.CATALOG_TERMS, "利用料は不要", "利用料は必要"),
            (shinshiro.DATASET_API, shinshiro.URL, "https://example.invalid/replaced.csv"),
            (shinshiro.DATASET_API, "Active", "Deleted"),
            (shinshiro.DATASET_API, "新城市", "別の発行者"),
        ):
            pages = terms_responses()
            pages[url] = pages[url].replace(original.encode(), changed.encode())
            with self.subTest(url=url, changed=changed), self.assertRaises(ValueError):
                shinshiro.check_terms(fetch)
