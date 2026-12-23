# 固定資産税・都市計画税の徴収実績

総務省「地方財政状況調査」の2015年度以降の決算を基に、各年度1,718市町村の純固定資産税と都市計画税を収録しています。市町村は第06表「市町村税の徴収実績」、東京都の課税分は都道府県分の第52表「市町村税の徴収実績（東京都のみ該当）」です。双方とも千円単位です。年度は原表の決算年度に従い、2025年度決算の調査年・公表年は2026年です。 [市町村分 第06表](https://www.e-stat.go.jp/dbview?sid=0003172903) · [都道府県分 第52表](https://www.e-stat.go.jp/dbview?sid=0003173140) · [2025年度決算の公表情報](https://www.e-stat.go.jp/stat-search/files?stat_infid=000040531850)

| データ項目 | 調査表の行 | 内訳 |
| --- | --- | --- |
| `propertyTax` | 10〜13 | 純固定資産税の計、土地、家屋、償却資産 |
| `cityPlanningTax` | 29〜31 | 都市計画税の計、土地、家屋 |

各行に調定済額（列001、`leviedThousandYen`）と収入済額（列006、`receivedThousandYen`）があります。現年課税分には現年度分と過年度分を含み、滞納繰越分は原表で別計上されます。土地・家屋・償却資産の収入済額を直接区分できない場合は、調定済額の割合により按分した値が報告されます。純固定資産税には原表14行目の交付金を含めません。これらは自治体決算の集計値です。個別の土地や家屋の評価額、世帯の納税額には別の資料が必要です。 [2025年度市町村分の作成要領 18ページ](https://www.e-stat.go.jp/stat-search/file-download?statInfId=000040531837&fileKind=2) · [市町村分の調査表様式](https://www.e-stat.go.jp/stat-search/files?stat_infid=000040531838) · [都道府県分の調査表様式](https://www.e-stat.go.jp/stat-search/files?stat_infid=000040531972)

2025年度の堺市の純固定資産税収入済額（現年課税分）は61,258,029千円です。土地24,147,902千円、家屋25,885,634千円、償却資産11,224,493千円の合計です。同年度の都市計画税収入済額（現年課税分）は11,633,769千円です。 [2025年度市町村分 第06表 分冊1](https://www.e-stat.go.jp/stat-search/files?stat_infid=000040531850) · [分冊2](https://www.e-stat.go.jp/stat-search/files?stat_infid=000040531851)

## 地域と欠損

- `municipal` は各年度の原表の団体名を使い、6桁団体コードの末尾の検査数字を除いて5桁にしています。古いCSVで省かれた先頭の0を補います。市制施行や改称前の値は原表の団体名・コードで保持します。
- `tokyoMetropolitanTax` は東京都の個別の特別区です。東京都が都税として課税するため、市町村分原表の0を両税目の `null` として収録しています。 [東京都主税局の課税範囲](https://www.tax.metro.tokyo.lg.jp/kazei/real_estate/kotei_tosi)
- `tokyoMetropolitanTaxTotal` は第52表の東京都行（原表の団体コード `130001`）を収録した専用コード `13100` です。名称は「東京都課税分（主に23区）」です。都の課税・徴収主体を基準にした集計で、都の徴収実績資料には区部の都税事務所のほか、多摩の都税事務所や他部署の計上があります。第52表の額は東京都の徴収実績全体計と照合し、個別区への配分は行っていません。 [第52表](https://www.e-stat.go.jp/dbview?sid=0003173140) · [東京都の2024年度徴収実績](https://www.tax.metro.tokyo.lg.jp/documents/d/tax/3_01_03_13_02_r06c)

金額欄の空欄は `null`、原表の数値0は0として扱います。2015〜2025年度の1,718市町村と東京都課税分に金額欄の空欄はありません。同期間に市町村が報告した都市計画税の現年収入の0は、対象の市町村と年度を合わせて11,801件あります。

## アーカイブと公開形式

- 各年の第06表2分冊と第52表を[GitHub Releases](raw-storage.md)に保管し、`data/raw/property-tax-receipts/` に復元します。2015〜2024年度のCSVは原本のCP932バイト列をgzip圧縮し、XLSXは取得したバイト列を保持しています。2026年度以降は、総務省が公開した第06表と第52表の調査表様式も `YYYY-form-06.xlsx` と `YYYY-form-52.xlsx` として保存します。マニフェストには各原本のファイルサイズ・SHA-256、公開ページと直接取得URLを記録しています。2015〜2019年度は第06表の第3分冊がありますが、対象行は第1・第2分冊でそろいます。
- `data/published/property-tax-receipts/current.json` は各年の出典と地域別ファイルのSHA-256を持ちます。`areas/<areaCode>.json` は `{areaCode, annual}` で、`annual` は年度順です。各年度には `year`、`areaName`、`status`、2税目の内訳が入ります。

標準ライブラリで再生成できます。リポジトリのルートから実行し、再生成したファイルは一時ディレクトリに出力します。`--check` は採用済みの公開ファイルを変更せず、原本から計算した結果と照合します。

```sh
python3 -B scripts/table_restore.py --source property-tax-receipts --install
work=$(mktemp -d)
python3 -B scripts/publish_property_tax_receipts.py --output "$work/property-tax-receipts"
python3 -B scripts/publish_property_tax_receipts.py --check
python3 -m unittest discover -s tests -p 'test_property_tax_receipts.py'
```

e-Statから直接取得する場合は `python3 -B scripts/publish_property_tax_receipts.py --fetch --check` を使うと、足りない原本だけを順次取得します。CSVは手元で圧縮するため、圧縮後のバイト列も採用版と一致させるには `table_restore.py` で復元してください。取得時と変換時に、展開後のCSVまたはXLSXを記録したサイズとSHA-256に照合します。変換時には年度、団体範囲、原本の調定・収入の列、税目ごとの内訳合計も検査します。

## 年次更新

採用済みの最新決算年度に続く年度を、e-Statの市町村分と都道府県分のファイル一覧で確認します。e-Statの調査年は決算年度の翌年です。第06表の分冊1・2、第52表と両表の調査表様式がそろった時点で、様式から千円単位、調定済額・収入済額の列、7行の税目を検査します。XLSX原本の年度、団体範囲、金額と内訳合計も検査します。更新の準備時に公式ファイル5点を再取得し、確認時のSHA-256と照合して保存します。全地域の公開JSONの再生成・照合時には、保存した原本で同じ検査をオフラインで実行します。 [市町村分の公表一覧](https://www.e-stat.go.jp/stat-search/files?layout=datalist&toukei=00200251&tstat=000001077755&tclass1=000001077756&tclass2=000001077757&cycle=7) · [都道府県分の公表一覧](https://www.e-stat.go.jp/stat-search/files?layout=datalist&toukei=00200251&tstat=000001077755&tclass1=000001078091&tclass2=000001078092&cycle=7)

両一覧に次年度の結果がなければ公表待ちです。一部が掲載された段階では残りの公開を待ちます。採用済み最新年度の原本が変更された場合や、表題・様式・データが想定と異なる場合は手動確認が必要です。通信の一時障害は再試行の対象です。過年度原本は保持します。

手元の照会で次年度の候補が見つかったら、採用済みの過年度分を復元し、計画ファイルの `revision` を指定して一時パッチを作成できます。このパッチには新年度の原本が含まれます。PRの提出には[共通ワークフロー](collection-pipeline.md)を使います。

```sh
work=$(mktemp -d)
id=property-tax-receipts
python3 -B scripts/source_pipeline.py check --source "$id" --output "$work/plan.json" &&
revision=$(python3 -c 'import json,sys; p=json.load(open(sys.argv[1])); print(p["revision"] if p["changed"] else "")' "$work/plan.json") &&
if [ -n "$revision" ]; then
  python3 -B scripts/table_restore.py --prepare "$id" --install &&
  python3 -B scripts/source_pipeline.py prepare --source "$id" --plan "$work/plan.json" \
    --expected-revision "$revision" --patch "$work/property-tax-receipts.patch"
fi
```

e-Statの利用規約に従い、出典と加工した旨を明記して商用利用・再配布できます。 [e-Stat利用規約](https://www.e-stat.go.jp/terms-of-use)
