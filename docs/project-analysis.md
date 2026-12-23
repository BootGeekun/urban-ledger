# 開発計画と地域の変化を照合する

市区ごとの概況に加え、事業区域と周辺地域の違いを明示して、売却・購入・転居・土地活用の判断に使える資料を作る。候補を探す、根拠と統計を確かめる、原稿を照合する、公開を判断する、の順に進める。定期収集、地域の月次解説、公開データの自動更新から独立した手元の作業で、AIサービスの認証や定期生成は不要。

## 事業を確認する

複数の公表一覧を横断する場合は、[開発事業と所在地の照合](project-links.md)で事業の重複、棟・工区と全体の関係、場所の記載を確認できる。照合の結果と事業の経過を示す記録・原資料の数は別に扱う。

```sh
umask 077
export PYTHONPATH=scripts
work="$HOME/.local/state/urban-ledger/project-analysis"
mkdir -p "$work/primary"
python3 -B -m insights.project_candidates --out "$work/candidates.json"
```

`mlit-urban-certifications` の直近2回の採用観測から、認定番号別に新規掲載・掲載変更・再掲載・掲載取り下げ候補などを列挙する。観測が初めてなら初回一覧として扱う。掲載日、認定日、着工日はそれぞれ違う。資料のハッシュを初めて採取しただけでは原典の改訂としない。この台帳に載らない案件もある。都道府県と市区名が住民基本台帳目録に一意に合う場合だけ地域の候補を付ける。事業者、工区、事業範囲、適用時期は個別の原典で確認する。

### 全国の調査表から再確認する地区を探す

国交省の都市計画現況調査は、民間都市再生事業の認定一覧とは対象も調査時点も異なる。下の2組は独立して実行できる。各組の最初のコマンドが[調査表と照合用の住民基本台帳を復元](raw-storage.md)する。XLSの読み取りには `requirements-housing-rent.txt` の `xlrd` を使う。出力先は毎回、リポジトリや配信先の外に新しいファイルを指定する。

```sh
python3 -B scripts/table_restore.py --source urban-redevelopment --install
python3 -B -m insights.project_survey --dataset urban-redevelopment --out "$work/redevelopment-01.json"

python3 -B scripts/table_restore.py --source urban-district-plans --install
python3 -B -m insights.project_survey --dataset urban-district-plans --out "$work/plans-01.json"
```

保存済みの新旧の原表から公開データを再生成し、採用版との一致を確認する。共同掲載は1行として対象の全地域コードを残す。行番号は元のExcelを開くための手掛かりで、他の版や別の調査表には引き継がない。

| 区分 | 何を確認するか |
|---|---|
| `fields_changed` | 原表の項目ごとの新旧の記載。表記の訂正や日付の書き換えも含む。市街地再開発事業の「完了（予定）」は実績と予定が混在する。 |
| `previous_details_missing` | 地区計画で旧版の面積3欄がすべて0で、ねらい・建築物等の事項・決定年月日が空欄の行。面積が0から増えたとは扱えない。 |
| `previous_only`、`current_only` | 片方の地区計画の表でだけ同じ名称と地域を確認できた行。改称、区域の変更、訂正もありうる。廃止や新規の決定を判定しない。 |

市街地再開発事業では、両版で名称・都市・種別・当初決定日などを照合できた行だけを比較する。地区計画では名称と地域の一致から比較する。別々の表にある同名の地区や同日決定の地区を自動で結び付けない。候補件数は開発案件数ではない。自治体の最新の決定書、計画図、事業者の発表から対象区域と現況を確かめて次へ進む。

### 原稿に使う範囲と記述を指定する

`cases.json` は[確認用レポートの入力](project-review.md)に、記述ごとの固有の `id` を加えたもの。ここで用意した `readings` は背景メモとして扱い、詳細版の本文には転載しない。`claims` の `asOf` は資料が述べる時点、`eventDate` は明示できる事実の発生日（YYYY-MM-DD）、`expiresAt` はその案内を現行扱いできなくなる境界（タイムゾーン付き）。予定や目標には発表主体を付ける。期限を過ぎただけで開業済み・供用済みとはしない。

