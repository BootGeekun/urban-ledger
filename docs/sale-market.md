# 売出価格、成約価格、値下げをどう調べるか

| 知りたいこと | 取得できる範囲 | 保存・更新 |
|---|---|---|
| 売主がいくらで募集しているか | 大阪市の特定の居宅と新城市の特定の宅地。募集の初回観測と、その後の変更 | 公開。出典ごとに既存の定期収集で確認 |
| 周辺の新規登録・在庫・成約価格が最近どう動いたか | [近畿](#近畿の月別集計)と[中部](chubu-reins.md)の月別集計。掲載のある地域と区分だけを表示 | 個人用。手元で実行し、原表と抽出結果をGitの外に保存 |
| 最寄り駅の周辺でどのくらいの価格で売れたか | [近畿の駅別成約年報](#近畿の駅別成約年報)。中古マンション・土地の件数と平均値 | 個人用。年度別の原表と改訂履歴をGitの外に保存 |
| 同じ掲載の価格がいくら下がったか | [保存・集計が許された掲載ID付きのCSV](listing-observations.md)。初回・直前・直近の価格、変化率、値下げ回数と金額 | 個人用。SQLiteに観測を追記し、必要な時に要約CSVを作成 |
| 過去にいくらで成約したか | [全国・都道府県などの成約統計](housing-market.md)。街模様の国交省APIによる地域別の取引集計も参照 | 公開統計とオンデマンドの集計 |

月別の新規登録、在庫、成約はそれぞれ別の物件群です。たとえば新規登録で小型の住宅が増えると、個々の物件に値下げがなくても平均価格は下がり得ます。区分間の平均の差から個別の値引き率、成約率、掲載日数を算出しません。民間ポータルの個別広告の自動収集は含みません。

## 市有物件の観測履歴

2026年12月14日に初回観測しました。次の価格表は特定の市有物件の売主提示額です。地域の一般的な売出相場や、現在の購入可否を表すものではありません。

| 収集ID | 対象 | 根拠と抽出結果 |
|---|---|---|
| `osaka-sale-offers` | 大阪市阿倍野区の居宅3件。物件番号2〜4の登記専有面積、売払価格、受付表示。倉庫は除外 | [大阪市の先着順募集](https://www.city.osaka.lg.jp/keiyakukanzai/page/0000689344.html)・[観測記録](../data/raw/osaka-sale-offers/manifest.json)・[比較結果](../data/published/osaka-sale-offers/current.json) |
| `shinshiro-sale-offers` | 愛知県新城市の長者平団地で初回16区画。宅地番号、面積、分譲価格を公式CSVと市の案内で全件照合 | [東三河オープンデータ](https://opendata-east-mikawa.jp/node/2877)・[市の分譲案内](https://www.city.shinshiro.lg.jp/kurashi/jyutaku-tochi/takuchi-bunjyo/cyojyahira.html)・[観測記録](../data/raw/shinshiro-sale-offers/manifest.json)・[比較結果](../data/published/shinshiro-sale-offers/current.json) |

- `observedOn` は初めて確認した日、または前回からの変更を確認した日（日本時間）。価格が同じ日の再確認を履歴には重ねません。変更の正確な日時や、照会の間に元に戻った価格は分かりません。
- `priceYen` は円、`areaSqm` は㎡の小数文字列です。連続して観測した同じ対象の価格差は `changeYen`（今回－前回）で、負なら値下げです。初回、再掲載、受付終了をまたぐときは `previousPriceYen` と `changeYen` を `null` にします。
- `open` は受付中、`closed` は申込あり・受付終了など、`listed` は掲載確認までです。`absentSincePrevious` は前回表にだけある番号です。削除・受付終了から成約を推定しません。
- 大阪市のこの募集の期限は **2026年12月28日** です。翌日以降は定期照会の対象から外し、最終観測時の表示を保持します。手動確認では受付期限に達したため照会を終了したことを表示します。公開資料を取得せず、期限前に検証済みの未提出の提案は同じ観測日とハッシュで復旧できます。受付期限による照会の省略は、照会成功や障害からの復旧に数えません。3件の一部が表から消えた場合は物件を識別し直すまで保留します。別の募集回は自動で引き継ぎません。新城市の空表、CSVと市の案内の不一致、同じ番号の面積変更も保留します。
- 公開するのは必要な項目を抽出した記録、取得本文と抽出行のSHA-256、出典と加工内容です。住所、室番号、氏名、問合せ先、ページ本文一式は保存しません。[利用条件の確認記録](sale-offer-licenses.md)を参照してください。

### 収集処理

既存の **Check public data sources** から、市ごとに前回成功の157時間後に確認対象になります。待ち時間や失敗による遅れがあります。変更時はもう一度取得して照合し、出典ごとに審査用PRを作ります。初期の運用では原資料との照合を人が行います。既存の定期起動と障害通知を使い、新たなAPIキーは使いません。

前の変更が審査中なら、読み取り専用ジョブが同じリポジトリの自動提出PRの先端を確認し、固定パスの観測記録だけを取得します。取り込み側で採用済みの履歴と一致する部分を確認し、その後の変更も維持します。ブランチへの記録後にPR作成だけが失敗した場合も、次回に観測を復旧します。価格が同じままなら元の観測日とハッシュを使って提出をやり直します。人が閉じたPRの先端は復旧対象から除きます。提出時にPRが閉じられた、別の観測が追加されたなどで履歴が一致しなければ上書きしません。

次の手元の確認は採用済みの版との比較です。GitHubの審査待ちの版は定期処理で照合します。オフライン検証は保存済みの抽出記録から公開JSONを再生成し、一致を確認します。

```sh
python3 -B scripts/source_pipeline.py check --source osaka-sale-offers
python3 -B scripts/source_pipeline.py check --source shinshiro-sale-offers
python3 -B scripts/update_sale_offers.py --source osaka-sale-offers --offline
python3 -B scripts/update_sale_offers.py --source shinshiro-sale-offers --offline
```

## 近畿の駅別成約年報

公益社団法人近畿圏不動産流通機構の[年刊市況レポート](https://www.kinkireins.or.jp/nenpo/)の表23（中古マンション）と表26（土地）を読み取ります。2016〜2025年度のExcelで確認しました。年度は4月から翌年3月です。路線と駅ごとの成約件数、平均価格、平均㎡単価、平均面積、中古マンションの平均築年数が分かります。

- 駅の集計範囲は町域や駅からの一定半径とは一致しません。1件の成約は件数のみを残します。原表に行がない場合は0件とみなしません。
- 成約物件の構成や平均築年数は年度によって異なります。平均値から特定の住戸の査定額や値下げ幅は求められません。駅別の売出価格、在庫価格、築年帯別の価格もこの2表にはありません。
- [2025年度の集計条件](https://www.kinkireins.or.jp/webkanri/kanri/wp-content/uploads/2026/09/c7a605047ca8752a2a178285354e5590.pdf)では専有面積・土地面積10㎡以上が対象で、沿線・駅が未入力の物件などは除かれる場合があります。2016〜2020年度の注記に同じ下限の明記はありません。月報の土地は50〜350㎡のため、月報と年報は別の系列です。

### 個人用の取得と確認

出典を明示した引用と、年報データをまとめて再配布することは分けて扱います。後者の許諾は未確認のため、原本・数値・実行結果を公開Git、Actions、街模様の配信対象に含めません。以下はLinux・macOS、Python 3.12での例です。2016年度の旧形式XLSの読み取りに、既存の依存ファイルから `xlrd` を導入します。

```sh
market_dir="$HOME/.local/share/urban-ledger-market"
python3 -m pip install --require-hashes --only-binary=:all: -r requirements-housing-rent.txt

# 2016年度以降の全駅を保存し、鳳の行だけを表示
python3 -B scripts/collect_kinki_stations.py --store "$market_dir" --history --station 鳳

# 最新年度の確認。過年度の訂正を調べるときは --history を付ける
python3 -B scripts/collect_kinki_stations.py --store "$market_dir"

# 通信せず、保存した全原本を再検証してから表示
python3 -B scripts/collect_kinki_stations.py --store "$market_dir" --offline --station 鳳
```

駅名と任意の `--line` は原表の表記に完全一致する行を表示します。まず駅名だけで調べてください。年度によって路線名の表記が変わることがあります。同じ年度・物件種別・路線名・駅名が複数行あれば原表順に残し、合算しません。沿線欄の数値0は該当行だけ `"0"` とし、実在の路線に推定で割り当てません。

保存先は `<保存先>/kinki-stations/` です。`raw/<SHA-256>.zip` に原本を保存し、`current.json` の `editions` に年度、URL、ハッシュ、ETagを記録します。各年度の採用版の行を `rows` に保持し、`edition` が版の添字（0始まり）を示します。原本の訂正時は旧版も残します。読み取りや照合が失敗した場合は前の集計を維持します。

`fiscalYear` が年度、`propertyType` が `condo` または `land`、`line` と `station` が原表の路線・駅名です。`count` は件数、`priceManYen` は万円、`unitManYenM2` は万円/㎡、`areaM2` は㎡、中古マンションの `ageYears` は年です。`status` は価格・単価・面積が揃えば `available`、欠ければ `missing`、1件で非公表なら `suppressed` です。平均築年数の欠測は独立に `null` とします。

## 近畿の月別集計

出典は公益社団法人近畿圏不動産流通機構の[マンスリーレポート](https://www.kinkireins.or.jp/monthlyreport/)です。会員用の物件情報は使用しません。2026年12月号までの連続するExcel版で、2023年3月〜2026年11月を確認しました。

| 地域 | 中古マンション | 土地（面積50〜350㎡） |
|---|---|---|
| 近畿圏、2府4県 | 成約・新規登録・在庫 | 成約・新規登録・在庫 |
| 大阪市、堺市など24地域 | 成約・新規登録 | 成約・新規登録 |
| 大阪市北区、堺市西区など市区別の掲載地域 | 成約 | 収録なし |

地域別と市区別の表が重なる大津市・和歌山市の中古マンション成約は、値を照合して一度だけ収録します。市区別の区分と自治体の境界が対応しない場合などは独自IDを使います。収録した地域数は自治体の数と異なります。区の新規登録を求めたときに市の値を区の値として補いません。

### 手元での実行

Linux・macOSでPython 3.12を使います。中部だけPDFの読取に `pdftotext` も必要です。近畿・中部の表について再配布の許諾を確認できていないため、原表、集計値、端末出力は個人用とし、公開GitHub・Actions・街模様の公開APIに載せません。保存先は本人専用のGit作業ツリー外を指定します。

```sh
market_dir="$HOME/.local/share/urban-ledger-market"
python3 -B scripts/collect_sale_market.py --store "$market_dir" --source kinki --history --area 27140 --months 3
python3 -B scripts/collect_sale_market.py --store "$market_dir" --source chubu --history --area 23 --months 3

# 2回目以降の通常更新は --history を外す
python3 -B scripts/collect_sale_market.py --store "$market_dir" --source kinki
python3 -B scripts/collect_sale_market.py --store "$market_dir" --source chubu

# 保存した資料の検証と表示だけを行う。外部通信は行わない
python3 -B scripts/collect_sale_market.py --store "$market_dir" --source kinki --offline --area 27127 --months 12
```

初回の近畿は1冊に13か月分あるため、最新号から12か月間隔で過去号を選び、連続Excel版の初号までたどります。月ごとの全号を取り込む方式ではなく、過去号の差し替えをすべて検知できるわけではありません。通常更新は近畿の最新号と中部の直近15資料が対象です。近畿の収録期間に穴が空いた場合は `--history` で再取得します。[中部の対象地域と期間](chubu-reins.md)も参照してください。

- `<保存先>/<kinki または chubu>/raw/` に原表をハッシュ別に保存し、`current.json` に元の資料のURL・SHA-256・収録最終月と月別の値を保存します。再取得で変更がない場合は履歴を増やしません。再取得した版で訂正があれば旧原本も保存します。
- `rows` の各行は月、集計地域、物件種別、区分ごとの1件です。`edition` は `editions` の0始まりの添字です。重複月は新しい資料を優先します。`contract` は成約、`new` は新規登録、`inventory` は在庫です。
- `count` は件数、`priceManYen` は平均価格（万円）、`unitManYenM2` は平均㎡単価（万円/㎡）です。前月比は近畿では公表値 `publishedUnitChangePct`、中部では連続した月の表示単価からの試算です。対象数が少ないと、物件の違いだけで大きく変動する場合があります。
