# urban-ledger

「街模様」で街の変化を時系列で読むための公開データ集です。地域別のJSONは `data/published/`、全国の加工CSVは `data/derived/` にあります。地価・駅の全国ZIP、統計表のExcel・CSV、大阪市の標準宅地と医療費助成のPDFは[GitHub Releases](https://github.com/BootGeekun/urban-ledger/releases)に保管しています。原本目録、統計表の抜粋、その他の原本は `data/raw/` にあります。

公開データの閲覧だけなら原本の取得は不要です。再集計するときは、下記の各手順で必要な原本を復元します。復元コマンドの `--install` を省くと、取得前に対象と転送予定量を確認できます。[原本の保管先と復元手順](docs/raw-storage.md)で、調査ごとの保管単位、出典、利用条件、採用した版を確認できます。

[子育て・学校と人口の変化](docs/family-services.md)では、保育・学童・学校・医療費助成の対象地域、基準日、未掲載や計画改定の扱いを説明します。

[市区ごとの読み解きと月次更新](docs/regional-insights.md)では、人口・地価・家賃・住宅供給・成約などの公表値から、地域共通と4つの目的別の解説を作ります。[配信用の目録](data/published/regional-insights/current.json)で出典、採用版、集計条件を確認できます。[AIの下書き](docs/insight-drafts.md)と[開発計画の確認用レポート](docs/project-review.md)は手元にだけ保存します。

鉄道事業の開業目標・進捗資料、大型店届出、都市圏の開発計画などの観測方法（登録13出典・20収集対象のうち、定期取得は9出典・16対象）は、[変更履歴](docs/project-history.md)と[開発計画の定期収集](docs/development-discovery.md)にまとめています。住宅市場の月次統計は[成約価格・登録・販売量・取引件数の読み方](docs/housing-market.md)を参照してください。

[売出価格と売り物件の動向](docs/sale-market.md)では、市有物件の価格観測、近畿・中部の月別統計、[近畿の駅別成約年報](docs/sale-market.md#近畿の駅別成約年報)、手元の掲載履歴を分けて扱います。[4機構の地域別指標](docs/regional-reins.md)を定期収集します。各機構のPDF・Excel原本と個人の掲載履歴は公開リポジトリに含めません。

[開発事業と所在地の照合](docs/project-links.md)では、同じ事業に関する複数の資料、工区・棟、関連する別事業を区別します。初回からAIで照合でき、判断の根拠を手元で検証できます。

収集の仕組みは[定期起動から採用まで](docs/collection-pipeline.md)にまとめています。統計の出典別ジョブ、開発計画の収集対象別ジョブ、手動確認、レビュー待ちの調べ方、原本からの再検証を説明します。

| 系列 | 初回の収録範囲 | 地域別に読める値 |
|---|---|---|
| 国土交通省「地価公示」 | 全国の2007〜2026年。過去の行政区域を含む1,643コード | 各年・用途別の標準地数と公示価格の中央値（円/㎡）。拡張版は平均値と比較可能な地点の前年比も収録。[地域別目録](data/published/land-prices/current.json)・[拡張版](data/published/land-rollups/current.json) |
| 国土交通省「地価公示 鑑定評価書」 | 47都道府県の2022〜2026年版から、2021〜2025年の相続税路線価を抽出 | 地価公示の標準地に面する道路の路線価と同年の公示地価。地点番号の変更や、倍率・記載なし・照合保留の件数を区別。[目録](data/published/appraisal-roads/current.json)・[出典と照合方法](docs/appraisal-roads.md) |
| 国税庁「財産評価基準書 路線価図」 | 堺市西区の図番号40418、2018〜2026年分 | [年ごとの原典と差し替え履歴](docs/nta-road-maps.md)。図のURL、サイズ、SHA-256を記録し、道路区間の読取りは人が確認 |
| 総務省「固定資産の価格等の概要調書」 | 2016〜2025年度、各年1,719団体。政令市は市計、東京都特別区は23区計 | 宅地計と用途3区分の評価総地積・決定価格・課税標準額、家屋計と木造・木造以外の棟数・床面積・決定価格。[目録](data/published/property-assessments/current.json)・[出典・単位・再生成](docs/property-assessments.md) |
| 大阪市「固定資産税路線価及び標準宅地一覧表」 | 2024〜2026年度、全24区の標準宅地3,092地点 | 主要街路の修正前の路線価と年度別の修正率・修正後の参考値。各戸の税額は含まない。[目録](data/published/osaka-standard-roads/current.json)・[出典・算出方法](docs/osaka-standard-roads.md) |
| 総務省「地方財政状況調査」 | 2015〜2025年度、各年度1,718市町村と東京都課税分（主に23区） | 純固定資産税の土地・家屋・償却資産と、都市計画税の土地・家屋の決算額。現年課税分の調定済額と収入済額を別に収録。[目録](data/published/property-tax-receipts/current.json)・[出典・範囲・再生成](docs/property-tax-receipts.md) |
| 大阪市・新城市の売出価格 | 2026年12月14日に大阪市阿倍野区の居宅3件、愛知県新城市の宅地16区画を初回観測 | 市が提示した価格、面積、掲載状態と前回観測からの価格差。[大阪市](data/published/osaka-sale-offers/current.json)・[新城市](data/published/shinshiro-sale-offers/current.json)・[収録範囲と出典](docs/sale-market.md) |
| 不動産流通推進センター「指定流通機構の物件動向」 | 2018年1月〜2026年11月。全国・47都道府県・10広域 | 中古マンション・中古戸建ての成約報告件数、平均価格、平均面積、平均築年数など。[地域別目録](data/published/reins-monthly/current.json) |
| 不動産流通推進センター「指定流通機構の活用状況について」 | 2022年1月〜2026年10月。全国・10広域 | 売り・賃貸の物件種別ごとの新規登録、成約報告、月末総登録件数。[地域別目録](data/published/reins-activity/current.json) |
| 国土交通省「既存住宅販売量指数」 | 2008年1月〜2026年8月。全国・9地方・3都市圏・3都府県 | 住宅5区分の季節調整済み指数、前月比、季節調整前のサンプル数。[16地域の時系列](data/published/existing-home-sales-volume/current.json) |
| 国土交通省「不動産取引件数・面積」 | 2008年4月〜2026年8月。全国・9地方・3都市圏・3都府県 | 土地と建物の登記を突合できたマンションの件数・面積。[地域別目録](data/published/condo-transactions/catalog.json) |
| 国土交通省「土地取引規制基礎調査概況調査結果」 | 2005年4月〜2026年2月。「市町村一括」表に掲載された全国の市区町村 | 登記申請単位の月別土地取引件数。集計範囲は年によって異なる。[全体目録](data/published/land-transaction-counts/current.json)・[大阪府内の目録](data/published/land-transaction-counts/catalogs/27.json) |
| 総務省「小売物価統計調査」の民営家賃 | 2000年1月〜2026年10月。過去の掲載地域を含む95コード | 調査対象都市における住宅3.3㎡当たりの月額（円）。[地域別目録](data/published/retail-rent/current.json) |
| 総務省「住宅・土地統計調査」の民営借家の平均家賃・家賃帯別戸数 | 2013年は全国・47都道府県・988市区、2018年・2023年は原表各1,039地域 | 建て方・延べ面積別の1住戸当たり月額（円）。家賃0円を除く公式平均と家賃帯別の公表戸数（0円・不詳を含む）。[地域別目録](data/published/housing-rent/current.json) |
| 総務省「住宅・土地統計調査」の建築時期別家賃 | 全国・47都道府県・21大都市。全構造は2018年・2023年、木造・非木造は2013年も掲載 | 民営借家の居住室1畳当たり月額（円、共益費・管理費を除く）。[地域別目録](data/published/construction-period-rent/current.json) |
| 総務省「住宅・土地統計調査」の住宅数と空き家 | 2013年・2018年・2023年の全国・47都道府県・原表掲載市区町村 | 総住宅数、居住世帯あり・なし、空き家、空き家のうち賃貸用（戸）。[地域別目録](data/published/housing-stock/current.json) |
| 総務省「住民基本台帳に基づく人口、人口動態及び世帯数調査」 | 全国・都道府県・市区町村・郡・島しょ | 2014〜2026年の各年1月1日現在の登録人口・世帯数と、2013〜2025年の人口動態。転入・転出は国内・国外別にも収録。[地域別目録](data/published/resident-registry/current.json) |
| 総務省「住民基本台帳に基づく人口、人口動態及び世帯数調査」の年齢階級別人口 | 全国・都道府県・市区町村・郡・島しょ | 2014〜2026年の1月1日現在の登録人口、0〜14歳・15〜64歳・65歳以上の公表内訳、総数との差。[地域別目録](data/published/resident-ages/current.json) |
| 総務省統計局「住民基本台帳人口移動報告」 | 2018〜2025年の全国・47都道府県・市区町村等、延べ15,712地域年 | 国内の転入超過数。全年齢、5歳階級、年齢3区分を収録。[配信目録](data/published/migration-by-age/current.json) |
| 国立社会保障・人口問題研究所「日本の地域別将来推計人口」 | 2023年推計。都道府県・市区町村1,953コード。2020年は国勢調査、2025〜2050年は5年ごとの推計 | 総人口・年齢階級と浜松市参考表。[配信目録](data/published/population-projections/current.json)・[合算地域と利用条件](docs/population-projections.md) |
| 総務省・経済産業省「経済センサス‐活動調査」 | 2021年6月1日。全国・都道府県・市区町村等1,966地域 | 事業所数・従業者数・産業大分類19区分。[配信目録](data/published/economic-census/current.json)・[分母と利用条件](docs/economic-census.md) |
| 総務省統計局「国勢調査」の昼間人口 | 2015年・2020年の全国・47都道府県・市区町村等、各年1,965地域 | 常住人口、昼間人口、流出入人口と昼夜間人口比率を各年の行政区域で収録。[配信目録](data/published/census-daytime/current.json) |
| 総務省統計局「令和7年国勢調査」の町丁・字別人口と世帯数 | 全国47都道府県の2025年10月1日現在。原数値の小地域集計 第1-2表 | 市区町村・区別の地域ファイルに町丁・字の人口総数と世帯数を掲載。[地域別目録](data/published/census-small-areas/current.json) |
| 総務省統計局「令和7年国勢調査」の住宅の所有関係 | 全国47都道府県の2025年10月1日現在。小地域集計 第7-1表（不詳補完値） | 市区町村・区別に「住宅に住む一般世帯」「民営の借家」の公表値を掲載。[地域別目録](data/published/census-rental-tenure/current.json) |
| 国土交通省「国土数値情報」の駅別乗降客数 | 全国の駅コード付き系列と、鳳駅（堺市西区）・函館駅（函館市）の個別系列 | 2011〜2024年度の1日当たり乗降客数（人/日）。[全国駅データ](data/published/station-directory/current.json)・[地域別目録](data/published/station-passengers/current.json) |

## 地価公示

地価の原本は国土交通省「国土数値情報（地価公示データ）」です。2007〜2018年の原本・加工データには国土数値情報の「商用可」の利用条件、2019年以降にはCC BY 4.0が適用されます。市区町村別集計と地域別JSONは街模様が作成しました。[出典](https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-L01-2026.html)・[旧約款「商用可」](https://nlftp.mlit.go.jp/ksj/other/agreement_02.html)・[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)・[過去年の目録](data/raw/land-prices/historical/manifest.json)・[近年の目録](data/raw/land-prices/manifest.json)

過去年の原本目録と公開目録には、収集時の利用条件へのリンク（`agreement_01.html`）が残っています。2007〜2018年の再利用時は上記の旧約款と[年別の利用条件](docs/land-sources.md)をご確認ください。

2007〜2026年の全国一括L01を使用し、各年1月1日の公示価格を市区町村・区コードと用途コードごとに集計します。公開用の地域別JSONは `areaCode` と `annual` を持ちます。各年次行には `year`、`useCode`、`pointCount`（正の価格が掲載された標準地の件数）、`medianYenPerM2`（その価格の中央値、円/㎡）が入ります。中央の2価格の平均に端数があれば0.5円単位で保持します。[最新版の目録](data/published/land-prices/current.json)

各年の原本の5桁コードで集計し、合併・再編で使われなくなったコードの履歴も保持します。行政区域、標準地の選定、用途区分が変わるため、同じコードの中央値でも地点や区域の構成が年によって異なります。準工業地と市街化調整区域内の現況宅地は2013年版以降にその用途コードでの掲載がありません。価格0の地点や正の価格が掲載されていない年・用途は省き、過年度の価格欄による補完は行いません。2026年版までに集計した20個の原本では当年価格が0の行はありません。

```sh
python3 -B scripts/land_restore.py --series L01 --install
python3 -B scripts/publish_land_prices.py --through 2025 --output /tmp/land-prices-2025
python3 -B scripts/publish_land_prices.py --through 2026
```

標準ライブラリのみを使い、保管済みZIPのサイズ・SHA-256・行数を照合してオフラインで再生成できます。地域ファイルはローカルでは `areas/<5桁コード>.json` に保存し、`current.json` には出典、年別の利用条件、原本の照合結果、地域ファイルのSHA-256と配信用の `versions/<版>/<5桁コード>.json` を載せます。

### 最新の標準地と価格履歴

`land-points` は最新年の1月1日現在の標準地一覧です。2026年版は原本どおり1,527地域・25,565地点を収録します。市区町村・区のうち地点が公表された5桁コードごとの掲載です。地域一覧、各地域ファイルと原本のSHA-256、調査日、対象の5年は `current.json` で確認できます。[標準地の目録](data/published/land-points/current.json)

`areas/<5桁コード>.json` は `areaCode`、基準日 `asOf`、年の配列 `years`、標準地の配列 `points` を持ちます。同じ地域の標準地は用途コード `useCode` と3桁の連番 `pointNumber` の組で識別します。所在・地番と住居表示、座標（経度・緯度）、用途、周辺の土地利用（L01_047）、最寄りの交通施設（駅・バス停等）、道路距離・近接区分はすべて最新年の記載です。道路距離0 mは近接区分と併記される原本値です。例えば堺市西区の商業地 `005`・`003` は鳳駅前広場に面し、2026年の公示価格は435,000円/㎡です。[堺市西区の標準地](data/published/land-points/areas/27144.json)

`siteAreaM2` は最新の基準日時点の標準地の地積（L01_027、㎡）、`zoning` は同日時点の都市計画の用途地域（L01_051）です。用途地域は製品仕様の日本語名で、原表の記載なし（`_`）は `null` とします。旧版には両項目がありません。2026年の横浜西-7は地積96㎡で第一種住居地域、札幌東-15は1,763㎡で近隣商業地域です。地価公示での標準地の用途区分は、いずれも住宅地です。地積と用途地域の掲載時点は `asOf` を参照してください。[地価公示の製品仕様書](https://nlftp.mlit.go.jp/ksj/gml/product_spec/KS-PS-L01-v4_0.pdf)

`pricesYenPerM2` と `historyChanges` はともに `years` と同じ順です。価格は最新年版にある直近5年の欄を選定年次フラグと照合し、未選定・休止の年を `null` で表します。これは同じ原本のより古い `earlierHistory` と重複しない範囲です。どちらも最新年版に掲載された地点だけが対象で、廃止地点や旧版原本だけにある地点は含みません。`historyChanges` の14桁は原表どおりの属性移動で、先頭桁が選定状況を表します。全桁0は未選定、全桁9は休止です。例えば堺西の商業地 `005`・`003` は2025年に標準地番号が変わり、その年の先頭桁は2です。現在の地番・住居表示・用途・交通条件を過去の値として使用することはできません。[項目と属性移動の定義](https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-L01-2026.html)

直近5年より前に公示価格がある地点では、同じ地域ファイルの地点に `earlierHistory` が入ります。`firstYear` は最新年版原本に価格が収録された最初の年です。`pricesYenPerM2` と `historyChanges` はその年から `years[0]` の前年まで1年ずつ並び、価格と属性移動の位置が一致します。1983年の属性移動は原本に欄がないため `null` です。これは過去の各年版を束ねた完全な地点台帳ではなく、最新年版原本に残る地点について同じ原本から読み取れる履歴です。2026年版では最長1983〜2026年、`earlierHistory` は24,461地点、1983年の価格があるものは3,365地点、そのうち1983〜2026年の44年すべてに価格があるものは3,309地点です。[標準地の目録](data/published/land-points/current.json)

```sh
year=$(python3 -c 'import json, sys; print(max(row["year"] for row in json.load(sys.stdin)["archives"]))' \
  < data/raw/land-prices/manifest.json)
python3 -B scripts/land_restore.py --series L01 --year "$year" --install
python3 -B scripts/publish_land_points.py --output /tmp/land-points
```

最新の全国ZIPだけを使い、オフラインで原本SHA-256とDBF・GeoJSONの地点番号・当年価格を照合してから出力します。新年版または最新年版の訂正では、原本と集計データと同じ年次更新PRに全地域の差分を含めます。過去年版だけの訂正時も、標準地一覧は引き続き最新年版原本を参照します。

### 標準地の周辺にある駅の乗降客数

`land-station-context` は地価公示の最新標準地ごとに、国土数値情報S12の駅を表す線形までの概算直線距離と、最新収録年度の公表値を一意に対応付けられる駅・事業者・路線の系列を掲載します。初版の組み合わせは地価公示の2026年1月1日とS12の2011〜2024年度です。1,527地域の25,565地点のうち14,168地点に1,000 m以内の候補があります。[地域別目録](data/published/land-station-context/current.json)・[駅別乗降客数原表](https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-S12-2024.html)

各地域ファイルの `points` は用途コードと標準地の連番を `000-005` のように結んだキーを持ちます。`nearbyGeometryCount` は1,000 m以内のS12線形地物の数で、同じ駅の複数の線形、過去の線形、コードがない線形も含みます。候補が空の場合は、範囲内の線形が0本か、この版の公表値を一意に対応付けられない線形のみかが分かります。`straightLineDistanceM` はS12の代表線形に対する直線距離の概算です。地価公示に載る最寄り交通施設までの道路距離は `land-points` にあります。[堺市西区の例](data/published/land-station-context/areas/27144.json)

年間系列は地域ファイルの `profiles` に駅コードごとに一度記録します。同じ駅名・グループでも事業者や路線ごとに原表の公表系列を確認できます。公表された0は `0`。それ以外は原表の重複・データ有無コードや原注を付け、データなし、非公開、駅なし、他路線記載、元データの不整合などの理由とともに `null` とします。2024年度版のコードなし237地物のうち当年度の公表値を持つ地物は0件です。乗降客数は事業者の資料に基づく1日当たりの値です。[利用条件](https://creativecommons.org/licenses/by/4.0/)・[S12の原本目録](data/raw/station-passengers/manifest.json)

`current.json` に両原本のSHA-256と `landPointsVersion` を記録します。地点番号が同じまま選定替えされる年もあるため、照会先の `land-points` と `landPointsVersion` が一致する組み合わせで参照します。L01の新年版・最新年訂正では、関係する成果物を同じ地価の更新PRに含めます。S12の新年度・採用版の訂正を検知した場合は、既存2駅の掲載版と周辺駅を同じレビュー用PRで再生成します。S12の製品仕様、年度別のコード、選定ルールに変更があった場合は原本の定義を確認します。

### 全国の駅名検索と年度別乗降客数

`station-directory` は同じS12原本を使った版付きの全国索引・年度系列です。目録の `current.json` と版が一致する `index.json`、駅コード先頭4桁ごとの `shards/*.json` を取得し、目録のSHA-256で検証します。2024年度版は2011〜2024年度の駅コード付き10,187系列を収録し、当年度に公表値がある系列は7,770件です。原本の10,534地物には駅コードなしが237件あり、当年度の公表値は0件、過年度に公表値があるものは186件です。既存の `station-passengers` は所在地を確認した鳳・函館の2駅だけ、`land-station-context` は地価公示標準地の周辺候補を収録します。全国索引は駅・事業者・路線別に検索するためのもので、グループ別に値を合算しません。[全国駅データの目録](data/published/station-directory/current.json)・[国土交通省の原表](https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-S12-2024.html)

`index.json` の検索行は `[駅コード, 駅名の位置, グループコード, 事業者の位置, 路線の位置, 最新収録年度の状態の位置]` です。数値の駅・グループコードは6桁に戻し、位置は `names`、`operators`、`lines`、`statuses` の0始まりの添字として使います。駅コードの先頭4桁に対応する `shards/<4桁>.json` に、事業者・路線別の年度系列と原表備考があります。コードは `current.json` の版と組にして扱い、目録に記録したSHA-256で索引と年度系列を検証します。公表値0と欠測を区別し、別路線計上や駅なしも年度別に記録します。

```sh
python3 -B scripts/table_restore.py --prepare station-passengers --install
python3 -B scripts/publish_station_directory.py --output /tmp/station-directory
```

S12の新年度・採用版の訂正では、全国索引・既存2駅・標準地周辺駅を同じZIPから生成し、同じレビュー用PRに差分を含めます。

```sh
python3 -B scripts/table_restore.py --prepare station-passengers --install
python3 -B scripts/publish_station_passengers.py
python3 -B scripts/publish_land_station_context.py
```

### 駅の近くに標準地がある地域

`station-land-areas` は、駅・事業者・路線ごとに、そのS12代表線形の1,000 m以内に地価公示の標準地がある地域を収録します。地域ごとの `pointCount` は標準地の数、`nearestDistanceM` は最も近い標準地までの概算直線距離です。`areaCode` は標準地の所在地域を示します。駅の所在地は推定していません。地域名は地価公示の地域カタログで確認できます。[駅別目録](data/published/station-land-areas/current.json)・[地域カタログ](data/published/land-rollups/catalog.json)

2026年1月1日の地価公示と2024年度までのS12を使った版では、全国の10,187駅系列のうち5,867系列に近傍の標準地があり、複数の地域にまたがるのは1,458系列です。集計は `land-station-context` の候補を使うため、S12の最新収録年度に公表値と代表線形を一意に対応付けられる系列が対象です。その条件を満たさない系列や圏内に標準地がない系列には空配列が入ります。最新年度の公表状態は `station-directory` で確認できます。[標準地別の候補](data/published/land-station-context/current.json)・[全国駅データ](data/published/station-directory/current.json)

例えば駅コード `000227`（札幌・JR北海道・函館線）は先頭4桁が `0002` です。`current.json` の `shards["0002"]` にあるパスとSHA-256で同じGitコミットのファイルを検証し、キー `000227` を確認します。配列は `nearestDistanceM`、次いで `areaCode` の昇順です。先頭の `01102` には5地点あり、最も近い地点は概算116 mです。目録にはS12の原本SHA-256と `stationDirectoryVersion`、`landPointsVersion`、`landStationContextVersion` があり、併用する各データの版を照合できます。[札幌駅を含むファイル](data/published/station-land-areas/shards/0002.json)

```sh
python3 -B scripts/publish_station_land_areas.py --output /tmp/station-land-areas
```

最新の地価公示または採用中のS12が変わると、既存の更新PRに同じ版の集計差分が入ります。駅索引の仕様や目録を変更するときも、同じS12原本を使う場合を含め、索引と集計を同じコミットで再生成します。オフラインで別の生成結果を使うときは `--context` と `--directory` を指定します。

### 平均値と同一地点の前年比

`land-rollups` は地価公示の拡張版です。市区町村・区のほか、47都道府県、20政令指定都市、東京都特別区部を収録します。都道府県は2桁、その他は5桁の地域コードを使います。市全体は当年に属する区の標準地をまとめて集計します。指定都市への移行前に使われた市のコードや廃止された区のコードも、それぞれの掲載年で参照できます。[拡張版目録](data/published/land-rollups/current.json)

地域別の `annual` 行は従来の標準地数と中央値に加え、算術平均 `meanYenPerM2` を持ちます。同じ用途・集計範囲に属する継続地点と標準地番号変更地点のうち、前年地点を確認できた件数を `matchedPointCount`、地点ごとに小数第1位へ丸めた公示価格前年比の中央値を `medianChangePct` に掲載します。中央値は中央の2値の平均も保持します。確認した比較対象が0件の区分は件数を `0`、中央値を `null` とします。前年地点を確認できなかった同一用途の地点がある場合は、当年の地域・用途ごとに `unverifiedPreviousPointCount` を記録します。

2008〜2021年は国の原本に記載された前年用途コードと連番を使い、両年の公示価格から前年比を計算します。同一市区町村の候補は2008〜2013年版では地番・住居表示または座標、2014〜2021年版では原本に収録された前年価格も使って照合します。2014〜2021年版で同一市区町村内の住所と座標がともに異なる場合は、街模様の検証条件として、座標間の距離が100m以内の候補に限って照合します。市区町村コードが変わった地点は、同一都道府県で前年用途コード・連番と座標が一致し、収録済みの前年価格があればその値も一致した場合に確認済みとします。座標の一致は、GMLの精度に合わせて緯度・経度を小数第8位に丸めて判定します。候補が一意に定まらない地点は集計対象から外します。[国土数値情報の仕様](https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-L01-v3_0.html)

2022年以降は当年のGeoJSONとDBFの全地点、計算した前年比と公式値、当年に記録された前年価格と前年DBFの地点番号・価格を照合しています。3.1版は用途コード・連番と当年の市区町村コードで前年DBFを確認します。年次目録の `comparison` は照合方法、当年・前年原本を特定する情報、全国の照合・未確認件数を示します。2007年は前年原本が収録範囲外のため `rateUnavailableReason` は `previous_archive_unavailable` です。

検索用の `catalog.json` には地域コード・名称・別表記・分類・親地域・初年と終年を記録します。名称は総務省の2024年1月1日版コード一覧と浜松市の改正一覧を参照し、該当コードがない場合はL01の最終掲載年の調査上の名称を採用します。各項目の `nameSource` は総務省コード一覧（`mic_code_list`）、国土交通省調査の表記（`mlit_survey`）、e-Statの東京都特別区部（`estat_special_ward_area`）を区別します。初年と終年の間に欠測年があり得るため、実際の掲載年・用途は地域別 `annual` を参照してください。目録の `catalog` にはカタログのファイル名とSHA-256を掲載します。[地域カタログ](data/published/land-rollups/catalog.json)・[総務省のコード一覧](https://www.soumu.go.jp/denshijiti/code.html)・[利用条件](https://www.soumu.go.jp/menu_kyotsuu/policy/tyosaku.html)

```sh
# 平均値と前年比の集計には2007年から指定年までの全ZIPを使用
python3 -B scripts/land_restore.py --series L01 --install
python3 -B scripts/publish_land_rollups.py --through 2026
```

## 民営家賃

**月次の民営家賃**は総務省「小売物価統計調査（動向編）」の品目3001、住宅の延べ面積3.3㎡当たりの月額です。`python3 scripts/fetch_retail_rent.py` はe-Statの公開統計表ビューから、当該品目について利用可能な全地域・全月を1表で取得します。公開画面のデータ形式に依存するため、地域・年月・品目・ページング・単位のいずれかが合わない応答は採用しません。`--offline` は保存済み原本を検証します。[出典表](https://www.e-stat.go.jp/dbview?sid=0003421913)・[統計局の調査概要](https://www.stat.go.jp/data/kouri/doukou/1.html)・[e-Stat利用規約](https://www.e-stat.go.jp/terms-of-use)

データ定義と表の応答原本をSHA-256で識別し、取得日時・範囲と以前の版への参照を記録します。`python3 scripts/extract_retail_rent.py` は都市コード・月ごとの数値と原本への参照をCSVに出力します。対象外と分かる期間は省き、値が得られないセルは原表の記号を保ちます。2026年10月版の対象は過去の掲載地域を含む95コードで、同月に価格が掲載されたのは81地域。堺市（27140）の初出値は2010年1月です。[原本目録](data/raw/rent/retail-prices/current.json)・[地域別の加工CSV](data/derived/rent/retail-prices/monthly.csv)

地域別JSONの `changes` には、調査地区の変更月と出典を記録します。2009年1月の石巻市と2010年1月の浦安市・新潟市・静岡市・浜松市・岡山市・今治市の設定替えは `scope` が `city` です。総務省は変更前の家賃に乗じるリンク係数を公表しており、`linkFactor` に公表桁数のまま収録します。配信値にはリンク係数を適用していません。`hasPreChangeObservations` が `false` の系列は、変更前の掲載値がありません。[2009年の設定替え](https://www.stat.go.jp/data/kouri/doukou/2009np/pdf/6koutai.pdf)・[2010年の設定替え](https://www.stat.go.jp/data/kouri/doukou/2010np/pdf/6koutai.pdf)

## 住宅・土地統計調査の民営借家の平均家賃

調査日は2013年、2018年、2023年の10月1日です。民営借家（専用住宅）の建て方・延べ面積別に、家賃0円を除く1住戸当たり1か月の公表平均を円単位で収録します。原表の平均欄は2013年第84・96・113表のAF列、2018年第131表のAG列、2023年第130表のAA列です。[2013年の調査結果](https://www.stat.go.jp/data/jyutaku/2013/tyousake.html)・[2018年の原表表示](https://www.e-stat.go.jp/dbview?sid=0003356469)・[2023年の原表表示](https://www.e-stat.go.jp/dbview?sid=0004021532)

`current.json` に調査年・定義・区分コード・公表記号・原本と各地域ファイルのSHA-256を掲載します。`areas/<5桁地域コード>.json` の `annual` は、調査年ごとの原表の地域名、地域識別コード、建て方と延べ面積をキーとする `values` を持ちます。原表の数値0（表章単位未満）、記号 `-`（該当数値がない、または数値が得られない）、空欄（`null`）、掲載行のない組み合わせ（キーなし）を区別します。建て方「その他」は延べ面積総数だけ掲載されます。例えば2023年の建て方総数・30〜49㎡は大阪市北区（`27127`）79,427円、堺市西区（`27144`）59,262円、横浜市西区（`14103`）93,718円です。[公表目録](data/published/housing-rent/current.json)・[2018年の利用上の注意](https://www.stat.go.jp/data/jyutaku/2018/pdf/riyou.pdf)・[2023年の利用上の注意](https://www.stat.go.jp/data/jyutaku/2023/pdf/riyou.pdf)

同じ地域・年・建て方・延べ面積の `rentBandCounts` には、`current.json` の `rentBands` 順に、家賃の総数、0円、金額帯、不詳の公表戸数を収録します。金額帯の下端は含み、上端は含みません。例として2023年の大阪市北区・建て方総数・30〜49㎡は総数12,600戸、月8万円以上9万円未満3,040戸です。平均家賃の集計対象からは家賃0円が除かれます。記号・空欄を0戸に置き換えず、表示単位に丸めた内訳の合計から総数を求めません。2013年の21大都市は、他の市区と同じ第84表の戸数を使います。例えば大阪市・30〜49㎡の総数は第84表で164,560戸、第96表では164,600戸です。

2013年は第113表から全国、第96表から47都道府県の原表値を収録します。第96表の21大都市は第84表の市区データとの照合に使います。各地域の地名と7桁の原表地域識別子 `sourceAreaIdentifier` を保持します。`yearlyVerification` の2013年欄では `areaSources` が全国・都道府県ごとの出典、`defaultAreaSource` が市区の平均家賃表です。市区の家賃帯別戸数は、`municipalArchiveSources` から都道府県コードで第84表の原本を選びます。2013年に原表がない3市は `annual` に2013年の行がありません。建て方総数・30〜49㎡は全国58,869円、北海道45,579円、大阪府59,571円です。[全国の第113表](https://www.e-stat.go.jp/stat-search/files?stat_infid=000028504577)・[大阪府の第96表](https://www.e-stat.go.jp/stat-search/files?stat_infid=000028111167)・[市区の第84表](docs/housing-rent-2013-table84.md)

出典は総務省統計局「住宅・土地統計調査」（e-Stat）です。2013年のXLS 95冊と2018年・2023年のXLSX各1冊を取得時の内容で保存し、街模様が平均欄、家賃帯別の戸数と地域・分類情報を抽出しました。原本目録に閲覧ページと原本ごとの取得URL、取得日、サイズ、SHA-256を記載しています。[原本目録](data/raw/housing-rent/manifest.json)・[2013年の市区原本目録](data/raw/housing-rent/2013/manifest.json)・[2013年の全国・都道府県原本目録](data/raw/housing-rent/2013-geographies/manifest.json)・[e-Stat利用規約](https://www.e-stat.go.jp/terms-of-use)

```sh
python3 -m venv /tmp/housing-rent-env
/tmp/housing-rent-env/bin/python -m pip install --require-hashes --only-binary=:all: -r requirements-housing-rent.txt
python3 -B scripts/table_restore.py --source housing-rent --install
/tmp/housing-rent-env/bin/python -B scripts/publish_housing_rent.py --output /tmp/housing-rent
```

2013年のXLS用にハッシュを固定した `xlrd` を使います。インストール後の再生成はオフラインで実行できます。原本の欠落、サイズ・SHA-256の不一致、表の構造変更があれば公開JSONの書き込み前に失敗します。欠落や破損があれば目録と同じ原本を復元してください。配布元で訂正された原本に切り替える場合は、出典、平均列、地域と分類、前版との差分を確認して原本目録と公開JSONを更新します。

## 民営借家の建築時期別家賃

2018年10月1日と2023年10月1日の住宅・土地統計調査から、専用住宅の民営借家に住む主世帯の支払家賃を、居住室1畳当たりの月額で収録します。2018年第108-2表のM列と2023年第107-2表のH列を使用。共益費・管理費を別に集計する指標にそろえるため、それらを加えた2018年第109-2表・2023年第108-2表は採用していません。居住室には居間・寝室などを含み、畳のない部屋は3.3㎡を2畳に換算します。家賃0円の集計上の扱いは原表・用語の解説からは確認できません。[2018年の原表](https://www.e-stat.go.jp/stat-search/files?stat_infid=000031865869)・[2023年の原表](https://www.e-stat.go.jp/stat-search/files?stat_infid=000040210035)

掲載範囲は両年とも全国・47都道府県・21大都市です。東京の特別区部は23区全体の公表値で、大都市の各区には値を割り振りません。年ごとの建築年代の原文とセル番地を保存し、同じ範囲だけに共通の比較キーを付けます。1950年以前は始期のない区分です。総数には建築時期不詳も含まれます。数値の0・空欄・記号を区別し、表に標本数や標準誤差がないため少数を判定しません。年の差は調査ごとの公表平均の差です。[2018年の集計事項一覧](https://www.e-stat.go.jp/stat-search/files?stat_infid=000031869612)・[2023年の集計事項一覧](https://www.e-stat.go.jp/stat-search/files?stat_infid=000040211482)

木造・非木造は、2013年の全国第101表と府県別第85表のO・P列からも収録します。全国の値は入居時期の総数、各地域とも共益費・管理費を含まない欄を採用します。2013年の木造には防火木造を含みます。木造と非木造を合成した2013年の家賃は収録しません。3調査年で共通する建築時期は1950年以前、1971〜1980年、1981〜1990年、2001〜2005年、2006〜2010年です。[2013年の集計事項一覧](https://www.stat.go.jp/data/jyutaku/2013/pdf/koumoku.pdf)・[2013年の用語の解説](https://www.stat.go.jp/data/jyutaku/2013/1.html)

原本50冊は e-Stat から取得時の内容で保持し、出典と加工を明記します。原本のSHA-256・調査年と列・69地域×11行を検証した上で、固定版のXLS読み取り依存を用意します。`python3 -B scripts/table_restore.py --source rent --install` で表を復元すると、`python3 scripts/publish_construction_period_rent.py` で地域別JSONを再生成できます。[2018年・2023年の原本目録](data/raw/rent/construction-period/manifest.json)・[2013年の原本目録](data/raw/rent/construction-period/2013/manifest.json)・[e-Stat利用規約](https://www.e-stat.go.jp/terms-of-use)


## 住宅・土地統計調査の住宅数と空き家

2013年・2018年・2023年の各10月1日午前零時現在の住宅数の推計を収録します。2013年は確報第1表、2018年・2023年は住宅及び世帯に関する基本集計第1-2表から抽出します。住宅の種類を限定しない調査時点の住宅ストックです。各暦年に始まった工事は着工統計で扱います。[2013年の全国・都道府県等](https://www.e-stat.go.jp/dbview?sid=0003099761)・[2013年の市区町村](https://www.e-stat.go.jp/dbview?sid=0003099766)・[2018年の第1-2-1表](https://www.e-stat.go.jp/dbview?sid=0003355290)・[2023年の第1-2-1表](https://www.e-stat.go.jp/dbview?sid=0004021421)

地域別の `annual` 行は総住宅数 `totalDwellings`、居住世帯あり `occupiedDwellings`、居住世帯なし `unoccupiedDwellings`、空き家全体 `vacantDwellings`、そのうち賃貸用 `rentalVacantDwellings` を持ちます。居住世帯なしには一時現在者のみの住宅、空き家、建築中の住宅が含まれます。賃貸用は新築・中古を問わず、賃貸のために空き家になっている住宅です。2013年・2018年の「賃貸用の住宅」と2023年の「賃貸用の空き家」は各年の用語解説でこの定義を確認しています。[2013年の用語解説](https://www.stat.go.jp/data/jyutaku/2013/pdf/giy14_1.pdf)・[2018年の用語解説](https://www.stat.go.jp/data/jyutaku/2018/pdf/yougo.pdf)・[2023年の用語解説](https://www.stat.go.jp/data/jyutaku/2023/pdf/yougo.pdf)

全国・47都道府県と、原表に掲載された市区・人口1万5千人以上の町村を収録します。2013年は1,340地域、2018年は1,310地域、2023年は1,283地域で、計1,348コードです。同じコードで3回の掲載があるのは1,275地域です。コードが同じでも区域や調査範囲が異なる場合があります。原表の地域名と調査時点の区域を保ち、掲載のない地域・年は `annual` に行がありません。福島県の避難地域等は各年で抽出対象外の範囲が異なります。年別の `coverageExclusions` に、全域または一部を除いた市町村コード、影響を受ける全国・福島県、方法資料を記載します。[2013年の標本抽出方法](https://www.stat.go.jp/data/jyutaku/2013/pdf/sui_01.pdf)・[2018年の標本抽出方法](https://www.stat.go.jp/data/jyutaku/2018/pdf/sui_00.pdf)・[2023年の標本抽出方法](https://www.stat.go.jp/data/jyutaku/2023/pdf/sui.pdf)・[2018年の利用上の注意](https://www.stat.go.jp/data/jyutaku/2018/pdf/riyou.pdf)・[2023年の利用上の注意](https://www.stat.go.jp/data/jyutaku/2023/pdf/riyou.pdf)

公表値は標本誤差を含む推計値です。2013年は全国・都道府県が100戸単位、市区町村が10戸単位です。2018年・2023年は全国・都道府県・21大都市が100戸単位、それ以外の市区町村は10戸単位に四捨五入し、総数の不詳の扱いも含め内訳と総数が一致しない場合があります。例えば大阪市北区の2023年の総住宅数は103,050戸、居住世帯あり89,710戸、居住世帯なし13,350戸です。各項目を原表どおり収録します。数値0は表章単位に満たない値を示します。空欄は `null`、原表の `-` は `null` に `sourceMarkers` を併記します。`-` は賃貸用の2013年8件、2018年3件、2023年2件にあり、対象5項目に数値0と空欄はありません。[地域別目録](data/published/housing-stock/current.json)

2013年は全国・都道府県を収録するXLS1冊と、市区町村の府県別XLS47冊を保存しています。2018年・2023年はXLSX各1冊を保存しています。原本のサイズとSHA-256、原表の項目・単位・地域数を照合し、固定版のXLS読み取り依存を用意して再生成できます。2013年の各地域には、その地域の原本とセル番地を記載します。[2013年の原本目録](data/raw/housing-stock/2013/manifest.json)・[2018年・2023年の原本目録](data/raw/housing-stock/manifest.json)・[e-Stat利用規約](https://www.e-stat.go.jp/terms-of-use)

```sh
python3 -B scripts/table_restore.py --source housing-stock --install
python3 -B scripts/publish_housing_stock.py --output /tmp/housing-stock-rebuilt
diff -qr data/published/housing-stock /tmp/housing-stock-rebuilt
```

## 年代別に見る国内の転入超過・転出超過

[総務省統計局「住民基本台帳人口移動報告」](https://www.e-stat.go.jp/stat-search/files?stat_infid=000040428750) の年報から、男女計・外国人を含む移動者について、国内の転入者数から転出者数を引いた値を街模様が抽出・加工しています。同じ人が年内に複数回移動することがあります。2025年の大阪市中央区は全年齢で613人の転出超過、20代は1,081人の転入超過でした。これは各年代の居住人口の増減とは異なります。

この統計は住基ネットの月次情報を用い、転入者の従前住所から転出を集計します。市区町村の年次報告に基づく別系列 `resident-registry` の国内移動の内訳には使えません。[総務省統計局のQ&A](https://www.stat.go.jp/data/idou/qa-1.html#Q12)・[用語の解説](https://www.stat.go.jp/data/idou/2.html)・[利用上の注意](https://www.stat.go.jp/data/idou/riyou.html)

- `netMigration` は年齢不詳を含む原表の総数です。`byAge` は0〜4歳から90歳以上までの19階級、`unallocatedNet` は総数から19階級の合計を引いた差です。差を特定の年齢に割り振りません。20代は20〜24歳と25〜29歳の和です。
- 2018・2019年は第16-3表の各3分冊、2020〜2025年は第11-3表を使用します。0〜14歳、15〜64歳、65歳以上は5歳階級から計算し、2020年以降は原表の再掲3区分と照合しています。2023年まで各1,965地域、2024年以降各1,961地域を年ごとの区域で収録し、浜松市の旧7区と新3区は別コードで保持します。市部・郡部などの重複集計は原本に残します。
- [原本目録](data/raw/migration-by-age/manifest.json) に表ID、公表更新日、原本URLとSHA-256を記録しています。[e-Stat利用規約](https://www.e-stat.go.jp/terms-of-use) に従い、出典と加工の旨を示してください。年報の追加・訂正は原表の定義・地域コードとテストを確認して採用します。定期照会の追加はありません。

既存の `requirements-housing-rent.txt` の xlrd を使用します。`python3 -B scripts/table_restore.py --source migration-by-age --install` で表を復元し、`python3 scripts/publish_migration_by_age.py` で再生成します。全国の純移動が0になり、全19階級・総数で各区の合計が市計・東京都特別区部計、市町村等の合計が都道府県計になることも検証します。変更を取り込む前に公開データの再生成結果と照合します。

地域ごとの実ファイルは同じコミットの `data/published/migration-by-age/areas/<5桁コード>.json` です。目録の `areas` は版付きの論理パスです。2018・2019年の年別 `source` は第1分冊への入口です。原表をたどるときは地域コードの先頭2桁で `parts` を選びます。00〜12は第1分冊、13〜29は第2分冊、30〜47は第3分冊です。

## 通勤・通学と昼間人口

[2015年国勢調査・第1表](https://www.e-stat.go.jp/stat-search/files?stat_infid=000031586670) と [2020年国勢調査・第1-1表](https://www.e-stat.go.jp/stat-search/files?stat_infid=000032214141) の各10月1日の総数を使います。昼間人口は常住人口から通勤・通学による流出を引き、流入を足した統計上の人数です。従業地・通学地が不詳等の常住者を含みます。2020年にはその人数も原表の補足欄から収録しました。2015年の表には同じ補足欄がないため、値を推定していません。観光・買い物の人出や、特定の日に現地にいた人数は分かりません。昼夜間人口比率は常住人口100人に対する昼間人口です。大阪市北区の2020年の公表値は常住139,376人、昼間420,354人、比率301.59712％です。

原表の5桁コードごとに両年を合わせた1,967地域を収録し、調査時の名称と区分を残します。両年掲載は1,963地域です。市制施行でコードが変わった富谷町と富谷市などは別にし、後年の浜松市の区割りには換算しません。同じコードでも境界や調査条件が同じとは限りません。原表の `-`、空欄と0を区別し、欠測を式で補いません。

[原本目録](data/raw/census-daytime/manifest.json) の全国CSVとXLSXを `python3 -B scripts/table_restore.py --source census-daytime --install` で復元し、 `python3 scripts/publish_census_daytime.py` で再生成します。表題・列と原表のハッシュ、区分別の地域数、都道府県と全国の総数、各地域の流出入の恒等式と公表比率を確認します。年ごとに表構造や精度が変わるので、新しい調査年や訂正を採用するときは原表とテストを合わせて更新します。定期照会は追加していません。出典は総務省統計局「国勢調査」（e-Stat）で、街模様が掲載項目を抽出・加工しています。[e-Stat利用規約](https://www.e-stat.go.jp/terms-of-use)

## 国勢調査の同じ境域で比べる人口と全世帯

`census-boundary-totals` は2025年国勢調査の人口等基本集計・第1-1表の人口総数・世帯総数を、2025年10月1日の市区町村境域にそろえて比較します。2020年は組替値、2025年は当年値です。世帯総数には一般世帯と施設等の世帯を含みます。原表の旧2000年境域の行は除き、市や東京都特別区部の合計と配下の区はそれぞれ原表から収録します。[原表](https://www.e-stat.go.jp/stat-search/files?stat_infid=000040506423)・[公開目録](data/published/census-boundary-totals/current.json)

全国は `areas/00000.json`、都道府県とその自治体・区は県コード2桁に `000` を付けた地域ファイルから読みます。`rows` のキーは対象の5桁コードで、各配列の順番は目録の `rowFields` に従います。例えば浜松市中央区 `22138` は静岡県 `areas/22000.json` にあります。国勢調査人口は組替2020年の607,937人から2025年の591,034人、全世帯数は254,516世帯から264,399世帯です。[静岡県の地域ファイル](data/published/census-boundary-totals/areas/22000.json)

増減数と率は公表値を収録します。率の整数を `changePercentScale` の100,000で割ると百分率に戻ります。`-` は原表で当該数値がないことを示します。双葉町は2020年の組替値と増減率が `-` で、2025年値と原表掲載の増減数が残ります。人口・世帯のどちらも、比較表示で両年の数値が得られた場合に増減を読み取れます。[福島県の地域ファイル](data/published/census-boundary-totals/areas/07000.json)・[公式DB凡例](https://www.e-stat.go.jp/dbview?sid=0004065882)

保存したXLSXのサイズとSHA-256、表題、境域の脚注、総数欄、増減数と率を照合して再生成できます。出典は総務省統計局の国勢調査（e-Stat）です。[保存原本目録](data/raw/census-boundary-totals/2025/manifest.json)・[e-Stat利用規約](https://www.e-stat.go.jp/terms-of-use)

```sh
python3 -B scripts/table_restore.py --source census-boundary-totals --install
python3 -B scripts/publish_census_boundary_totals.py --output /tmp/census-boundary-totals
```

## 住民基本台帳の人口と世帯数

2014〜2026年の各年1月1日の登録人口と世帯数を、総務省「住民基本台帳に基づく人口、人口動態及び世帯数調査」の市区町村別（総計）から抽出します。人口には日本人住民と外国人住民が含まれます。当年のF列の人口「計」とG列の世帯数を使用します。例えば2026年の原表注2では、性別欄が空欄の該当住民を男女内訳に含めず人口「計」だけに含めています。台帳上の登録人口0はそのまま収録します。[e-Statの調査表一覧](https://www.e-stat.go.jp/stat-search/files?toukei=00200241&tstat=000001039591)・[2026年の原表案内](https://www.e-stat.go.jp/stat-search/files?stat_infid=000040479049)

全国（`00000`）、都道府県（例 `27000`）、市区町村、郡、島しょは原表の数値です。東京都特別区部（`13100`）は23区の原表値の合計です。`annual` の `sourceKind` は原表値の `official` と23区合計の `sum` を区別します。全国・特別区部以外は、団体コードの末尾のチェック数字を除いた5桁を地域コードに使います。各年の地域名と地理種別を保持し、異なるコードの系列はそれぞれの掲載年で収録します。浜松市の再編前7区は2024年の原表に `***` があり、`sourceMarker` を保持して数値を `null` とします。原表に行のない地域・年は年次行がありません。[地域別目録](data/published/resident-registry/current.json)

各基準日行の `movement` は、前年1月1日〜12月31日の日本人・外国人住民の総計です。`year` はその暦年です。自然増減は出生から死亡を引いた値、社会増減は転入・転出の差にその他記載・消除の差を加えた値です。増減数は自然増減と社会増減の合計です。行政区域の変更等により、基準日間の人口差と一致しない場合があります。東京都特別区部の転入・転出は23区の公表値を足すため、区相互の移動も含みます。[総務省の調査結果概要](https://www.soumu.go.jp/main_content/000892947.pdf)

転入・転出は、国内・国外の**移動元と移動先**で分けています。日本人・外国人の別は分かりません。原表H・I列の `inMovesDomestic`、`inMovesAbroad` の和をJ列 `inMoves` と、N・O列の `outMovesDomestic`、`outMovesAbroad` の和をP列 `outMoves` と照合します。旧版にこの4項目がない場合は、転出入の計だけを使います。国内の転入・転出の差は全国の集計でもゼロに補正しません。別調査の「住民基本台帳人口移動報告」との合算もできません。

例えば[堺市西区の2026年版](data/published/resident-registry/areas/27144.json)に載る2025年の国内転入超過は5,881−5,426＝455人、国外は481−232＝249人です。その他の記載・消除の差は44−116＝−72人で、社会増減は＋632人。自然増減が−832人のため、年間の人口動態は−200人です。

原表の人口動態がすべて `***` の行では `movement` は `null` です。浜松市の2024年版では、再編前7区は人口・世帯数が欠測でも2023年の人口動態を収録し、新3区は人口・世帯数のみ収録しています。登録上の数値ゼロも収録します。年別目録の `movementAreaCount` と `unpublishedMovementAreaCount` は、合算した特別区部を含む年次行での内訳です。[地域別目録](data/published/resident-registry/current.json)

`current.json` は年別出典、基準日、単位、各地域ファイルのSHA-256を示します。地域の検索用 `catalog.json` は5桁コード・最終掲載年の地名と都道府県名・地理種別・初回と最終の掲載年を持ち、SHA-256を `current.json` に記録します。目録から同じ版の `areas/<地域コード>.json` を参照できます。取得日時は確認できる原本のみ目録に記録しています。[地域カタログ](data/published/resident-registry/catalog.json)・[13冊の原本目録](data/raw/resident-registry/manifest.json)・[e-Stat利用規約](https://www.e-stat.go.jp/terms-of-use)

```sh
python3 -m venv /tmp/resident-registry-env
/tmp/resident-registry-env/bin/python -m pip install --require-hashes --only-binary=:all: -r requirements-housing-rent.txt
python3 -B scripts/table_restore.py --source resident-registry --install
/tmp/resident-registry-env/bin/python -B scripts/publish_resident_registry.py --output /tmp/resident-registry
```

`xlrd` は旧 `.xls` の読み取りに使います。インストール後は保存済み13原本からオフラインで再生成します。原本のサイズ・SHA-256と基準日の列、自治体・都道府県・全国の合計、政令指定都市と区の合計を照合します。原本の欠落や不一致があれば公開JSONを書き込む前に停止します。原本を復元する場合は目録の取得URLとSHA-256を照合してください。

### 住民基本台帳の年齢階級別人口

`resident-ages` は、全国の年齢別原表13冊から各年1月1日の総計（日本人住民・外国人住民）の男女計を抽出します。`areas/<地域コード>.json` の年次行に `population` と `age0To14`、`age15To64`、`age65Plus` が入ります。0〜4歳、5〜9歳、10〜14歳は原表の公表値をそれぞれ `age0To4`、`age5To9`、`age10To14` に収録します。例えば登録人口に対する0〜14歳の公表内訳の割合は、同じ年次行の `age0To14` を正の `population` で割って求めます。[年次出典と地域目録](data/published/resident-ages/current.json)・[原本目録](data/raw/resident-ages/manifest.json)

年齢内訳は公表された階級の合計です。原表の注記によると、少数の外国人住民の年齢内訳が非公表の場合や年齢不詳者がいる場合、年齢階級の合計は総数と一致しないことがあります。`unallocatedPopulation` に同じ行の総数と公表階級合計の差を収録します。欠測セルは `missingAgeBandCount` で数え、公表数値がない区分と算出できない差は `null` です。年齢階級の記載が異なる年も、2014年の80歳以上と2015年以降の80歳以上の各階級をそれぞれ65歳以上の内訳に含めます。

原表の団体コード末尾のチェック数字を除いた5桁で地域を識別します。東京都の23特別区は各区を収録します。原表にない特別区部の合算値と、2024年に再編した浜松市の旧7区の当年値は年齢系列に含めません。新3区は原表の新コードで収録します。旧版の地名に付く `*` は `sourceLabelMarker` に記録します。[地域カタログ](data/published/resident-ages/catalog.json)

```sh
python3 -B scripts/table_restore.py --source resident-ages --install
/tmp/resident-registry-env/bin/python -B scripts/publish_resident_ages.py --output /tmp/resident-ages
```

## 国勢調査の町丁・字別人口と世帯数

2025年10月1日現在の「令和7年国勢調査 小地域集計（原数値）第1-2表 男女別人口及び世帯数－町丁・字等」を使用します。2026年12月1日公表の47都道府県別CSVを、取得したCP932のバイト列で保存しています。原本目録に個別の公表ページ、統計表ID、公表日、取得日、サイズ、SHA-256を記録しています。[統計局の結果](https://www.stat.go.jp/data/kokusei/2025/kekka.html)・[原本目録](data/raw/census-small-areas/2025/manifest.json)・[e-Stat利用規約](https://www.e-stat.go.jp/terms-of-use)

地域別JSONは、原表の5桁の市区町村・区コードで分けています。政令指定都市と東京都特別区部は各区単位です。各行の `townCode` は原表の文字列で、名称の空欄もそのまま保持します。地域階層レベルは、1が市区町村・区、2が字・丁目に分けて掲載されない大字・町、3が字・丁目を含む大字・町、4がその字・丁目です。レベル4の親は6桁コードの先頭4桁が一致するレベル3の行です。人口総数と世帯数は小計も含めて原表欄から取得し、原表の `-`（該当数値がないもの）と数値の0を区別します。同名の町丁・字の合算や、他表との組み合わせによる欠測の補完は行いません。[地域別目録](data/published/census-small-areas/current.json)・[統計表の見方](https://www.stat.go.jp/data/kokusei/2025/kekka/pdf/ug_02.pdf)

```sh
python3 -B scripts/table_restore.py --source census-small-areas --install
python3 scripts/publish_census_small_areas.py
python3 scripts/publish_census_small_areas.py --verify
python3 scripts/publish_census_small_areas.py --check-catalog
python3 scripts/publish_census_small_areas.py --check-catalog 27
python3 scripts/publish_census_small_areas.py --check-source 27
```

再生成と `--verify` は復元済みの原本を読みます。`--check-catalog` は e-Stat の登録情報、`--check-source` は配布中の原表を照合します。公表元のファイルが訂正された後も、Releaseから採用済みの版を取得できます。

`--check-catalog` はe-Statの一覧を1回だけ照会し、第1-2表の資料ID・公開（更新）日・ダウンロードファイルID・公開回数を保存原本の目録と比較します。都道府県コードを付けると1県だけ照会できます。一覧の順序は照合に影響しません。終了値は照合結果に変更なしなら0、変更候補があれば1、掲載の欠落・重複や旧目録にファイルID・公開回数がない場合などの要確認は65、一時的な通信障害は75です。終了値1の場合はJSONの `changes` を確認します。

初版のファイルIDと公開回数は、2026年12月10日の原本取得時に保存したe-Statの一覧から記録しています。47県とも公開日は2026年12月1日、公開回数は1でした。旧目録に追記する場合は取得時の記録を確認します。記録がなければ、公式一覧と保存目録で資料IDが一致する県について、そのIDで取得したCSVと保存原本がバイト単位で一致することを確認してから、現在の掲載情報を照合の基準にします。

`--check-source` に都道府県コードまたは `all` を指定すると、保存目録の資料IDのCSVを取得し、保存原本とバイト単位で比較します。4項目すべてが同じまま内容が差し替わった場合は、この照合で確認できます。どちらの確認でもファイルは上書きしません。差分がある場合は公表ページと新旧のCSVを確認し、取得時の4項目を原本目録に記録して地域JSONを再生成します。

**Check census small-area revisions** は毎週月曜の7:37（日本時間）に実行され、Actionsから手動実行できます。公式一覧を1件照会して差分がなければ終了します。差分がある場合は候補の県だけCSVを取得し、前後で同じ掲載版を確認してからレビュー用PRを作ります。取得できない場合や、町丁・字の名称・コード・階層、数値の整合性に問題がある場合は取り込みを保留します。同じ版がレビュー中なら再取得を省きます。

原本の内容が変わった場合は `revisions/<都道府県コード>/<SHA-256>/2025-<都道府県コード>.csv` に保存します。以前のCSVは元のパスから参照できます。元の版に戻す場合は、採用する版の原本目録を参照して再生成します。ファイルIDや公開回数だけが変わりCSVが同一の場合は原本目録だけを更新します。資料IDや公開・更新日が変わる場合は公開用の出典情報にも反映します。

### 町丁・字別の民営の借家世帯

住宅の所有関係は、同じ2025年10月1日現在の第7-1表（不詳補完値）を使います。47都道府県の原表を保存し、市区町村・区コード別に配信します。割合の分母は「住宅に住む一般世帯」、分子は「民営の借家」に住む世帯です。市区町村計、町の小計、丁目の内訳を区別し、原表の秘匿記号 `X`、該当数値なしの `-`、合算先・合算元のコードを保持します。[大阪府の原表](https://www.e-stat.go.jp/stat-search/files?stat_infid=000040528753)・[全国の原本目録](data/raw/census-rental-tenure/2025/manifest.json)・[地域別目録](data/published/census-rental-tenure/current.json)

町単独の割合に使えるのは、第7-1表の同じ行で分子・分母が数値、分母が正、秘匿・合算がない場合です。丁目間の合算が町の境界を越えると、町の小計に印がなくても対象から外します。たとえば長岡市（15202）の2110は第1-2表で4世帯ですが、第7-1表では別の町を含む103世帯のうち31世帯が民営借家です。31を4で割ると誤った割合になります。

```sh
python3 -B scripts/table_restore.py --source census-rental-tenure --install
python3 scripts/publish_census_rental_tenure.py
python3 scripts/publish_census_rental_tenure.py --verify
```

収集処理は保存済みCSVのハッシュと公式一覧の版を確認し、変更のあった県の原表を取得します。原表が差し替わった場合は以前のCSVも残します。掲載版が同じ県を含めて原表を再照合するときは収集コマンドに `--check-all-bytes` を指定します。地域別JSONの生成・検証は保存原本だけで実行できます。

## 駅別乗降客数

国土交通省「国土数値情報（駅別乗降客数）」2024年度版（2025年度整備、2026年4月24日提供開始）の `S12-25_GML.zip` を1冊保存しています。この版には2011〜2024年度のデータが含まれ、CC BY 4.0で利用できます。公開する地域別JSONは街模様が加工したものです。原本収録の10,534地物には、異なる地物で共有する駅コード92種と、駅コード・グループコードのない237地物が含まれます。[2024年度版の配布ページ](https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-S12-2024.html)・[提供開始のお知らせ](https://nlftp.mlit.go.jp/ksj_news.html)・[原本目録](data/raw/station-passengers/manifest.json)・[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

`areas/<5桁地域コード>.json` の `stations` は、所在地を確認した鳳駅（西日本旅客鉄道・阪和線、堺市西区 `27144`）と函館駅（北海道旅客鉄道・函館線、函館市 `01202`）です。区域全体や駅勢圏の利用を推定するデータではありません。駅コード、グループコード、駅名、事業者、路線が一致する地物のうち、年度別の重複コードが1の代表行を1件確認します。データ有無コード1の場合だけ乗降客数を数値で載せ、その条件での公表値0も保持します。未公表の値には `null` を用い、原表の2つのコードと備考を保持します。代表行が一意に決まらない場合は生成を停止します。[JR西日本の鳳駅情報](https://eki.jr-odekake.net/top?id=0621913)・[JR北海道の函館駅情報](https://www.jrhokkaido.co.jp/network/station/station.html#104)・[函館市の函館駅構内案内](https://www.hakobura.jp/information-center)・[製品仕様書](https://nlftp.mlit.go.jp/ksj/gml/product_spec/KS-PS-S12-v3_3.pdf)

公表値は事業者の資料に基づく1日当たりの乗降客数で、算出基準は事業者によって異なります。自治体などが公表する乗車のみの人員とは指標が異なります。標準ライブラリのみで原本のサイズ・SHA-256を確認し、オフラインで再生成できます。[地域別目録](data/published/station-passengers/current.json)

```sh
python3 -B scripts/table_restore.py --prepare station-passengers --install
python3 -B scripts/publish_station_passengers.py --output /tmp/station-passengers
```

## 新設住宅の着工戸数と共同住宅の床面積

国土交通省「建築着工統計調査 住宅着工統計」の暦年の第18表から、構造の総計・建て方の共同住宅について、分譲住宅と貸家それぞれの着工戸数（戸）と床面積の合計（㎡）を同じ行から抽出しています。床面積は建築工事届に基づく住宅部分の合計で、住宅と一体の車庫などを含む場合があります。初回収録は2012〜2025年の14年です。[原表の案内](https://www.e-stat.go.jp/stat-search/files?page=1&toukei=00600120&tstat=000001016966&cycle=7&layout=datalist&tclass1val=0) · [e-Stat利用規約](https://www.e-stat.go.jp/terms-of-use)

同じ原表の利用関係「計」・構造「総計」から、持家・貸家・給与住宅・分譲住宅を合わせた新設住宅の小計と、一戸建・長屋建・共同住宅の戸数を掲載します。2025年の新篠津村は4戸すべて一戸建、礼文町は13戸のうち一戸建1戸、共同住宅12戸です。

収録する地域は全国 `00000`、47都道府県、東京都特別区部 `13100`、市町村、政令指定都市の親市と行政区、東京都の各特別区です。初版は1,974地域、延べ26,952地域年。原表の数値0は分譲20,993セル、貸家10,991セルです。初版収録の値に空欄・記号はありません。読み取りでは数値0と空欄・記号を区別し、後者は `null` とし、記号のある場合は原表の記号も収録します。原表に掲載行がない地域・年は年次行がありません。

市区町村コードと名称は各年の原表から採り、区再編や市制の前後は原表のコードを保ちます。たとえば天竜区では旧 `22137` と新 `22140` の年次行が別のファイルに入ります。全国計と東京都特別区部は原表の固有行を使い、47都道府県、23特別区の合計と毎年照合します。建て方別の戸数は各行の小計と3区分の和、および政令指定都市と行政区の合計も照合します。郡・北海道の振興局・東京都の支庁・市部計は地域別の公開対象外です。地域種別はSHA-256を検査した住民基本台帳の地域目録と照合しています。平成24・25年の廃止済み4コードと、年途中に発足した富谷市（2016年）・那珂川市（2018年）は総務省の改正一覧で確認しました。[e-Stat 市区町村名・コード](https://www.e-stat.go.jp/municipalities/cities/areacode) · [総務省コード改正一覧](https://www.soumu.go.jp/main_content/000875487.pdf)

### 公開ファイルと再現

- [目録](data/published/housing-starts/current.json)には版、地域別SHA-256、年ごとの原表と原本ダウンロード先、XLSの元SHA-256、掲載地域数、0戸・欠測数を記載します。
- [地域別JSON](data/published/housing-starts/areas)は5桁コードごとの `annual` を含み、`condoForSaleUnits` が分譲住宅、`rentalApartmentUnits` が貸家の着工戸数です。対応する床面積の合計は `condoForSaleFloorAreaM2` と `rentalApartmentFloorAreaM2` です。戸数のみの旧版では床面積のキーを省略しています。
- 建て方別戸数は `buildingTypeCounts` の `totalUnits`、`detachedUnits`、`rowHouseUnits`、`apartmentUnits` です。原表の記号は同じオブジェクトの `sourceMarkers` に入り、対応する戸数は `null` になります。このオブジェクトがある版では目録の `methods.buildingTypeCounts` に集計範囲を記載します。
- [保存原本](data/archive/tables/housing-starts.json)は各年1ファイルの可逆圧縮XLSです。14冊のXLS合計74,999,808バイトを4,457,484バイトのXZとして保管し、圧縮後と復元したXLSの両方をSHA-256で照合します。

```sh
python3 -m pip install --require-hashes --only-binary=:all: -r requirements-housing-rent.txt
python3 -B scripts/table_restore.py --source housing-starts --install
python3 -B scripts/publish_housing_starts.py --output /tmp/housing-starts-rebuilt
diff -qr data/published/housing-starts /tmp/housing-starts-rebuilt
```

圧縮後のXLSと展開後の原表のサイズは[台帳](data/archive/tables/housing-starts.json)の `bytes` と `sourceBytes` で確認できます。

新しい暦年の第18表が公表されたときは、その年のXLSを一度取得して年次原本として保存します。公表訂正が確認された場合は、該当年のXLS・出典・SHA-256を更新し、公開ファイルを再生成します。掲載値の修正は対象地域ファイルと目録の版に反映されます。変更する年の `YYYY.xls` と元XLSのサイズ・SHA-256、原表URLなどを含む取得目録 `manifest.json` を作業ディレクトリにそろえ、`python3 -B scripts/housing_starts_source.py <取得済みディレクトリ>` を実行します。対象年だけを追加または置換できます。検査と再生成は全て保存済みデータで実行します。

## 都市計画現況調査の市街地再開発事業

`urban-redevelopment` は国土交通省「令和７年都市計画現況調査」の市街地再開発事業・都市別内訳表です。基準日は2025年3月31日、保存したXLSは2026年8月13日訂正版です。全国計1,146地区は公式概要の「市街地開発事業の決定状況」とも一致します。配布CSVの別版より26地区少ない訂正版のXLSを用います。[公式調査ページ](https://www.mlit.go.jp/toshi/tosiko/toshi_tosiko_tk_000217.html)・[公式概要](https://www.mlit.go.jp/toshi/tosiko/content/001756758.pdf)・[保存原本目録](data/raw/urban-redevelopment/2025-03-31/manifest.json)・[公開目録](data/published/urban-redevelopment/current.json)

全国版は `areas/00000.json`、公表地域別は `areas/<5桁コード>.json` です。1月1日基準の総務省住民基本台帳から都道府県名と都市名を照合し、郡名が省略された6町は原表と台帳の名称・コードを照合しています。政令指定都市の明細は市全体に収録します。江東区と江戸川区の共同掲載の亀戸・大島・小松川地区は、両区のファイルに原表583行と両区のコードを示します。全国版では1行です。[江東区の地域ファイル](data/published/urban-redevelopment/areas/13108.json)・[江戸川区の地域ファイル](data/published/urban-redevelopment/areas/13123.json)・[地理照合の総務省原表](https://www.e-stat.go.jp/stat-search/files?stat_infid=000040306653)

目録の `prefectureCounts` は地区数と原表の都市名の数を持ちます。共同表記は1都市に数えます。45都道府県の計は原表の `sourceRow` と明細を照合済みです。鳥取県と高知県には原表の県計行と事業掲載行がなく、`sourceRow` は `null`、掲載行数は0です。各地区の当初決定・最終変更・完了（予定）・摘要は原表の文字列と空欄を保持します。完了（予定）欄は、実績と予定の記載が混在する原表の欄です。

前回比較には2024年3月31日基準の2026年8月13日訂正版を用います。両版で都道府県・都市名・名称の原文、地域コードの範囲、種別と明確な当初決定日が一致し、各版の候補が一つの行を比較します。比較可能1,119組のうち、記載差は47組・28地域ファイルにあります。変わった欄の旧原文と旧原表の行番号は各行の `previous`、旧版の出典・基準日・訂正日・SHA-256は目録の `previousEdition` に入ります。別版だけの掲載や照合できない行には比較欄がありません。資料の基準日と訂正日は、それぞれの版で確認できます。[2024年公式調査](https://www.mlit.go.jp/toshi/tosiko/toshi_tosiko_tk_000206.html)・[比較元の原本目録](data/raw/urban-redevelopment/2024-03-31/manifest.json)

保存原本のサイズ・SHA-256、表題、原表の基準日、列と公式計を検証し、同じ公開版を再生成できます。同じ基準日の訂正を採用する場合は、公式調査ページの訂正日を確認して、新しい原本を `districts-corrected-YYYY-MM-DD.xls` に保存します。採用をレビューした時点で、原本目録の訂正日、ファイル名、ダウンロードURL、サイズ、SHA-256、シートの行数を更新します。CLIは目録にある原本だけを読み、全国計と県計を明細から照合します。原表の出典は国土交通省、地域コードとの対応とJSONへの加工は街模様です。[国土交通省の利用条件](https://www.mlit.go.jp/link.html)・[公共データ利用規約](https://www.digital.go.jp/resources/open_data/public_data_license_v1.0)

```sh
python3 -B scripts/table_restore.py --source urban-redevelopment --install
python3 -B scripts/publish_urban_redevelopment.py --output /tmp/urban-redevelopment
python3 -B scripts/publish_urban_redevelopment.py --verify
```

国交省の索引と保存済み2年度の個別表（4）[1]を手動で確認できます。索引の新年度、訂正表示の変更、XLSの内容変更を別々にJSONで出力します。終了コードは、変更なしが0、要確認が1、取得失敗や表を特定できない場合が2です。新年度は索引上の掲載だけを報告します。確認結果をもとに原本を人が確認します。

```sh
python3 -B scripts/table_restore.py --source urban-redevelopment --install
python3 -B scripts/check_urban_redevelopment_sources.py
```

通常は索引と両年度のHTMLを各1件、XLSを各1件取得します。毎回2本のXLSのSHA-256を採用済み原本の目録と照合します。保存済み原本と公開ファイルの書き換えは発生しません。同じ訂正日の別内容が見つかった場合は候補を別名で確保し、採用時の命名を個別にレビューします。

## 都市計画現況調査の地区計画

`urban-district-plans` は2025年3月31日基準の国土交通省「都市計画現況調査」№11（1）地区計画です。850地域の `areas/<5桁コード>.json` に地区名・地区計画全体の面積（ha）・ねらい・決定年月日・建築物等に関する事項・原表行番号を収録します。決定年月日は原表の表記・順序です。建築物等に関する事項は「用途」など項目名で、適用区域や規制値は自治体の決定図書で確認してください。空欄のねらい・事項は空文字で、面積の0は数値で保持します。政令指定都市は市全体の収録です。[公式調査一覧](https://www.mlit.go.jp/toshi/tosiko/toshi_tosiko_tk_000217.html)・[原表「地区計画」](https://www.mlit.go.jp/toshi/tosiko/content/001749167.xls)・[江東区の例](data/published/urban-district-plans/areas/13108.json)

原表の全国・47都道府県の公式計を公開目録に載せ、9,023地区の明細と照合しています。共同掲載の5地区は原表都市名と対象コードを明示し、地域別には各区に掲載し、公式計では1地区です。公式都市数828では東京都区部を1市として数えます。2025年1月1日住民基本台帳の固定版を用い、町村の郡省略は県内で一意に一致する場合のみ採用します。福岡県の須恵町は自治体公式表記を確認し、住民基本台帳の「糟屋郡須惠町」40344に対応付けています。[公開目録](data/published/urban-district-plans/current.json)・[公式概要](https://www.mlit.go.jp/toshi/tosiko/content/001756758.pdf)・[須恵町公式サイト](https://www.town.sue.fukuoka.jp/)

都道府県の報告を国土交通省が整理・集計した公表表を、街模様が地域コードに照合しJSONへ加工しています。国土交通省の適用外別紙、公式一覧と採用原表の表示を確認し、対象表固有の利用条件は確認されませんでした。第三者が権利を持つ部分は公共データ利用規約の条件に従います。保存したXLSとSHA-256、原表位置は原本目録で確認できます。[原本目録](data/raw/urban-district-plans/2025-03-31/manifest.json)・[国土交通省の利用条件](https://www.mlit.go.jp/link.html)・[適用外の別紙](https://www.mlit.go.jp/page/kanbo01_hy_003657.html)・[公共データ利用規約](https://www.digital.go.jp/resources/open_data/public_data_license_v1.0)

```sh
python3 -B scripts/table_restore.py --source urban-district-plans --install
python3 -B scripts/publish_urban_district_plans.py --output /tmp/urban-district-plans
python3 -B scripts/publish_urban_district_plans.py --verify
```

地区計画だけを手動で照合する場合は `--district-plans` を指定します。年別索引、採用年度のページ、そのページの№11（1）のXLSの計3件を取得します。現行XLSは約2.87 MBです。新年度の掲載、公式訂正表示、XLSのSHA-256を確認します。訂正表示がない場合はJSONで `null` です。終了コードは変更なしが0、要確認が1、取得失敗・表を特定できない場合が2です。表の構成変更や原本の差し替えは人が確認します。

```sh
python3 -B scripts/table_restore.py --source urban-district-plans --install
python3 -B scripts/check_urban_redevelopment_sources.py --district-plans
```

### 地区計画の前回調査との比較

`urban-district-plans-comparison` は2024年3月31日と2025年3月31日基準の公表版の記載差です。両版の都道府県・原表都市名・地区名の文字列と、照合した地域コードの範囲が一致する場合に、現行原表行と前回原表行を対応付けます。現行版の地域データと版ハッシュは維持し、比較目録の `districtPlansVersion` で対応する現行版を示します。調査基準日は公表・訂正の日付と別です。2024年基準の公開XLSにも後年の日付や注記があり、調査基準日時点で住民が閲覧できた内容は特定できません。[2024年の公式調査](https://www.mlit.go.jp/toshi/tosiko/toshi_tosiko_tk_000206.html)・[2024年原本目録](data/raw/urban-district-plans/2024-03-31/manifest.json)・[比較目録](data/published/urban-district-plans-comparison/current.json)

2024年の9,028地区と2025年の9,023地区は、各版の全国計と47都道府県計に照合しています。同じ原表名称で対応した9,023行のうち、面積・ねらい・決定年月日・建築物等に関する事項のいずれかが異なる行は363です。うち166行では、旧版の3種の面積がすべて0で、比較する文字欄が空欄でした。比較には原表の0と空文字を保持し、該当する行に `detailsMissing` を付けます。前回原表だけにある5行は、該当地域の `previousOnly` に地区名・前回原表行とともに示します。原表の記載差から区域の拡大縮小、新規決定、廃止を判定しません。[難波千日前地区の比較](data/published/urban-district-plans-comparison/areas/27100.json)・[新宿区の比較](data/published/urban-district-plans-comparison/areas/13104.json)

```sh
python3 -B scripts/table_restore.py --source urban-district-plans --install
python3 -B scripts/publish_urban_district_plans_comparison.py --verify
```

比較元も手動監査する場合は `--district-plans-comparison` を指定します。年別索引1件と、2024年・2025年のページとXLS各2件の計5件を取得します。両XLSの合計は約6.06 MBです。各年度の公式訂正表示とSHA-256を採用済み原本の目録と照合します。

```sh
python3 -B scripts/table_restore.py --source urban-district-plans --install
python3 -B scripts/check_urban_redevelopment_sources.py --district-plans-comparison
```

## 不動産価格指数（住宅・マンション区分所有）

`residential-condo-price-index` は国土交通省「不動産価格指数（住宅）」のマンション（区分所有）原系列です。2010年の月別指数の算術平均を100とする指数で、全国・9地方・3都市圏・3都府県の16系列を一つのJSONに収録します。各月のサンプル数は指数の算出に使った標本数です。括弧表示の参考値には `referenceOnly` を付けます。都道府県の対応は作成方法の3頁に従い、新潟県は東北、山梨県は関東、長野県は中部です。京阪神圏は京都府・大阪府・兵庫県です。指数と市区町村別の売買価格は単位が異なります。[公開データ](data/published/residential-condo-price-index/current.json)・[国土交通省の掲載ページ](https://www.mlit.go.jp/totikensangyo/totikensangyo_tk5_000085.html)・[作成方法](https://www.mlit.go.jp/common/001360416.pdf)

初回に保存した版は2026年4月までで、同月分の公式公表日は2026年11月30日です。最新の対象月と公表日は保存原本目録を参照してください。東京都・愛知県・大阪府は2007年4月から、その他は2008年4月からです。東京都の2007年4月～2008年3月分の追加出典は（公社）東京都不動産鑑定士協会です。愛知県・大阪府の追加出典注記が対象とする2006年11月以前には、マンションの指数はありません。新しい対象月の公表予定と、保存済みの対象月は別です。[公式の4月公表資料](https://www.mlit.go.jp/totikensangyo/content/002048358.pdf)・[保存原本目録](data/raw/residential-condo-price-index/manifest.json)・[国土交通省の利用条件](https://www.mlit.go.jp/link.html)

```sh
python3 -B scripts/table_restore.py --prepare residential-condo-price-index --install
python3 -B scripts/publish_residential_condo_price_index.py --verify
python3 -B scripts/publish_residential_condo_price_index.py --check-source
```

公式資料では初回公表後3か月間に指数を改訂します。手動監査は掲載ページから住宅Excelを特定し、同じURLもSHA-256を照合します。変更時は追加・削除・既存月の記載差を報告し、要確認は終了コード1、取得や形式の問題は2です。採用は公表資料と対象月を人が照合してから行い、保存したExcel原本は訂正後も保持します。

**Check public data sources** の定期実行と手動選択 `residential-condo-price-index` で、公表日と対象月を公式一覧で確認します。初回はExcelの本文とSHA-256を照合し、以後は同じURLで最後に確認した強いETagを使います。一覧が同じでもExcelを条件付きで照会するため、同URL・同期間の訂正も検出します。公表日はHTTP時刻から推定しません。差し替わったExcelは原系列の新規・訂正行数を記したレビュー用PRにし、原系列の差がゼロでも原本の差は確認できます。掲載表を特定できない、旧版より対象月が後退した、公開済みの行・値が欠けた、Excelの構造が変わった場合は取り込みを保留します。

## 都道府県地価調査

`prefecture-land-price-survey` は、国土数値情報L02の2026年7月1日現在の都道府県地価調査です。地価公示は毎年1月1日現在の別の調査で、両調査の地点や価格は合算しません。市区町村・用途ごとに、その年の正の調査価格の地点数と中央値（円/㎡）を掲載します。対象は住宅地・宅地見込地・商業地・工業地の4区分です。掲載がない地域・用途はキーがありません。林地415地点は円/10aで地域コード体系も異なるため、原本と件数の検査に含めます。集計対象は21,041地点、1,888地域です。[公式配布](https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-L02-2026.html)・[製品仕様書](https://nlftp.mlit.go.jp/ksj/gml/product_spec/KS-PS-L02-v5_0.pdf)・[公開目録](data/published/prefecture-land-price-survey/current.json)

`areas/<都道府県コード>000.json` に県内の地域別集計を収録します。各地域のキーは2026年1月1日の住民基本台帳に照合した原表の5桁コードです。住民基本台帳が後日訂正された場合も、採用時のSHA-256で保存版を照合します。県・政令指定都市全体への補完集計は行いません。国土交通省の国土数値情報（都道府県地価調査）を街模様が加工したデータで、採用原本はCC BY 4.0です。[原本目録](data/raw/prefecture-land-price-survey/manifest.json)・[国土数値情報の利用条件](https://nlftp.mlit.go.jp/ksj/other/agreement_01.html)・[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

公開目録の `sites` は基準地一覧の収録を示します。各県ファイルの `sites[市区町村コード]` に、集計対象と同じ地点の用途コード、基準地番号（3桁）、当年の調査価格（円/㎡）、所在並びに地番（`L02_022`）、住居表示（`L02_023`）、GeoJSONの座標を収録します。地点は用途コードと基準地番号の順です。住居表示が空欄または原表の `_` の場合は `null` です。座標はJGD2011を使用し、経度、緯度の順で収録します。地図で基準地の位置を確認するための座標で、敷地の境界は示しません。[製品仕様書 §5.1](https://nlftp.mlit.go.jp/ksj/gml/product_spec/KS-PS-L02-v5_0.pdf)

用途別の `sameSiteChange` は、前年7月1日から当年7月1日までの比較地点数 `pointCount` と、公表対前年変動率（%）の中央値 `medianPercent` です。選定状況1・2のうち、前年に選定され、当年と同じ用途で両年の価格が正の基準地が対象です。基準地番号変更は原本の前年番号を使います。比較地点が0の場合の率は `null` で、比較結果の0%は数値の0です。原本の公表率は小数1桁で、偶数地点の中央値は小数2桁を取ることがあります。各年の価格中央値はそれぞれの掲載地点で計算し、変動率の中央値は継続した地点の公表率から計算します。対象期間・単位・原典のフィールドは公開目録の `sameSiteChange` にあります。[製品仕様書](https://nlftp.mlit.go.jp/ksj/gml/product_spec/KS-PS-L02-v5_0.pdf)

```sh
# 採用年の地価調査と、その年の住民基本台帳を復元
year=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["year"])' \
  < data/raw/prefecture-land-price-survey/manifest.json)
python3 -B scripts/table_restore.py --checks prefecture-land-price-survey --install
python3 -B scripts/land_restore.py --series L02 --year "$year" --install
python3 -B scripts/publish_prefecture_land_price_survey.py --verify
python3 -B scripts/publish_prefecture_land_price_survey.py --output /tmp/prefecture-land-price-survey
```

次の公表版を確認するときは、公式配布ページから当年の全国L02を特定し、基準日、製品仕様、修正情報と原本のSHA-256を照合します。2026年11月30日の修正情報では資料名は都道府県地価調査ですが、ファイル名欄にL01と書かれています。採用原本はL02の配布ページとZIP本体で識別し、この食い違いを目録に記録しています。同じ年度・URLでもハッシュが変わった場合は、既存ZIPを保持し、新しい原本を `L02-YY_GML-<SHA-256先頭12桁>.zip` として別に保存します。目録は版の出典と件数を確認してから変更します。新年度の候補は一時作業ディレクトリに目録と基準日ディレクトリを置き、同年の住民基本台帳を指定して `--raw` と `--output` で確認します。採用時に基準日ディレクトリを追加し、既定の原本目録を更新します。[修正情報](https://nlftp.mlit.go.jp/ksj_error.html)

### 都道府県地価調査の年次履歴

`prefecture-land-price-survey-history` は、2017〜2026年の各年7月1日現在の全国L02を、その年の市区町村・用途ごとに集計します。各年の地点数と価格中央値（円/㎡）は、当該年の原本に収録された正の価格から求めます。例えば北海道礼文町の2018年住宅地は2地点で3,950円/㎡です。地点の入れ替わりや行政区域の変更があるため、年ごとの中央値の差から同一地点の変動率は求められません。原本の市区町村コードを保持し、廃止されたコードを現行地域へ移し替えません。掲載のない地域・年度・用途はキーを省略します。林地は原本と件数検査に含めます。

`areas/<都道府県コード>000.json` の `rows[市区町村コード][年][用途コード]` に `pointCount` と `medianYenPerM2` が入ります。公開目録に各年の基準日、出典、ZIPのSHA-256と件数を収録しています。国土交通省「国土数値情報（都道府県地価調査）」を街模様が加工しています。2017年の配布ページは「商用可」と表示し、当時の利用約款は複製物の再配布を認め、出典・加工者等の表示を求めています。2018年以降の採用原本は CC BY 4.0 です。[公開目録](data/published/prefecture-land-price-survey-history/current.json)・[原本目録](data/raw/prefecture-land-price-survey/history-manifest.json)・[2017年の公式配布](https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-L02-2017.html)・[2017年の利用約款](https://nlftp.mlit.go.jp/ksj/other/agreement_02.html)・[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

```sh
python3 -B scripts/land_restore.py --series L02 --install
python3 -B scripts/publish_prefecture_land_price_survey_history.py --verify
python3 -B scripts/publish_prefecture_land_price_survey_history.py --output /tmp/prefecture-land-price-survey-history
```

公式配布ページから取得できた各年の版を保存しています。過年度に公開後の訂正が入った場合も、目録が指すのは保存版です。採用時は基準日・利用条件・訂正情報・ハッシュ・件数を確認し、同年度の訂正版は別名で保存してから履歴用目録を更新します。当年のZIPは単年台帳と共有できます。集計にはZIP内のDBFだけを読みます。市区町村コードは2017〜2020年が `L02_021`、2021年以降が `L02_020` です。2017年のGMLは `administrativeAreaCode` に真偽値が入っており、そのタグは市区町村コードの取得に使えません。次の年度の採用前にも列と用途コードを確認します。

### 都道府県地価調査の更新確認

**Check public data sources** の手動選択 `prefecture-land-price-survey` と既存の定期実行で、国土数値情報の新着掲載と保持年の全国ZIPを確認します。原則30日間隔で、公表期の9月中旬に限り最短13時間で確認します。原本目録の `archiveEtag` は、ZIP本文とSHA-256を確認した取得時の強いETagです。通常は新着ページと条件付きHEADを照会し、ZIP本文の取得はETagが変わった年と新しく公表された年に限ります。数年分の公表が先行したときは、公式新着から確認できる次の1年を取り込み、採用後に次年を確認します。サイズと最終更新時刻は取得の検査と記録に使います。強いETagを確認できない場合や配布ページの仕様・利用条件が変わった場合は手動確認になります。同じETagを返す配布元の差し替えは定期照会では検出できません。[公式新着情報](https://nlftp.mlit.go.jp/ksj_news.html)

更新候補は審査用PRにまとめます。新しいZIPは[地価のRelease](docs/raw-storage.md)で読み戻してから、PRに参照を追加します。採用済みの旧版も残します。最新年のGeoJSON集計と年次履歴のDBF集計が一致することを確認します。新しい年の取り込みには同年の住民基本台帳の採用版が必要です。過去年の訂正で掲載地域が変わった場合は手動確認になります。ETagが変わってZIPのSHA-256が同じ場合は原本目録のETagだけを審査します。

## 路線価と固定資産税の年次収集

[5つの収集対象と確認方法](docs/update-timing.md#路線価と固定資産税)を共通の定期起動に登録しています。全国の固定資産評価、自治体の税収、鑑定評価書の路線価は、原本と過年度の履歴を保持し、新しい年を加えた地域別JSONを作ります。公表を確認しただけでは公開版は変わりません。[通常更新の判定](docs/data-admission.md)と必須チェックを通って `main` に入った版が採用版です。大阪市の固定資産税路線価と鳳周辺の相続税路線価図は、収集した資料を人が確認します。

## 出典の更新判定・取り込み

**Check public data sources** は次の確認期限に合わせ、6種類の Wait timer から待機時間を選びます。日本時間11:11・22:22の定刻起動は、予約が途切れたときに復旧します。[出典別の確認頻度と地域分析](docs/continuous-area-research.md)に従い、通常は13時間・157時間・14日・30日・60日のいずれかで統計などを確認します。開発計画などは公表元のドメインごとにまとめ、[収集対象](docs/development-discovery.md)ごとに期限、再試行、PRを管理します。国勢調査の町丁・字別人口は別の週次起動です。[更新時期、再試行、手動補完](docs/update-timing.md#定期照会と再試行)

**収集障害のIssue** は [Report collection incidents](.github/workflows/report-collection-incidents.yml) が管理します。統計の出典IDまたは開発計画の収集対象IDと、失敗した工程ごとに判定します。公開サイトの一時的な通信エラーやアクセス拒否は、間隔を空けて試し、**初回を含めて4回連続で失敗した時点**で起票します。形式・検証エラーやAPIキーの不備は初回から報告します。[待機時間と復旧の手順](docs/update-timing.md#取得失敗時の再試行)

同じ障害は未解決のIssueに実行リンクを追記し、同じ実行回の同じジョブは重複して記録しません。一時障害のIssueは、同じ取得処理の成功を確認してから自動で閉じます。変更なしの確認も成功です。スキップ、キャンセル、PRの検証は復旧扱いにしません。復旧用の定刻起動でも直近48時間の自動予約の失敗と収集成功を照合します。監視の手動実行では指定した収集Runと実行回を読み取り専用で判定できます。

| 出典 | 照会で読むもの | 更新を検知した後の処理 |
|---|---|---|
| マンション（区分所有）の住宅価格指数 | 国交省の掲載表と住宅Excelの条件付きGET | 掲載日・対象月・原本の整合性と既存月の訂正を照合し、旧原本を保持したままレビュー用PRを作る。 |
| マンション取引・既存住宅販売量 | 各公表一覧と最新のExcelを独立して照合 | 旧原本と地域別時系列を保ち、統計ごとのPRで更新する。 |
| 市区町村の土地取引 | 年別一覧と最新2年・リンク変更年・巡回対象年の原本。変更検出時は残りの年も照合 | 年別の旧原本を保持し、市区町村別の時系列と都道府県別の目録を更新する。 |
| [市有物件の売出価格](docs/sale-market.md) | 大阪市の募集表と新城市の価格表を別々に確認 | 価格・掲載状態などが変化した時だけ履歴を追記。未採用の観測も同じ出典のPRに残し、人が確認する。 |
| [地域別レインズ](docs/regional-reins.md) | 近畿・中部・西日本・東日本の月報、近畿駅別年報 | 版を照合し、出典を示した地域別の価格・件数を更新する |
| [4機構の詳細統計](docs/reins-reports.md) | 各機構の月報・登録実績・季報・年報等 | 市区町村別・駅別成約、価格帯・築年帯別統計などを出典付きで蓄積する |
| 指定流通機構の成約物件動向・活用状況 | 各月報と公開した表の記録 | 欠号や訂正を確認し、それぞれの地域別時系列を更新する。 |
| 民営家賃 | e-Stat対象表の公表・更新日時、月・地域・品目の範囲 | 品目3001の全期間の表を取得し、原本・全国CSV・地域別JSONを照合。過去の公表値が消失した場合はエラーとしてレビューを求める |
| 地価公示 | 国土数値情報の新着・正誤ページ。候補があるときに配布ページや全国ZIPのヘッダーを確認 | 新しく公表された年、抜けている年、訂正対象年の全国ZIPを取得し、原本・加工データを検証して地域別JSONと拡張版を再生成する。最新年版の変更時は標準地と周辺駅も同時に更新する。訂正版では旧原本も保持し、翌年がある場合はその比較の前年原本も照合する |
| 駅別乗降客数 | 国土数値情報の新着・正誤ページと版別ZIPのヘッダー | 旧版の訂正は観測記録でレビュー。採用版の訂正または次年度の公表は該当原本・既存2駅・周辺駅の更新PRを作る。 |
| 住民基本台帳 | e-Statの市区町村別・総計の年次一覧で表ID、公開・更新日とファイルの版を照合 | 新年度と訂正のExcelだけを取り込み、人口・世帯数と前年動態を同じレビュー用PRで更新する。 |
| 住民基本台帳の年齢別人口 | e-Statの市区町村別年齢階級別人口・総計の一覧で表ID、公開・更新日、ファイルIDと公開回数を照合 | 新年度と訂正のExcelだけを取り込み、年齢別の地域データを独立したレビュー用PRで更新する。 |

手元の台帳と公表元を比較するには、リポジトリのルートで以下を実行します。結果は出典ごとのJSONで、`changed` が取得候補の有無、`revision` が検出した版です。住宅価格指数は、掲載情報の変更を伴わない採用版Excelの差し替えも確認します。

```sh
python3 -B scripts/check_retail_rent_update.py
python3 -B scripts/check_land_prices_update.py
python3 -B scripts/check_resident_registry_update.py
python3 -B scripts/check_resident_ages_update.py
python3 -B scripts/update_residential_condo_price_index.py --check
```

変更があった出典だけ取り込み、検証後に更新PRを作ります。同じ版がレビュー中で入力・生成処理・成果物も変わっていなければ取り込みを省きます。公表版が変わったときや、地価と駅のように組み合わせる相手のデータが変わったときは、同じPRで差分を作り直します。同じ版のPRをマージせずに閉じた場合も再提案を抑止します。再検討するときは該当PRを再度開きます。更新がなければ照会時に、更新候補があれば原本の検証とPRの作成・更新が完了した時点で成功時刻を確定します。通信失敗時は再試行の期限を別に管理します。版を判別できない場合は取得・公開を保留し、次の起動で軽量な照会を行います。原本の形式検証に失敗した版はキャッシュに記録し、記録がある間は定期実行で再取得を省きます。担当者がActionsのログを確認したうえで、手動実行で再検証できます。

手動確認は **Actions → Check public data sources → Run workflow** で既定ブランチと出典を選びます。家賃の原本・CSV・公開JSONのオフライン照合には **Update nationwide retail rent** の `offline` を使います。GitHub上での運用には、組み込みの `GITHUB_TOKEN` でPRを作成できるように **Settings → Actions → General → Workflow permissions → Allow GitHub Actions to create and approve pull requests** を有効にします。公開リポジトリでは60日間活動がないと定期ワークフローが自動停止するため、長期停止後はActionsで有効化の状態を確認します。[GitHub Actionsの定期イベント](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

組み込みの `GITHUB_TOKEN` が更新PRを作成・更新した場合、`pull_request` の検証には実行の承認が必要です。**Files changed** で変更範囲を確認し、問題がなければ **Approve workflows to run** を選びます。検証が成功した後に、収録期間、対象地域、原本・加工値の差分を確認して採用を判断します。

[通常のデータ更新をどこまで自動化するか](docs/data-admission.md) に専用GitHub Appによる検証の自動起動、出典ごとの判定基準、段階的な導入方法をまとめました。自動マージには、最新のmainでの必須チェックとリポジトリ変数 `ROUTINE_DATA_MERGE=enabled` の両方が必要です。

検証済みの更新パッチと起点コミットは `source-patch-v1-<出典>-<起点SHA>-<版識別子のSHA256>` の成果物に14日間保存します。PR提出だけが失敗したときは、出典・版・`main` の起点SHA・生成元の正規ワークフローを照合してパッチを再利用し、原本の再取得・再加工を省きます。期限切れや版・起点SHAの変更時はパッチを再生成します。パッチを手元で検算する場合は、成果物をリポジトリの外で展開し、別のチェックアウトで確認します。

```sh
git switch --detach "$(cat /path/to/base-commit.txt)"
git apply --check --index /path/to/source-update.patch
```

家賃の更新PRを確認して `main` にマージすると、そのコミットが街模様の地域データAPIの配信対象になります。画面からリクエストを受けたWorkerは公開GitHubのコミットを一つに固定し、そこから `data/published/retail-rent/current.json` と必要な `areas/<地域コード>.json` を直接読みます。地域ファイルのSHA-256を目録の値と照合します。`main` の先頭を5分間キャッシュするため、マージ直後は前の版が表示される場合があります。

```sh
# 保存済みのCSVから、リポジトリで保管する公開JSONを生成
python3 scripts/publish_retail_rent.py --flat data/derived/rent/retail-prices/monthly.csv data/published/retail-rent
# 版別の静的ファイルを別途配信する場合
python3 scripts/publish_retail_rent.py data/derived/rent/retail-prices/monthly.csv /path/to/public/data/retail-rent
```