`selection.json` は案件IDをキーにする。次は架空の項目例。`anchor` は当該案件の採用観測の根拠ID。採用行の一意な識別子、事業名、発表主体、所在地、地域コードの範囲を確認する。

```json
{
  "sample": {
    "areaCode": "12345", "category": "road", "scope": "市全体の統計。道路沿いだけの数値は未確認。",
    "identity": {
      "anchor": "notice", "collector": "sample-source", "record": "sample-01",
      "issuer": "試験市", "host": "example.org", "name": "試験市道路の計画", "site": "試験地区"
    },
    "places": {}
  }
}
```

- 市までしか確認できない資料を行政区につなぐ場合、`identity.locationEvidence` に `source`（別途照合した一次資料ID）、`project`（原表上の事業名の識別部分）、`address`（原文の所在）を指定する。Poppler の `pdftotext` で同じPDF内の両方を照合する。文字列の一致だけで同一の区域とは保証できないので、同じ表の行や図面を人も確認する。画像だけの資料を根拠に機械的な判定はしない。
- 再開発地区の調査表とつなぐ場合、`district` に `source`、`name`、`type`、`initialDecision` を指定する。市区、地区名、種類、当初決定日の一致と重複の有無を検査する。隣接地区や当初決定日だけの一致から工事や手続の進捗を推定しない。
- 駅や地区を特定した場合だけ `places` に `landStation`、`saleStations`、`passengerStations`、`districtSales`、`rentalTowns` を追加する。[入力の選択条件](../scripts/insights/project_tables.py)と[駅の照合例](../tests/test_project_passengers.py)を参照。駅、住所、町丁・字、行政区、事業範囲がそれぞれどこまで重なるかを `scope` に書く。

| 種別 | 優先する比較 |
| --- | --- |
| `rail` 鉄道・新駅 | 既存駅の乗降、地価、駅・地区別の成約、人口・昼間人口、借家 |
| `precinct` 駅前再開発 | 地価、成約、乗降、人口・昼間人口、分譲着工 |
| `residential` 分譲住宅 | 成約、分譲着工、人口・借家、地価 |
| `rental` 賃貸住宅・寮 | 貸家着工、借家、支払家賃、人口、乗降、地価、成約 |
| `retail` 商業施設 | 人口・昼間人口、借家、乗降、成約、地価 |
| `road` 道路、`logistics` 物流 | 地価、人口・昼間人口、借家。道路前面の交通量や倉庫用地の価格とは区別 |
| `public` 公共施設 | 人口・昼間人口、借家、乗降 |

### 地域の背景を追加する

案件ごとに、次のように `selection.json` の同じ階層に指定する。省略時は既存の選択と結果を維持する。

```json
{
  "contextTables": [
    "domestic_migration", "rental_vacancies", "daytime", "population_projection", "economic_census"
  ],
  "economicIndustries": ["I", "K", "P"]
}
```

| 選択項目 | 地域全体の参考値 | 読めないこと |
|---|---|---|
| `domestic_migration` | 直近3年の国内の転入超過数。全年齢と20代（20〜24歳＋25〜29歳） | 海外移動や自然増減、事業の影響 |
| `rental_vacancies` | 住宅・土地統計調査の賃貸用の空き家数。2013・2018・2023年の各10月1日。調査の除外地域がある年は空欄 | 現在の空室率。公表上の0も空き家皆無とは限らない |
| `daytime` | 国勢調査の昼間人口と常住人口。2015・2020年。既存表があれば同じIDで置換 | 予定地の通行人や来客数 |
| `population_projection` | [社人研の2023年推計](population-projections.md)。2020年国勢調査を基準に、2025〜2050年を推計 | 事業完成後の確定人口、資料にない年次の値 |
| `economic_census` | [2021年の事業所数・従業者数](economic-census.md)。第9-1A表・第9-1B表のそれぞれの全産業計が分母 | 現在の入居企業や住民の就業先 |

