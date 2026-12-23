# 中古住宅の成約、売買・賃貸の登録、販売量、登記に基づく取引を追う

「いくらで売れたか」「どのくらい登録され、成約報告があったか」「取引の量がどの程度動いたか」を別々の系列で確認する。対象月は最新の公表日と異なる。掲載範囲は初回取り込み時点で、更新後の終端は目録の `through` で読める。

| 収集対象 | 期間 | 公表範囲 | 読み始めるファイル |
|---|---|---|---|
| `reins-monthly` | 2018年1月〜2026年11月、107か月 | 全国、47都道府県、10広域。北海道の重複を除き57地域 | [目録](../data/published/reins-monthly/current.json)・[大阪府](../data/published/reins-monthly/areas/27.json) |
| `reins-activity` | 2022年1月〜2026年10月、58か月 | 全国、10広域 | [目録](../data/published/reins-activity/current.json)・[近畿圏](../data/published/reins-activity/areas/kinki.json) |
| `existing-home-sales-volume` | 2008年1月〜2026年8月、224か月 | 全国、9地方、3都市圏、東京都・愛知県・大阪府の計16地域 | [16地域の時系列](../data/published/existing-home-sales-volume/current.json) |
| `condo-transactions` | 2008年4月〜2026年8月、221か月 | 全国、9地方、3都市圏、東京都・愛知県・大阪府の計16地域 | [地域別目録](../data/published/condo-transactions/catalog.json)・[大阪府](../data/published/condo-transactions/areas/4-3.json) |
| `land-transaction-counts` | 2005年4月〜2026年2月、251か月 | 過去の市区町村も含む2,728コード。地域ごとに収録月が異なる | [大阪府内の目録](../data/published/land-transaction-counts/catalogs/27.json)・[大阪市北区](../data/published/land-transaction-counts/areas/27127.json) |

売り出されている物件の価格を調べるときは、[市有物件の売出価格と地域の月次統計](sale-market.md)を参照。新規登録価格・在庫価格・成約価格は集計した物件が異なる。物件ごとの値下げ額を知るには、同じ掲載の観測履歴が必要になる。

## 地域と時点の選び方

たとえば大阪市北区を見るとき、マンション成約価格は大阪府、登録件数は近畿圏までがこの資料の範囲になる。指標には集計した範囲と対象月を添える。3系列を横並びにする場合、初回版で共通する期間は2022年1月〜2026年8月。

- RETPCの目録の `areas` から希望する地域の `path` を読み、同じディレクトリを基準に地域ファイルを取得する。`00` は全国、`01`～`47` は都道府県コード。活用状況の `01` は北海道の広域集計を表す。行は `rows` に月の昇順で並ぶ。
- 同じ「中部圏」でも成約は愛知・岐阜・三重・静岡の4県、活用状況は愛知・岐阜・三重の3県。活用状況の「中部4県」は富山・石川・福井・静岡。対象の県が原表の注記に列挙されている場合は `prefectures` を参照する。資料をまたぐときは地域名だけで結合しない。
- 販売量指数とマンションの取引件数・面積は、`catalog.json` の地域目録から1地域を取得できる。全体版 `current.json` の `series[]` は `code` と `name` で選ぶ。各系列の `prefectureCodes` が範囲を表す。大阪府は `4-3`、京阪神圏は `3-3`、近畿地方は `2-6`。全国、地方、都市圏、都府県の範囲には重複がある。

## 読み方と制約

### 中古マンションと中古戸建て

