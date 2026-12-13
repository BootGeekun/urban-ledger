# 固定資産税の宅地評価

総務省「固定資産の価格等の概要調書」の市町村別内訳、土地 第2表「総括表」から、2016〜2025年度の「宅地・計」と3つの用途区分を収録しています。各年度に1,719団体の行があり、コード変更前の団体を含めると計1,721コードです。出典は各年度の公表ページと原本を記録しています。 [総務省の資料一覧](https://www.soumu.go.jp/main_sosiki/jichi_zeisei/czaisei/czaisei_seido/czei_shiryo_ichiran.html) · [2016〜2022年度の資料一覧](https://www.soumu.go.jp/main_sosiki/jichi_zeisei/czaisei/czaisei_seido/ichiran08.html) · [2025年度の公表ページ](https://www.soumu.go.jp/main_sosiki/jichi_zeisei/czaisei/czaisei_seido/ichiran08_r07_00.html)

## 集計値

| フィールド | 原表の列 | 単位 |
| --- | --- | --- |
| `areaM2` | G列 地積・評価総地積 | ㎡ |
| `assessedThousandYen` | J列 決定価格・総額 | 千円 |
| `taxableThousandYen` | M列 課税標準額・総額 | 千円 |

年度データの直下の3項目は「宅地・計」の値です。`byUse.smallResidential`（小規模住宅用地）、`byUse.generalResidential`（一般住宅用地）、`byUse.nonResidential`（住宅用地以外の宅地）は、原表の各行から同じ3列を収録しています。1筆の土地が小規模住宅用地と一般住宅用地の双方に該当する部分を持つことがあります。 [2025年度の原本](https://www.soumu.go.jp/main_content/001077119.xlsx) · [記載事項の説明](https://www.soumu.go.jp/main_content/001077088.docx)

評価総地積、決定価格、課税標準額には法定免税点以上・未満の双方を含み、非課税地積は原表の別欄です。「宅地・計」と用途別内訳は原表の公表値をそれぞれ保持しています。2018年度の肝付町と2021年度の泉佐野市では、評価総地積の用途別内訳と原表の計に1㎡の差があります。 [2018年度の原本](https://www.soumu.go.jp/main_content/000634068.xlsx) · [2021年度の原本](https://www.soumu.go.jp/main_content/000820376.xlsx)

宅地の平均評価額（円/㎡）は `assessedThousandYen × 1000 ÷ areaM2` で算出できます。これは自治体内の評価対象宅地の面積加重平均です。評価総地積が0または空欄、もしくは決定価格が空欄の場合は算出対象外です。2025年度の大阪市は220,691円/㎡、堺市は70,229円/㎡です。どちらも円単位に四捨五入しています。個別物件の評価・税額、取引価格、自治体の税収には、それぞれ異なる資料が必要です。 [2025年度の原本](https://www.soumu.go.jp/main_content/001077119.xlsx)

面積当たりの課税標準額（円/㎡）は `taxableThousandYen × 1000 ÷ areaM2`、評価額に対する課税標準額の割合（%）は `taxableThousandYen × 100 ÷ assessedThousandYen` で求められます。分母が0か空欄、または分子が空欄の場合は算出対象外です。2025年度の堺市の割合は小規模住宅用地16.49%、一般住宅用地33.22%、住宅用地以外の宅地62.44%です。割合は区分全体の集計値に基づき、適用税率とは定義が異なります。 [2025年度の原本](https://www.soumu.go.jp/main_content/001077119.xlsx)

原表の空欄は `null`、数値の0は0のまま保持します。この期間の公開対象3列には宅地計・用途別ともに空欄がありません。宅地計の評価総地積は2016年度の浪江町・葛尾村と2017年度の浪江町で0です。用途別にも評価総地積が0の行があります。

団体コードは原表の6桁の末尾にある検査数字を除いた5桁です。先頭の0を保持します。東京都の特別区は23区全体の `13100` で収録し、政令指定都市は市全体で収録しています。各特別区や政令市の行政区に対応する行はありません。団体名・コードは各年度の原表を使用し、市制施行後の団体や改称後の名称にさかのぼって置き換えることはありません。

## アーカイブと公開形式

- `data/raw/property-assessments/` に年度別のXLSX原本と `manifest.json` を保存しています。マニフェストには公開ページ、原本URL、バイト数、SHA-256、ワークシート名があります。
- `data/published/property-assessments/current.json` に収録年度・出典・再利用条件・地域ファイルのSHA-256、`areas/<areaCode>.json` に各地域の年度別データがあります。JSONの `annual` は年度順です。

標準ライブラリのみで変換できます。リポジトリのルートから実行します。

```sh
python3 scripts/publish_property_assessments.py
python3 scripts/publish_property_assessments.py --check
python3 -m unittest discover -s tests -p 'test_property_assessments.py'
```

保存済み原本がない場合は、原本マニフェストを保持した状態で `python3 scripts/publish_property_assessments.py --fetch` を実行すると、欠けているXLSXだけを順に取得して変換します。取得時と変換時に原本のサイズとSHA-256を照合します。総務省がファイルを差し替えた年度や新規年度を追加する際は、公開ページの「市町村別内訳」で対象表と列定義を確認し、検証済みの掲載情報・原本をマニフェストに反映します。

## 利用条件

総務省ウェブサイトは公共データ利用規約第1.0版を採用しています。商用利用と再配布が可能で、出典の記載と加工した旨の明記が必要です。帰属や個別条件は規約を参照してください。公開データには「出典：総務省『固定資産の価格等の概要調書』土地 第2表 総括表（市町村別内訳）。街模様が抽出・加工。」と各年度の出典URLを付けています。 [総務省の利用条件](https://www.soumu.go.jp/menu_kyotsuu/policy/tyosaku.html) · [公共データ利用規約第1.0版](https://www.digital.go.jp/resources/open_data/public_data_license_v1.0)
