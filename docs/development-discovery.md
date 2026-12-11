# 都市圏の開発計画を発見して履歴を残す

[定期収集](../.github/workflows/collect-development-discovery.yml)は、公式一覧で新しい番号や告知を見つけると追跡対象へ加えます。初回は2026年12月11日時点の一覧を基準とし、初回掲載分とその後に初めて観測した案件を区別できます。出典ごとに差分をPRに残し、採用した履歴を [project-history](../data/published/project-history) で公開します。既存の[鉄道・大型店の定期収集](project-history.md)も引き続き動きます。

| 標準の照会間隔 | 発表元 | 一覧の範囲・識別方法 |
|---|---|---|
| 21時間 | [東京都都市計画審議会](https://www.toshiseibi.metro.tokyo.lg.jp/basic/singikai/aramashi) | 直近4回の議案を開催回と議案番号で識別。議案の「決定」は提案の区分。告示による決定とは別の段階 |
| 21時間 | [大阪市の縦覧](https://www.city.osaka.lg.jp/toshikeikaku/page/0000444122.html) | 原案・案の現行欄と過去の縦覧PDF2種。種類、開始日、正規化した件名で照合 |
| 21時間 | [名古屋市の都市計画案の縦覧等](https://www.city.nagoya.jp/jigyou/toshikeikaku/1034629/1025953/index.html) | 現行と過去の告知、リンクされた素案。掲載形態が変わると別の告知IDが付く場合がある |
| 6日3時間 | [国土交通省の認定民間都市再生事業計画](https://www.mlit.go.jp/toshi/crd_machi_tk_000016.html) | 全国の制度対象。認定番号、名称・愛称、地域、認定日・変更日。出典：国土交通省ウェブサイトの掲載表を街模様が加工 |
| 6日3時間 | [東京都環境局](https://www.kankyo1.metro.tokyo.lg.jp/archive/assessment/information/projects_list/ja_list.html)・[横浜市](https://www.city.yokohama.lg.jp/kurashi/machizukuri-kankyo/kankyohozen/hozentorikumi/assessment/shinaijigyou/) | 環境影響評価の出典別の案件番号。東京は手続状況、横浜は対応する目次の資料・手続リンクも取得 |
| 6日3時間 | [大阪市](https://www.city.osaka.lg.jp/kankyo/page/0000011055.html)・[大阪府](https://www.pref.osaka.lg.jp/o120070/kankyohozen/assess/jigyou.html) | 環境影響評価の区分と番号。同一事業が府と市に掲載される場合も両方の出典を保存 |
| 6日3時間 | [名古屋市](https://www.city.nagoya.jp/shisei/keikaku/1008387/1008424/1008434/1008528/index.html) | 手続中・手続終了の両一覧に同じ整理番号を使用 |
| 6日3時間 | [愛知県・環境アセス事業一覧](https://www.pref.aichi.jp/site/assessment/jigyo-list.html) | 県掲載の法・条例対象事業。配慮書・方法書・準備書・評価書と廃止公表を含む |

GitHub Actions は3時間ごとの13分に対象を判定します。各出典には別々の枠を割り当てます。21時間は前回より時計で3時間早く、6日3時間は3時間遅くなる周期です。たとえば金曜09:13に照会した長周期の出典は、次が木曜12:13、その次が水曜15:13です。実際の開始時刻はランナーの混雑で前後します。鉄道計画・大型店届出の4出典も同じ仕組みで6日3時間ごとに確認します。

成功した照会は変更が0件でも出典別に記録します。対象外のときは発表元へのアクセスはありません。収集ジョブが失敗しても他の出典は進み、前回の成功記録が残っていれば次の3時間枠で再試行します。初回や成功記録のキャッシュが失効した場合は、21時間のうち出典ごとに割り当てた枠で再開します。

手動実行は出典IDを指定して即時確認できます。空欄で開発計画の10出典が対象です。「定期実行と同じ条件」を選ぶと14出典のうちその時点で対象になるものだけを確認します。鉄道・大型店の4出典をまとめて即時確認する場合は従来どおり「Collect official project history」を使います。

## 初回と変更の見分け方

JSONは出典内で安定したIDを使い、都市圏を横断する同一案件の判定は行いません。掲載した案件・告知数を足し合わせても、実際の開発件数にはなりません。出典が撤回や中止を明示するまでは、掲載範囲から外れた記録をそのまま保ちます。

- `baselineObservedAt` は一覧の初回観測。各行の `firstObservedAt` がこれと異なれば後から発見した記録です。資料に載る受付日・公示日・予定日とは区別します。
- `listed` はその時点の収集範囲への掲載状況を示します。審議会の直近4回から外れた議案も過去記録が残ります。
- `trackUrl` があると個別ページも再確認します。一覧は毎回全範囲を比較し、明細は1回・1出典12件までとし、新規と順番に再訪する枠を設けます。明細の `factsObservedAt` はその内容を初めて確認した時刻です。一覧に表示された手続の終了も記録します。
- 直接確認できるPDFは1回・1出典6件まで、1件64 MiBまで読み、同じURLの中身が変わった場合もSHA-256で区別します。発表元がETagやLast-Modifiedを返す場合は、次回から条件付きリクエストを使い、304なら本文を再ダウンロードしません。資料へのリンクがさらに別のHTML目次を経由する場合は、そのリンクの観測までとなるものがあります。通信失敗や容量超過では最後に取得した値を維持し、ジョブログに対象を記録します。確認の合間に起きて元へ戻った変更は拾えない場合があります。
- 大阪市が作成した過去の縦覧期間・件名の表2種は原本も [data/raw/development-discovery](../data/raw/development-discovery) にSHA-256単位で保管します。出典は大阪市「地区計画等原案及び都市計画案の縦覧」。各版の元URLと利用条件を観測JSONに記録します。添付図面・事業者提供資料はリンクと確認できた事実、対象PDFのハッシュを残します。[大阪市の掲載データの利用条件](https://www.city.osaka.lg.jp/main/site_policy/0000000160.html)

## 愛知県の接続を確認する

[県の事業一覧](https://www.pref.aichi.jp/site/assessment/jigyo-list.html)では、調査環境からの通常のGETで自己リダイレクトや403が観測されました。同じURLを改めて取得すると、収集用クライアントと標準クライアントの両方がHTTP 200で「事業一覧」を返し、5表・43行を読めました。拒否の原因は特定できていません。12月11日のGitHub Actionsでは、診断ジョブで県一覧が403となった一方、同じ実行の収集ジョブは一覧43件を取得しました。県も6日3時間周期の対象に含めます。名古屋市の一覧は別ホストで取得します。手動実行の `aichi-access` ジョブでは、GitHubホストランナーから県の一覧・県のアセス入口・名古屋市を照会し、HTTPSの同一ホストへのリダイレクト、最終ステータス、期待するページタイトルの有無を出力します。検索結果やエラーページから県の案件を生成することはありません。

## 実行

Python 3.12、lxml、pdftotextを使います。対象の一覧は `python3 scripts/collect_development_discovery.py --list-sources all` で確認できます。

```sh
python3 scripts/collect_development_discovery.py --source osaka-city-planning-inspections
```

作業用に保存する場合は `--history-dir` と `--originals-dir` で観測・原本のディレクトリを別々に指定できます。
