# 中古住宅の価格、売買・賃貸の登録、販売量を月ごとに追う

「いくらで売れたか」「どのくらい登録され、成約報告があったか」「取引の量がどの程度動いたか」を別々の系列で確認する。対象月は最新の公表日と異なる。掲載範囲は初回取り込み時点で、更新後の終端は目録の `through` で読める。

| 収集対象 | 期間 | 公表範囲 | 読み始めるファイル |
|---|---|---|---|
| `reins-monthly` | 2018年1月〜2026年11月、107か月 | 全国、47都道府県、10広域。北海道の重複を除き57地域 | [目録](../data/published/reins-monthly/current.json)・[大阪府](../data/published/reins-monthly/areas/27.json) |
| `reins-activity` | 2022年1月〜2026年10月、58か月 | 全国、10広域 | [目録](../data/published/reins-activity/current.json)・[近畿圏](../data/published/reins-activity/areas/kinki.json) |
| `existing-home-sales-volume` | 2008年1月〜2026年8月、224か月 | 全国、9地方、3都市圏、東京都・愛知県・大阪府の計16地域 | [16地域の時系列](../data/published/existing-home-sales-volume/current.json) |

## 地域と時点の選び方

たとえば大阪市北区を見るとき、マンション成約価格は大阪府、登録件数は近畿圏までがこの資料の範囲になる。指標には集計した範囲と対象月を添える。3系列を横並びにする場合、初回版で共通する期間は2022年1月〜2026年8月。

- RETPCの目録の `areas` から希望する地域の `path` を読み、同じディレクトリを基準に地域ファイルを取得する。`00` は全国、`01`～`47` は都道府県コード。活用状況の `01` は北海道の広域集計を表す。行は `rows` に月の昇順で並ぶ。
- 同じ「中部圏」でも成約は愛知・岐阜・三重・静岡の4県、活用状況は愛知・岐阜・三重の3県。活用状況の「中部4県」は富山・石川・福井・静岡。対象の県が原表の注記に列挙されている場合は `prefectures` を参照する。資料をまたぐときは地域名だけで結合しない。
- 国交省の `series[]` は `code` と `name` で選ぶ。各系列の `prefectureCodes` が範囲を表す。大阪府は `4-3`、京阪神圏は `3-3`、近畿地方は `2-6`。全国、地方、都市圏、都府県の範囲には重複がある。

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

## 保存と更新

3対象とも既存の [Check public data sources](../.github/workflows/check-data-updates.yml) で確認する。初回以降は各対象の前回成功から13時間が経過すると確認対象になる。時刻の保証はなく、各資料の公表も月ごとに異なる。新しい版がなければデータPRを作らない。更新は別々のジョブで検証し、対象ごとのPRに提出する。[通常更新の採用条件](data-admission.md#初期の判定条件)

- RETPCは公式PDFのURL、発表日、バイト数、SHA-256、出典付きの統計表の抜粋を保存する。PDF全体は配布しない。初回は成約の13か月表を10号、活用状況を58号使用。月が重複した場合、数値が変わった月だけ後の版を採用する。目録の `reportsByMonth[対象月]` が指すSHA-256を `reports` で引くと、その月の値の根拠になった号とURLが分かる。同じ月の訂正版も別のハッシュで管理する。
- 成約の `YYYY-MM.json` は2026年10月以降の各号で公表した全国・広域の要約。後の号の訂正まで反映したい場合は `areas/*.json` を参照する。
- 最新号のPDFはリンクが同じでも再照合する。次号への切替時には、採用済みの直前号も再確認する。欠号は公式の年別一覧でリンクを確認してから補完する。旧号だけを後日差し替えた場合、全過去号の再巡回は行わないため、変更を検出できないことがある。
- 国交省は公表版ごとにExcelを別名で保持する。季節調整に伴い過去の指数が改訂されるため全期間を再計算済みの原表で更新する。初回は2026年7月版と8月版を保存した。7月版の3,568地域月すべてで、8月版では少なくとも1つのセルが原表精度で変わった。画面の桁数に丸めると同じ場合もある。

## 手元での確認

Python 3.12で、リポジトリのルートから実行する。初回取り込みとPDF更新パッチの作成時には Poppler の `pdftotext` を使う。保存済みの表の検証には通信もPDF変換も不要。

```sh
work=$(mktemp -d)
for id in reins-monthly reins-activity; do
  python3 -B scripts/publish_reins.py --source "$id" --output "$work/$id"
  diff -qr "data/published/$id" "$work/$id"
done
python3 -B scripts/publish_existing_home_sales_volume.py --verify
```

公式サイトから1対象だけ更新候補を調べる。次の例の `id` は上の表の3種類のいずれかを指定できる。変更があれば、作業ツリーを変更せず一時ディレクトリにパッチを用意する。準備時にも公式資料を再照合し、確認中に内容が変わったら再試行する。

```sh
work=$(mktemp -d)
id=reins-monthly
python3 -B scripts/source_pipeline.py check --source "$id" --output "$work/plan.json"
revision=$(python3 -c 'import json,sys; p=json.load(open(sys.argv[1])); print(p["revision"] if p["changed"] else "")' "$work/plan.json")
if [ -n "$revision" ]; then
  python3 -B scripts/source_pipeline.py prepare --source "$id" --plan "$work/plan.json" \
    --expected-revision "$revision" --patch "$work/update.patch"
  git apply --check "$work/update.patch"
fi
```

RETPCの過去分を新しい作業用ディレクトリにまとめ直す場合は `python3 -B scripts/update_reins.py --source reins-monthly --initial-import "$work/seed"` を使う。`reins-activity` も指定可能。公式サイトの現在の版を読むため、過去の同号訂正前の資料を保持したい場合は、採用済み目録と表を残して差分更新する。