`economicIndustries` は経済センサスを選ぶときだけ使える。大分類A〜Sから最大3業種で、上の例は卸売業・小売業、不動産業・物品賃貸業、医療・福祉。表IDは `economic_establishments` と `economic_employees`。秘匿値を他の行の差から推定しない。

賃貸用空き家の表は調査日のほかに原表の公開時刻で絞る。[2018年分](https://www.e-stat.go.jp/stat-search/files?stat_infid=000031865669) は2019年9月30日14時、[2023年分](https://www.e-stat.go.jp/stat-search/files?stat_infid=000040209842) は2024年9月25日14時以降に使う（日本時間）。2013年分は都道府県ごとの市区町村第1表を照合した。46都道府県は公開日の翌日から使う。大分県だけは2回目の公開日を特定できないため、保存版を取得した2026年12月10日の翌日から使う。採用原表のIDとハッシュは [版ごとの照合表](../scripts/insights/project_housing_releases.py) に固定し、差し替え時は公開時刻を再確認する。

社人研の表は、実績と推計を分けた4系列と指定年の組だけを受け付ける。2020年の実績と2025年以降の推計は別系列のため、もう一方の系列の同年のセルは対象外になる。原稿では `{{named:population_projection:将来推計 20代人口:2050}}` のように系列を明示する。2025年も今回の版では推計に当たる。

国勢調査との増減率は `{{forecast_pct:population_projection:総人口:2050}}%` の形式で指定できる。総人口または20代人口を同じ集団の2020年実績と照合し、対象年・推計との明記・比較の基準を本文に必ず付ける。分母が0の場合は算出しない。

対象地域に合わなければ制約を残し、広域の数字で埋めない。例えば浜通り13市町村の推計は市別に分割せず、浜松市の再編後の3区は公式の参考表がある推計だけを使う。2統計は特定版を人が確認して取り込み、検証・集計には保存原本を使用する。定期的な外部アクセスは発生しない。既存の原稿に統計を追加したら、根拠と地域の対応を確認し、以前の承認を流用しない。

各表は5桁の地域コードで取得してから地域名と照合する。町村の原表では郡名の省略を認める。例えば赤穂郡上郡町は「上郡町」でも一致する。異体字は確認したコードと正式名の組に限定する（40344の須惠町と須恵町、04203の塩竈市と塩竃市）。別の郡名、旧市名、異なる自治体コードを町村名だけで結合しない。昼間人口・常住人口の原表の記号は比較表では空欄にし、両方の数値が確認できる年だけで比率を算出する。

### 必要な場合だけ地区別成約を取得する

```sh
python3 -B -m insights.project_extract --code "$municipality" --district "$district" \
  --end-year "$year" --out "$work/primary/sales"
```

`REINFOLIB_API_KEY` を環境に設定する。1市区、最大4地区（`--district` の繰り返し）、対象年まで5年分をXIT001の区分02で年1回ずつ照会する。`references.json` の各 `path` に `--primary-root` からの相対ディレクトリ（例 `sales/`）を付け、配列を `places.districtSales` に指定する。応答全文やキーは出力しない。公表事例から個別に計算した成約㎡単価の中央値で、比較に使う四半期がそろい10件以上ある場合に限る。前年までの通年と当年・前年の上半期を分ける。同じ市区の複数地区を比べる場合は同じ取得記録が必要。報告件数と市場全体の取引総数、駅別の平均値と地区別の中央値、売り出し価格と成約価格は区別する。

### 地価と過去の開業事例

地価変動を再集計する場合は、以下の手順で[地価公示の原本（L01）](raw-storage.md#地価で使う分だけ取り出す)を復元する。`landStation` で最寄り駅別に比較する場合や、`precedent` で開業事例を調べる場合は、駅の位置を照合するための駅別乗降客数の原本（S12）も復元する。既に復元済みのファイルは照合して再利用する。

```sh
# 地価公示の年別比較
python3 -B scripts/land_restore.py --series L01 --install

# 最寄り駅別の比較または開業事例の分析に追加
python3 -B scripts/table_restore.py --prepare station-passengers --install
```

年別の地価変動は地価公示の各年の原本で継続標準地を照合する。最寄り駅別は同名駅を区別できることを確認し、駅を最寄りとする地点と区域内の他地点で、地点ごとの前年比の中央値と件数を比較する。毎年の比較対象は異なり得る。

開業実績と資料がある場合、`precedent` に `claimId` と `opening`（`operator`、`line`、`stations`、`date`）を付ける。鉄道事業者・路線・新駅・日付を照合し、開業直前の1月1日を基準に、前後各5年間の同じ住宅地の標準地を距離帯別に比較する。距離の区切りを変えたときや1駅ずつ除いたときの変動も確認する。駅形状との直線距離は徒歩動線と異なる。景気、他路線、併設の開発、開業を見込んだ先行変化などが残るため、比較結果を開業による効果や将来の予測値として使わない。

## 根拠を固めてから原稿を書く

```sh
python3 -B -m insights.project_analysis --input "$work/cases.json" --selection "$work/selection.json" \
  --primary-root "$work/primary" --out "$work/facts-01"
```

出力先は毎回新規のディレクトリにする。`facts.json` は照合済み記述・統計表・欠測理由、`trace.json` は原典ハッシュと統計の参照版。時点を固定する場合は両工程で同じ `--as-of` を指定する。原本が変わった場合は改めて確認する。

`stories.json` は案件IDごとの `basis`（`facts.json` の値）、`focus`、`lead`、`reviewBy`、`decisions`、`changes`、任意の `related` を持つ。`lead` に `headline`、`reading`、`claimIds`、`tableIds` を付け、`decisions` の `sell`、`buy`、`move`、`land` はそれぞれ独立した解釈と `changesIf`（何が分かれば判断が変わるか）を持つ。`changes` は `before` と `after` の根拠記述IDに `note` を添える。関連案件には `id` と `basis`、両側の根拠ID `here` と `there`、`note` が必要。単に近所という理由で同じ工事・開業とは扱わない。

文章には引用する表のIDと系列（0始まり）と期間を指定する。例えば単位が戸の表なら `{{v:starts:0:2025}}戸`、標本数は `{{n:land:0:2025}}地点`、変化率は `{{pct:starts:0:2024:2025}}%`、百分率の2系列の差は `{{gap:land:0:1:2025}}ポイント`。参照先・単位・一部の数値表現を検査する。文章の意味、年の取り違え、因果の妥当性には別の校閲が必要。[架空の原稿と検証例](../tests/test_project_analysis.py)を参照。

```sh
python3 -B -m insights.project_analysis --input "$work/cases.json" --selection "$work/selection.json" \
  --primary-root "$work/primary" --stories "$work/stories.json" --out "$work/review-01"
```

`review.json` は非公開の閲覧用。`fingerprints.json` は照合基準時点と案件別SHA-256を記録する。元データ、原稿、日時が変わったら再確認する。検証失敗時に新しい版は作られない。

## 前の版から確認し直す箇所を絞る

定期的に追跡する記事は、最終の原稿組み立て時に `project_links.edition` を使い、資料のどの行を根拠にしたかを記録します。[開発資料の変更を地域レポートで確認する](project-link-refresh.md)の手順を使います。原典そのものや地域統計を含む照合は以下で行います。

初回の `review-01` を残したまま、採用データや手元の原典を更新した後で実行する。ネットワークや生成APIへの通信は発生しない。

```sh
python3 -B -m insights.project_followup --edition "$work/review-01" \
  --input "$work/cases.json" --selection "$work/selection.json" \
  --primary-root "$work/primary" --out "$work/check-02.json"
```

チェック時点は実行時刻。前回の照合時刻から現在までの `--as-of` も指定できる。使うデータは実行時の台帳と手元の資料で、外部サイトの未収集の改訂や過去の採用版を復元する機能はない。案件IDは継続して使用する。前回の原稿と指紋が合わない、入力が空、案件が重複する場合は比較を中止する。

| 判定 | 確認すること |
|---|---|
| `unchanged` | 使用した根拠・表と期限に差がない。未使用の全国統計の版番号や照合時刻だけが変わっても再執筆の対象にしない。 |
| `review` | `claims`、`tables`、`readings`、`changes`、`related` で記録・統計表・目的別解説・経緯・関連先を確認する。期限到達を事業の完了とみなさない。 |
| `unverified` | 原典ファイルの読込不能は `unreadable`、採用版や固定内容との不一致などは `unverified`。両方が空なら統計や入力を含め個別に再検証する。他の案件も点検して結果を残し、終了コード1を返す。 |
| `new` / `absent` | 今回の入力への追加・入力からの消失。事業の新規着手や中止を意味しない。 |

目的ごとの影響は前回の引用先からたどる。関連先の根拠版を差し替える必要があるときは `rebind` に対象IDを出す。相手の別の表だけが変わった場合、関連文自体の根拠が変わったとは判定しない。本文で引用していない案内の失効も `expired` で確認する。案件全体の再審査日を迎えたら `reviewDue` で全目的に注意を促す。

結果は点検の手掛かりに限る。元の解説や承認記録は書き換わらない。根拠を確認し、必要な箇所を編集してから別の版を作る。新しい点検結果には新しい出力パスを使う。

## 公開してよい案件だけを受け渡す

確認者が `fingerprints.json` の `asOf` と `reports` のうち承認する案件IDとダイジェストだけを判断記録に転記し、`schemaVersion` を `1`、`distribution` を `public`、`approvedAt` を承認時刻として記入する。`confirmed` は `sources`（原典）、`scope`（範囲）、`interpretation`（記述）、`redistribution`（再配布条件）の4点を実際に確認した記録。非公開のまま閲覧したい段階では実行しない。

```sh
python3 -B -m insights.project_release --input "$work/cases.json" --selection "$work/selection.json" \
  --primary-root "$work/primary" --stories "$work/stories.json" --decision "$work/decision.json" \
  --out "$work/approved-01"
```

根拠から復元し、同じ原稿・日時・公開範囲を確認する。期限切れの現行記述や再確認期限を過ぎた案件は先に再審査する。相互参照は同じ市区の対象を一緒に承認する。承認者の認証はGitHubのレビューで別途行う。ダイジェストで分かるのは確認した内容との一致まで。

出力は公開候補の全体版。自動コピー・コミットは行わない。公開前に対象市区と削除予定の差分を確認し、`current.json` と `areas/<code>.json` のみを `data/published/project-reports/` に置く。初回から通常のレビューPRを使い、版・地域の参照・項目・期限・SHA-256の検証を通す。資料、原稿、判断記録、指紋ファイルをGitに入れない。公開済みの期限を迎えたら表示側で最新の案内を取り下げ、新しい資料が確認でき次第更新する。過去版に戻す場合も現在の期限・公表状況を確認する。

公開版は `current.json` と各地域ファイルをUTF-8で記録し、それぞれ512 KiBまでとする。出典は認証情報を含まないHTTPS URLを使い、国際化ドメイン名はASCIIのPunycode表記にする。上限やURLの形式に抵触する場合は、出典と原稿を確認した上で公開版を組み直す。

市区全体と複数の町を並べる民営借家世帯割合の表は、行番号の代わりに `{{named:town_renters:架空区全体:2025}}%` の形式を必須とする。系列の名称が一致する行を探して地名と数値を一緒に表示する。系列の追加や並べ替えで町の値を区全体の値として紹介することを防ぐ。ほかの表でも `named` を使える。
