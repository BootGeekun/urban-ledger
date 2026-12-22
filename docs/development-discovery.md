# 都市圏の開発計画を発見して履歴を残す

[Check public data sources](../.github/workflows/check-data-updates.yml) は、登録した20対象のうち定期取得を承認した9出典・16対象を確認します。中野区の検討会、福岡市のJR貝塚駅、箱崎の事業者、関西高速鉄道のなにわ筋線中之島駅部に関する追加4対象は初回の記録を保持し、定期取得の承認を待ちます。[最新の対象一覧と承認範囲](continuous-area-research.md#登録と定期取得の範囲)を参照してください。出典は公式サイトの管理ドメイン、収集対象は一覧・公式ページ等を取得する処理、案件は掲載された事業、観測記録は確認時点の事実です。収集対象は13出典に属し、案件ごとの観測記録を保存して対象ごとの差分をPRに残します。観測開始は2026年12月11日です。後から追加した収集対象は、それぞれの初回観測時点を基準とします。

## 13出典・20収集対象の対応表

| 管理用ドメイン | 収集対象ID | 公式URL |
|---|---|---|
| `metro.tokyo.lg.jp`（東京都） | `tokyo-planning-council`, `tokyo-eia` | [都市計画審議会](https://www.toshiseibi.metro.tokyo.lg.jp/basic/singikai/aramashi)・[環境影響評価](https://www.kankyo1.metro.tokyo.lg.jp/archive/assessment/information/projects_list/ja_list.html) |
| `city.koto.lg.jp`（江東区） | `tokyo-yurakucho` | [地下鉄8号線（有楽町線）の延伸](https://www.city.koto.lg.jp/397101/kurashi/kotsu/kokyo/53247.html) |
| `tokyometro-newline.jp`（東京メトロ） | `tokyo-yurakucho-progress` | [有楽町線延伸の工事進捗](https://www.tokyometro-newline.jp/yurakucho/progress.html) |
| `city.osaka.lg.jp`（大阪市） | `osaka-city-planning-inspections`, `osaka-city-eia`, `osaka-city-retail-inspections` | [都市計画案等の縦覧](https://www.city.osaka.lg.jp/toshikeikaku/page/0000444122.html)・[環境影響評価](https://www.city.osaka.lg.jp/kankyo/page/0000011055.html)・[大型店の届出書縦覧一覧](https://www.city.osaka.lg.jp/keizaisenryaku/page/0000373985.html) |
| `pref.osaka.lg.jp`（大阪府） | `osaka-pref-eia`, `osaka-naniwasuji`, `osaka-retail-new-fy2026` | [環境アセスメント](https://www.pref.osaka.lg.jp/o120070/kankyohozen/assess/jigyou.html)・[なにわ筋線](https://www.pref.osaka.lg.jp/o130080/toshikotsu/naniwasuzisen/index.html)・[令和8年度の大型店新設届出](https://www.pref.osaka.lg.jp/o110060/shogyoshien/daikibokouritenpo/08-5-1.html) |
| `city.yokohama.lg.jp`（横浜市） | `yokohama-eia`, `yokohama-planning-inspections` | [環境影響評価](https://www.city.yokohama.lg.jp/kurashi/machizukuri-kankyo/kankyohozen/hozentorikumi/assessment/shinaijigyou/index.html)・[都市計画案縦覧](https://www.city.yokohama.lg.jp/business/bunyabetsu/kenchiku/toshikeikaku/tetsuduki/04-zyuran-h/houteijyuurann.html) |
| `city.nagoya.jp`（名古屋市） | `nagoya-eia`, `nagoya-planning-notices` | [環境アセスメント](https://www.city.nagoya.jp/shisei/keikaku/1008387/1008424/1008434/1008528/index.html)・[都市計画関係の縦覧等](https://www.city.nagoya.jp/jigyou/toshikeikaku/1034629/1025953/index.html) |
| `pref.aichi.jp`（愛知県） | `aichi-eia` | [環境アセス事業一覧](https://www.pref.aichi.jp/site/assessment/jigyo-list.html) |
| `mlit.go.jp`（国土交通省） | `mlit-urban-certifications` | [認定民間都市再生事業計画](https://www.mlit.go.jp/toshi/crd_machi_tk_000016.html) |
| `city.tokyo-nakano.lg.jp`（中野区） | `nakano-north-experts` | [中野区公式・新北口の有識者会議](https://www.city.tokyo-nakano.lg.jp/kusei/kousou/seido/toshikeikaku/kuyakusyo-sunplaza/yushiki.html) |
| `city.fukuoka.lg.jp`（福岡市） | `fukuoka-jr-kaizuka` | [福岡市公式](https://www.city.fukuoka.lg.jp/)で「JR貝塚駅について」を検索 |
| `kr-railway.co.jp`（関西高速鉄道） | `kr-nakanoshima` | [なにわ筋線の中之島駅部](https://www.kr-railway.co.jp/naniwa/nakanoshima/) |
| `hakozaki-block.jp`（HAKOZAKI BLOCK） | `hakozaki-block` | [九州大学箱崎キャンパス跡地の発表](https://hakozaki-block.jp/news/)・[工事情報](https://hakozaki-block.jp/news/construction/) |

### 個別計画を追う範囲

新しい出典の調査と登録は人が判断します。定期処理は登録済みの対象だけで新しい掲載や添付、同一URLでの資料差し替えを調べます。対象を増やすときは[出典台帳](../scripts/project_sources.py)、取得範囲、利用条件、パーサー、検証、初回観測、索引を一緒に確認してください。同じドメインの別事業やリンク先企業を自動で登録しません。

この4対象の範囲は[取得先と公開項目](../scripts/discovery_notice_scope.py)で固定します。個別資料はその回に公式一覧や取得できた個別記事から確認したリンクに限り、リダイレクト先は追いません。一覧が読めない場合、登録内容を空に置き換えません。記事や添付の一部だけ失敗した場合は実行サマリーで未確認を区別します。掲載外は中止を意味しません。

- 中野区は会議番号、開催日と会議の資料。関係者名や所属を採録しません。
- 福岡市は市の発表日と、明記された開業予定日を分けます。市からJR側へは移動せず、個別ページへのリンクに関する市の案内に従い、利用者向けには市トップと検索語を案内します。
- 関西高速鉄道は中之島駅部の工事案内の日付と資料。移行前の番号だけの資料は確認済みのファイル名に限定します。アップロード先の年月は発表日に使いません。
- 箱崎は通常の発表と工事情報を別個に読み、同じ掲載IDを一つにまとめます。事業基本計画と、選定した掲載の詳細・添付を確認します。工事情報が別の一覧に移っても、二つの一覧で同じ掲載の内容が食い違えば更新を止めます。記事と一覧の日付が違う場合はその詳細の取得失敗として扱います。

工事資料と発表の件数は事業数を表しません。短い独自の分類名、日付、許可した資料の参照先、変更確認用のハッシュを記録し、本文、写真、図面、PDF原本は公開しません。資料の題名から開業・着工の実績を確定しません。未登録の案内先を検出した場合は必要に応じて `linkNeedsReview` を残し、人が公式一覧から見直します。資料を読む際は各発表主体の規約も確認してください。

## 地域の年表から観測履歴を参照する

収集対象別に `data/published/project-history-index/<収集対象ID>/current.json` を配信します。
`observations` は観測時刻 `observedAt`（UTC）の昇順です。時刻のコロンをハイフンに置き換えると
`data/published/project-history/<収集対象ID>/<時刻>.json` を特定できます。
ファイルを受け取ったら、JSONを解析する前に受信したバイト列の SHA-256 と目録の `sha256` を照合します。
観測時刻は収集側が変更を確認した時刻です。公表日、着工日、完成予定日は各資料の記載から個別に判断します。

観測記録と原本は追記専用です。変化があった収集対象の目録だけを同じPRで更新します。
自動取り込みでは、既存の目録に追加分の時刻とハッシュを加えた結果に完全一致する場合だけ目録の変更を認めます。
新しい収集対象を加える際は初回の観測と目録を一緒にレビューします。全件の再生成と照合には次のコマンドを使います。

```sh
python3 -B scripts/project_history_index.py --output data/published/project-history-index
python3 -B scripts/verify_project_history.py
```

## 開発計画の一覧から案件を識別する方法

| 公表元・掲載ページ | 収集範囲・識別方法 |
|---|---|
| [東京都都市計画審議会](https://www.toshiseibi.metro.tokyo.lg.jp/basic/singikai/aramashi) | 直近4回の議案を開催回と議案番号で識別。議案の「決定」は提案の区分。告示による決定とは別の段階 |
| [大阪市の縦覧](https://www.city.osaka.lg.jp/toshikeikaku/page/0000444122.html) | 原案・案の現行欄と過去の縦覧PDF2種。種類、開始日、正規化した件名で照合 |
| [名古屋市の都市計画案の縦覧等](https://www.city.nagoya.jp/jigyou/toshikeikaku/1034629/1025953/index.html) | 現行と過去の告知、リンクされた素案。掲載形態が変わると別の告知IDが付く場合がある |
| [国土交通省の認定民間都市再生事業計画](https://www.mlit.go.jp/toshi/crd_machi_tk_000016.html) | 全国の制度対象。認定番号、名称・愛称、地域、認定日・変更日。出典：国土交通省ウェブサイトの掲載表を街模様が加工 |
| [横浜市の都市計画案縦覧](https://www.city.yokohama.lg.jp/business/bunyabetsu/kenchiku/toshikeikaku/tetsuduki/04-zyuran-h/houteijyuurann.html) | 市公式の一覧表から件名、個別ページのURL、縦覧開始・終了日を抽出。個別ページのファイル名と縦覧開始日で縦覧の回を識別 |
| [東京都環境局](https://www.kankyo1.metro.tokyo.lg.jp/archive/assessment/information/projects_list/ja_list.html)・[横浜市](https://www.city.yokohama.lg.jp/kurashi/machizukuri-kankyo/kankyohozen/hozentorikumi/assessment/shinaijigyou/index.html) | 環境影響評価の収集対象別の案件番号。東京は手続状況、横浜は対応する目次の資料・手続リンクも取得 |
| [大阪市](https://www.city.osaka.lg.jp/kankyo/page/0000011055.html)・[大阪府](https://www.pref.osaka.lg.jp/o120070/kankyohozen/assess/jigyou.html) | 環境影響評価の区分と番号。同一事業が府と市に掲載される場合も両方の出典を保存 |
| [名古屋市](https://www.city.nagoya.jp/shisei/keikaku/1008387/1008424/1008434/1008528/index.html) | 手続中・手続終了の両一覧に同じ整理番号を使用 |
| [愛知県・環境アセス事業一覧](https://www.pref.aichi.jp/site/assessment/jigyo-list.html) | 県掲載の法・条例対象事業。配慮書・方法書・準備書・評価書と廃止公表を含む |

## 定期収集と手動確認

[共通の定刻処理](update-timing.md#定期照会と再試行)は前回の成功から157時間（6日13時間）以上たった収集対象を選びます。成功時刻、再試行、失敗判定、PRは収集対象ごとに管理します。ロック取得後に期限を再確認し、待機中に同じ対象の収集が成功していればアクセスしません。遅延や起動漏れで間隔が延びる場合があります。短期間で掲載が終了する告知は、確認の間に見逃すことがあります。

変更が0件でも収集対象ごとに成功時刻を記録し、手動収集の成功も次回の起点にします。今回選ばれなかった対象にはアクセスしません。通信障害時は[共通の再試行期限](update-timing.md#取得失敗時の再試行)を使います。初回やGitHub側のキャッシュ失効で記録がない収集対象は、3時間ごとの10枠に最大2対象ずつ割り当てます。この枠は初回の負荷分散にだけ使います。初回の組がすべて失敗しても同じ枠の再実行で別の組を追加しません。その枠の対象がすでに記録済みなら、直近の未確認の組を1組だけ繰り上げます。たとえば6:13の枠が抜け、9:13の組がすでに確認済みなら、9:13に6:13の組を確認できます。

共通ワークフローの `development-projects` は、登録済みの収集対象のうち、定期起動と同じ条件で期限を迎えた対象や再試行が必要な対象を確認します。[開発計画の手動収集](../.github/workflows/collect-development-discovery.yml) を既定の設定で直接実行すると、指定した収集対象IDをすぐに確認し、空欄なら開発計画の一覧をすべて確認します。鉄道・大型店の5対象は [Collect official project history](../.github/workflows/collect-project-history.yml) から即時確認できます。

## 収集結果の読み方

固定の計画ページと大阪市の縦覧一覧・原表は、転送先へ接続する前に停止します。発見用の一覧・詳細・PDFは従来どおり、登録範囲で許可した転送だけをたどります。

これらの資料で有効な `Content-Length` があるのに受信量が足りない場合、読めた部分を新しい履歴やPDFの指紋に使いません。通信の中断として再試行対象にします。長さの重複、不正値、容量超過は資料の確認が必要です。長さの宣言がない場合は受信量の上限と資料別の検証を使い、長さだけを根拠に欠落を検出することはできません。

`Transfer-Encoding` があれば、HTTP処理系が解釈する単一の `chunked` だけを許可し、長さの宣言との併記を拒否します。分割転送が途中で切れた場合も再試行の対象です。

実行概要と手元の標準エラー出力に、収集対象ごとに一覧、明細、リンク先PDF、保存対象の原本の件数を出します。一覧は複数のページを含めて1回の必須確認として数えます。リンク先PDFは現在掲載中の案件について、その時点で判明した直接リンクの重複を除いた数です。未訪問の明細にしかないリンクは母数に入りません。

- `Targeted` は対象、`Selected` は今回の選択、`Succeeded` は成功、`Failed` は失敗、`Unselected` は今回の枠外です。確認できなかった対象数には「—」を表示します。
- 検証済みのPDFへのHTTP 304は変更なしの成功です。本文が同一でETagなどだけが変わった場合は `HTTP validators only` と表示します。PDFの初回照合や差し替えは根拠資料の変更で、工事の進捗を意味しません。
- 任意の明細・PDFの個別失敗は `partial` として表示します。ほかの取得・保存が成功すれば、次の通常周期で再び対象になり得ます。直ちに全件を取り直す処理はありません。一覧や保存必須の大阪市原本の失敗は収集失敗です。
- 前回との比較には、採用済みとレビュー中を合わせた最新の記録を使います。観測の成功後にもPR提出が失敗することがあるため、最終的な成否はジョブ結果を確認します。

## 開始日より終了日が早いとき

[共通の期間検査](../scripts/project_periods.py)には、同じ資料の中で開始・終了の対応が確定する項目だけを登録します。同日中の縦覧や年をまたぐ期間は正常です。会議、提出期限、着工など、別々の出来事の前後関係は推定しません。

| 収集対象 | 比較する日付 | 矛盾の影響範囲 |
| --- | --- | --- |
| 愛知県の環境影響評価 | 同じ事業・手続の縦覧期間と公表期間、それぞれの両端 | 同じ手続の期間と、年を引き継ぐ住民意見提出期限 |
| 名古屋市の環境影響評価 | 縦覧・閲覧・提出など、期間と確認できる同一項目の両端 | 同じ段階・文書・項目の期間 |
| 名古屋市の都市計画 | 一覧と詳細でそれぞれの開始日・終了日。開始日だけの案内もある | 詳細なら期間の原文・開始日・終了日。一覧ならその回の一覧 |
| 大阪市・横浜市の都市計画、大阪市の大型店届出 | 同じ告知の縦覧開始日・終了日 | その回の一覧。従来の資料ごとの全件検証も行う |

### 詳細の保留と再確認

たとえば、縦覧が「2026年1月6日～2025年2月6日」で、同じ行に「2月20日 住民意見の提出期限」とあると、提出期限にも終了年の誤りが及びます。次の順に扱います。

1. 同じ事業・手続について、[登録済みの別の公式資料](../scripts/project_period_evidence.json)を確認できれば、両年が明記された期間を使います。提出期限が連動するときは、その期限にも年を明記した根拠が必要です。以前の値や前後の日付だけでは補正しません。
2. 根拠がない、別資料にアクセスできない、記載が変わった、候補が複数ある場合は対象の項目を保留します。以前に確認できた値があれば維持し、初回であれば未確認のままにします。別の行の審査会、所在地、資料やほかの事業の収集は続けます。項目が消えた、手続を一意に対応付けられない、同じ行の別の予定に誤った年が及ぶおそれがある場合は詳細全体を維持します。
3. 次回以降の取得で、保留したすべての期間について同じ項目の開始日か終了日が一致する正常な期間を一度に確認すると、保留を解除します。発行元が原文を訂正した場合は通常の抽出に戻ります。掲載終了、未取得、別手続の一致、一部だけの回復は解除の根拠になりません。

履歴上の `periodHold` にある逆転した期間は調査用です。年表や分析には `detail.facts` を使います。収集対象・事業・手続・項目を組み合わせた識別子が `field` です。`explicit` は原文にも両年の記載があり、`unconfirmed` は年の省略や改行などで確認できなかった場合です。部分更新時は `partialObservedAt` に確認時刻を残し、既存の `factsObservedAt` は進めません。初回の部分更新では両方が同じ時刻です。

実行サマリーの `Held` は保留を含む詳細数で、`Selected` は成功・失敗・保留の合計です。別資料での確認件数と、保留中の独立した更新件数は別に示します。同じ保留は再通知せず、変化がなければ観測も増えません。掲載中の保留があれば `partial` とし、完全取得の証明は付けません。保留だけで障害IssueやAI修復は起動しません。

### 別資料の登録と再利用

- 同じ発行元の別の公式ページを確認し、事業、手続、期間の種類、両端の日付、必要な提出期限を照合します。誤記の両端に年の明記があり、月日が両端とも一致し、片方の日付だけ年が異なる場合が対象です。登録はコードレビューを経ます。補正後の日付を直接指定する欄はありません。
- [登録簿](../scripts/project_period_evidence.json)の `records` に原文と根拠のURL・引用、事業と項目の識別情報、確認時刻、両原本のSHA-256、別資料の表示テキストのSHA-256を追加します。テキストは [visible_text](../scripts/project_period_holds.py) で正規化します。保存した2つのHTMLで次を実行し、確認結果をレビューします。原本の扱いは各発行元の利用条件に従います。

```sh
python3 -B scripts/project_period_evidence.py scripts/project_period_evidence.json primary.html reference.html
```

- 収集時に事業・手続・項目・原文が一致した場合に限り、登録済みの別資料を既存の発行元制限のもとで再取得します。本文の照合が通った場合に `periodEvidence` に原記載、採用値、参照URL、確認時刻、登録内容の識別子を記録します。履歴検証では外部通信をせず、登録と明細を照合します。
- 証拠を取り消す際は元の登録を残し、`retired` に識別子と失効時刻（UTC）を記録します。過去の観測を保持し、新たな確認には使用しません。更新時は再確認した根拠を別の登録として追加します。
- 既存の採用値と一致し、保留から根拠付きに変わるだけの差分は[通常更新の候補](data-admission.md)です。数値の変更、ほかの事業の更新、PDFの変更などを一緒に自動承認することはありません。

一覧の一部を取り除くと掲載終了と誤って扱うおそれがあります。必須の一覧に矛盾があればその収集対象の更新を止め、ほかの収集対象は通常どおり処理します。導入前のPRに逆転した観測が残る場合は、その上に追記せず、採用済みの履歴から再収集します。[再提出の確認手順](auto-repair.md#136-の点検と復旧)に従い、未採用の変更と照合してください。

## 初回と変更の見分け方

JSONは収集対象内で安定したIDを使い、都市圏を横断する同一案件の判定は行いません。掲載した案件・告知数を足し合わせても、実際の開発件数にはなりません。発表元が撤回や中止を明示するまでは、掲載範囲から外れた記録をそのまま保ちます。

- `baselineObservedAt` は一覧の初回観測。各行の `firstObservedAt` がこれと異なれば後から発見した記録です。資料に載る受付日・公示日・予定日とは区別します。
- `listed` はその時点の収集範囲への掲載状況を示します。審議会の直近4回から外れた議案も過去記録が残ります。
- `trackUrl` があると個別ページも再確認します。一覧は毎回全範囲を比較し、明細は収集対象ごとに1回12件までとし、新規と順番に再訪する枠を設けます。明細の `factsObservedAt` はその内容を初めて確認した時刻です。一覧に表示された手続の終了も記録します。
- 直接確認できるPDFは収集対象ごとに1回6件まで、1件64 MiBまで読み、同じURLの中身が変わった場合もSHA-256で区別します。発表元がETagやLast-Modifiedを返す場合は、次回から条件付きリクエストを使い、304なら本文を再ダウンロードしません。資料へのリンクがさらに別のHTML目次を経由する場合は、そのリンクの観測までとなるものがあります。通信失敗や容量超過では最後に取得した値を維持し、ジョブログに対象を記録します。確認の合間に起きて元へ戻った変更は拾えない場合があります。
- 大阪市が作成した過去の縦覧期間・件名の表2種は原本も [data/raw/development-discovery](../data/raw/development-discovery) にSHA-256単位で保管します。出典は大阪市「地区計画等原案及び都市計画案の縦覧」。各版の元URLと利用条件を観測JSONに記録します。添付図面・事業者提供資料はリンクと確認できた事実、対象PDFのハッシュを残します。[大阪市の掲載データの利用条件](https://www.city.osaka.lg.jp/main/site_policy/0000000160.html)

## 横浜市の縦覧は一覧の公表事項だけを記録する

[初回観測](../data/published/project-history/yokohama-planning-inspections/2026-12-13T00-22-23Z.json) は2026年12月13日。横浜市「都市計画案縦覧」の表から街模様が抜粋し、日付を西暦に統一しました。市の[サイトポリシー第3項](https://www.city.yokohama.lg.jp/aboutweb/sitepolicy.html)で自由利用できる簡単な表が対象です。一覧を1回読み、個別ページは `noticeUrl` にリンクを残します。説明文・意見書・図面を収集せず、一覧の記載から行政区も推定しません。

- 初回は横浜上瀬谷インター線の1件で、縦覧期間は11月13日から12月28日まで。期間には開始日・終了日を記録します。閲覧できない日や受付時刻は[市の個別告知](https://www.city.yokohama.lg.jp/business/bunyabetsu/kenchiku/toshikeikaku/tetsuduki/04-zyuran-h/ic.html)で確認してください。開業日や都市計画の決定日を示すものではありません。観測の間に掲載と終了が両方あった告知は検出できません。
- ID は縦覧の回を識別するためのものです。件名訂正や終了日の延長では維持します。開始日またはURLの変更は別の記録になるため、同じURLで期間が重なる場合は訂正の可能性を原表と照合します。案件内容の変更は人が確認して採用します。
- `listed` は観測時の掲載有無です。最後の1件が消える場合は、対象ページと見出しを確認し、本文が「現在、縦覧を行っている案件はありません。」だけの場合（先頭の「・」は任意）に限り、過去の記録を保持して全件を掲載外とします。この表示は同市の[原案の縦覧](https://www.city.yokohama.lg.jp/business/bunyabetsu/kenchiku/toshikeikaku/tetsuduki/03-zyuran-g/03-zyuran-g.html)で確認し、今回の案のページでは模擬データで検証しました。空表・書式変更・一部行の読取失敗なら更新せず、前回観測以降は未確認です。

## 愛知県の接続を確認する

[県の事業一覧](https://www.pref.aichi.jp/site/assessment/jigyo-list.html)では、調査環境からの通常のGETで自己リダイレクトや403が観測されました。同じURLを改めて取得すると、収集用クライアントと標準クライアントの両方がHTTP 200で「事業一覧」を返し、5表・43行を読めました。拒否の原因は特定できていません。12月11日のGitHub Actionsでは、診断ジョブで県一覧が403となった一方、同じ実行の収集ジョブは一覧43件を取得しました。県の一覧も前回の成功から157時間以上たつと確認対象になります。名古屋市の一覧は別ホストで取得します。手動実行の `aichi-access` ジョブでは、GitHubホストランナーから県の一覧・県のアセス入口・名古屋市を照会し、HTTPSの同一ホストへのリダイレクト、最終ステータス、期待するページタイトルの有無を出力します。検索結果やエラーページから県の案件を生成することはありません。

## 実行

Python 3.12、lxml、pdftotextを使います。対象の一覧は `python3 scripts/collect_development_discovery.py --list-sources all` で確認できます。

```sh
python3 scripts/collect_development_discovery.py --source osaka-city-planning-inspections
python3 scripts/collect_development_discovery.py --source yokohama-planning-inspections
python3 scripts/project_history_index.py --output data/published/project-history-index
python3 scripts/verify_project_history.py
```

作業用に保存する場合は `--history-dir` と `--originals-dir` で観測・原本のディレクトリを別々に指定できます。