出典：公益財団法人不動産流通推進センター「指定流通機構の物件動向」
[掲載元・引用転載条件](https://www.retpc.jp/chosa/reins/#katsuyo)・[原表の記録](../data/raw/reins-monthly/manifest.json)

2026年10月号から資料名が「成約物件動向」に変わった。発行元は集計・公表データに変更がないと説明している。各月の成約報告を対象とし、築年数等が欠損した物件は原則として除外する。

| 項目 | 中古マンション `existing_condominium` | 中古戸建て `existing_detached_house` |
|---|---|---|
| 範囲 | 中古タウンハウス・中古リゾートマンションを除く | 土地の権利が所有権。中古テラスハウスを除く |
| 共通 | 成約報告件数、平均成約価格（万円）、平均築年数 | 同左 |
| 面積と単価 | 平均専有面積（㎡）、平均㎡単価（万円/㎡） | 平均建物面積・平均土地面積（㎡） |

0件の月は平均がなく、1件の月は平均非公表。どちらも平均のフィールドを `null` とし、`contract_count` で区別できる。2025年1月の登録システム改修で成約報告件数が変化した可能性がある。平均値はその月に成約した物件の立地や広さ、築年数の影響を受ける。

**北陸の中古マンション平均築年数**は比較から除外する。初回の107か月のうち、3県の公表値で検算できる93か月中87か月で、件数加重平均と広域の公表値の差が丸め幅を超えた。[2026年11月号](https://www.retpc.jp/wp-content/uploads/reins/bukken/bukken2611.pdf)の10・11ページでは、富山11件・石川13件・福井6件を加重平均すると約24.58年、北陸の公表値は31.55年。原因は未確認。原表の公表値を保持し、該当系列に `qualityNotes` と `useForComparison: false` を付けた。

### 新規登録と成約報告、月末の登録

出典：公益財団法人不動産流通推進センター「指定流通機構の活用状況について」
[掲載元・引用転載条件と系列の不連続に関する注記](https://www.retpc.jp/chosa/reins/#katsuyo)・[原表の記録](../data/raw/reins-activity/manifest.json)

売り `sale`、賃貸 `rent` を分け、総計、マンション、一戸建、土地、住宅外全部、住宅外一部の6列を収録。マンションには中古以外も含む。中国・四国・九州と全国の新規登録件数は2021年12月以前と定義が異なるため、共通の開始月を2022年1月とした。

- `new_registrations` は当月の新規登録件数。
- `contract_reports` は当月の成約報告件数。過去に登録された物件も含み得るため、新規登録件数で割って成約率とは扱わない。
- `month_end_registrations` は月末時点の総登録件数。複数月分を足さない。賃貸の空室数や重複を除いた物件数とは一致しない。

賃貸でここから分かるのは登録と成約報告の動き。募集家賃、個別住戸の成約賃料、値下げ幅、掲載期間は収録していない。

### 国交省の既存住宅販売量指数

[国土交通省の掲載ページ](https://www.mlit.go.jp/totikensangyo/totikensangyo_tk5_000210.html)・[2026年8月分の公表資料](https://www.mlit.go.jp/totikensangyo/content/002048201.pdf)・[利用条件](https://www.mlit.go.jp/link.html)・[保存したExcelの目録](../data/raw/existing-home-sales-volume/manifest.json)

建物の売買による所有権移転登記のうち、個人が購入した既存住宅が対象。別荘や投資用物件等も含む。合計、戸建、マンションと、30㎡未満のマンションを除く合計・マンションの5系列を収録した。試験運用中の統計で、公表資料では各数値を確報値と表記している。

`rows[].values` の各系列は、2010年平均を100とする季節調整済み販売量指数 `seasonallyAdjustedIndex`、対前月比（%）`monthOverMonthPercent`、季節調整前サンプル数 `sampleCount` を持つ。最初の月は前月比が `null`。価格の変化やREINSの報告件数とは対象が異なる。指数は原表の精度で保存し、画面では必要な桁に丸める。

### 国交省のマンション取引件数・面積

[国土交通省「不動産取引件数・面積」](https://www.mlit.go.jp/totikensangyo/totikensangyo_tk5_000085.html)・[集計方法](https://www.mlit.go.jp/common/001360418.pdf)・[保存した原本の目録](../data/raw/condo-transactions/manifest.json)・[利用条件](https://www.mlit.go.jp/link.html)

土地と建物の所有権移転登記を突合できたマンション（区分所有）の月次取引を抽出した。件数 `count` と面積の合計 `areaSqm`（㎡）は同じ月・地域の数値。初回公表後3か月は改訂があり得る。2026年8月の大阪府は2,514件、面積合計119,347.55㎡。登録機関への成約報告と登記で対象が異なるため、REINSの件数と足し合わせない。

### 国交省の市区町村別土地取引件数

[国土交通省「土地取引件数」市町村一括](https://www.mlit.go.jp/totikensangyo/totikensangyo_tk2_000029.html)・[原本22年分の目録](../data/raw/land-transaction-counts/manifest.json)・[重複行の照合に使った地域別表](../data/raw/land-transaction-counts/references/manifest.json)・[利用条件](https://www.mlit.go.jp/link.html)

`catalogs/27.json` のように都道府県コードで目録を開き、`areas` の市区町村コードでファイルの `path` と `sha256` を得る。`rows[].transactionCount` は土地の売買・払下げ・買収を登記申請単位で集計した件数。区分所有に係る土地取引も含む。大阪市・堺市の全市行はなく、区を指定する。年ごとの行政区再編は遡及調整しない。

- 同じ公表資料でも、暫定値が表によって異なることがある。2026年2月の大阪市北区は[市町村一括](https://www.mlit.go.jp/totikensangyo/content/002026324.xls)が280件、[近畿の大阪市シート](https://www.mlit.go.jp/totikensangyo/content/002026328.xls)が244件。堺市西区も103件と92件で、差の原因は未確認。単一の時系列には市町村一括を使う。大阪市・堺市の31区で今回照合した2026年1〜2月については、別表の値と根拠も行の `regionalComparison` に保持した。これは照合時点で固定した参考資料で、地域別表の定期収集は行わない。全体目録の `months[].totalCount` は検査用で、同月は119,072件。[全国表](https://www.mlit.go.jp/totikensangyo/content/1-2_1_202604.xls)の全国計92,740件と区別する。
- 空欄は `null`、原表に掲載のない月は行なし。数値のある範囲は `firstReportedMonth`〜`lastReportedMonth`、行のある範囲は `from`〜`through`。単純に末尾を最新の数値とはみなさない。
- 同じコードで複数の名義があるときは内訳を残す。初回は同一自治体であることと別表の合計を確認できた38地域月に限り、照合先を記録して公表値を採用した。帰属が曖昧な7地域月は `null`。旧原本の変更で照合が成立しなくなった場合は要確認となる。

## 保存と更新

5対象とも既存の [Check public data sources](../.github/workflows/check-data-updates.yml) で確認する。初回以降は月次資料は前回成功から157時間、年次資料は30日が経過すると確認対象になる。時刻の保証はなく、各資料の公表も月ごとに異なる。新しい版がなければデータPRを作らない。更新は別々のジョブで検証し、対象ごとのPRに提出する。[通常更新の採用条件](data-admission.md#初期の判定条件)

- RETPCは公式PDFのURL、発表日、バイト数、SHA-256、出典付きの統計表の抜粋を保存する。PDF全体は配布しない。初回は成約の13か月表を10号、活用状況を58号使用。月が重複した場合、数値が変わった月だけ後の版を採用する。目録の `reportsByMonth[対象月]` が指すSHA-256を `reports` で引くと、その月の値の根拠になった号とURLが分かる。同じ月の訂正版も別のハッシュで管理する。
- 成約の `YYYY-MM.json` は2026年10月以降の各号で公表した全国・広域の要約。後の号の訂正まで反映したい場合は `areas/*.json` を参照する。
- 最新号のPDFはリンクが同じでも再照合する。次号への切替時には、採用済みの直前号も再確認する。欠号は公式の年別一覧でリンクを確認してから補完する。旧号だけを後日差し替えた場合、全過去号の再巡回は行わないため、変更を検出できないことがある。
- 国交省の3系列は公表版ごとにExcelを[GitHub Releases](raw-storage.md)に保持する。土地は[年別の巡回](update-timing.md)も行う。販売量指数は季節調整に伴い過去の指数が改訂されるため全期間を再計算済みの原表で更新する。初回は2026年7月版と8月版を保存した。7月版の3,568地域月すべてで、8月版では少なくとも1つのセルが原表精度で変わった。画面の桁数に丸めると同じ場合もある。

## 手元での確認

Python 3.12で、リポジトリのルートから実行する。初回取り込みとPDF更新パッチの作成時には Poppler の `pdftotext` を使う。国交省の3系列は最初に採用済みのExcelを復元する。復元後の照合には通信もPDF変換も不要。

```sh
work=$(mktemp -d)
for id in reins-monthly reins-activity; do
  python3 -B scripts/publish_reins.py --source "$id" --output "$work/$id"
  diff -qr "data/published/$id" "$work/$id"
done
python3 -B scripts/table_restore.py --source existing-home-sales-volume --source condo-transactions \
  --source land-transaction-counts --install
python3 -B scripts/publish_existing_home_sales_volume.py --verify
python3 -B scripts/publish_condo_transactions.py --verify
# 土地の.xlsを読むため requirements-housing-rent.txt の xlrd が必要
python3 -B scripts/publish_land_transaction_counts.py --verify
```

公式サイトから1対象だけ更新候補を調べる。次の例の `id` は上の表の5種類のいずれかを指定できる。変更があれば、選んだ系列の復元とパッチの作成に進む。RETPCの2系列では復元を省く。準備時にも公式資料を再照合し、確認中に内容が変わったら再試行する。原本を含む一時パッチは手元での確認に使う。PRの提出は[共通ワークフロー](collection-pipeline.md)で行う。

```sh
work=$(mktemp -d)
id=reins-monthly
python3 -B scripts/source_pipeline.py check --source "$id" --output "$work/plan.json" &&
revision=$(python3 -c 'import json,sys; p=json.load(open(sys.argv[1])); print(p["revision"] if p["changed"] else "")' "$work/plan.json") &&
if [ -n "$revision" ]; then
  python3 -B scripts/table_restore.py --prepare "$id" --install &&
  python3 -B scripts/source_pipeline.py prepare --source "$id" --plan "$work/plan.json" \
    --expected-revision "$revision" --patch "$work/update.patch" &&
  git apply --check "$work/update.patch"
fi
```

RETPCの過去分を新しい作業用ディレクトリにまとめ直す場合は `python3 -B scripts/update_reins.py --source reins-monthly --initial-import "$work/seed"` を使う。`reins-activity` も指定可能。公式サイトの現在の版を読むため、過去の同号訂正前の資料を保持したい場合は、採用済み目録と表を残して差分更新する。
