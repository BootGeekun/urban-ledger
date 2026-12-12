# 都市圏の開発計画を発見して履歴を残す

[Check public data sources](../.github/workflows/check-data-updates.yml) は開発計画と鉄道・大型店を含む14出典を定期確認します。開発計画では、公式一覧で新しい番号や告知を見つけると追跡対象へ加えます。初回は2026年12月11日時点の一覧を基準とし、初回掲載分とその後に初めて観測した案件を区別できます。出典ごとに差分をPRに残し、採用した履歴を [project-history](../data/published/project-history) で公開します。

| 発表元 | 一覧の範囲・識別方法 |
|---|---|
| [東京都都市計画審議会](https://www.toshiseibi.metro.tokyo.lg.jp/basic/singikai/aramashi) | 直近4回の議案を開催回と議案番号で識別。議案の「決定」は提案の区分。告示による決定とは別の段階 |
| [大阪市の縦覧](https://www.city.osaka.lg.jp/toshikeikaku/page/0000444122.html) | 原案・案の現行欄と過去の縦覧PDF2種。種類、開始日、正規化した件名で照合 |
| [名古屋市の都市計画案の縦覧等](https://www.city.nagoya.jp/jigyou/toshikeikaku/1034629/1025953/index.html) | 現行と過去の告知、リンクされた素案。掲載形態が変わると別の告知IDが付く場合がある |
| [国土交通省の認定民間都市再生事業計画](https://www.mlit.go.jp/toshi/crd_machi_tk_000016.html) | 全国の制度対象。認定番号、名称・愛称、地域、認定日・変更日。出典：国土交通省ウェブサイトの掲載表を街模様が加工 |
| [東京都環境局](https://www.kankyo1.metro.tokyo.lg.jp/archive/assessment/information/projects_list/ja_list.html)・[横浜市](https://www.city.yokohama.lg.jp/kurashi/machizukuri-kankyo/kankyohozen/hozentorikumi/assessment/shinaijigyou/) | 環境影響評価の出典別の案件番号。東京は手続状況、横浜は対応する目次の資料・手続リンクも取得 |
| [大阪市](https://www.city.osaka.lg.jp/kankyo/page/0000011055.html)・[大阪府](https://www.pref.osaka.lg.jp/o120070/kankyohozen/assess/jigyou.html) | 環境影響評価の区分と番号。同一事業が府と市に掲載される場合も両方の出典を保存 |
| [名古屋市](https://www.city.nagoya.jp/shisei/keikaku/1008387/1008424/1008434/1008528/index.html) | 手続中・手続終了の両一覧に同じ整理番号を使用 |
| [愛知県・環境アセス事業一覧](https://www.pref.aichi.jp/site/assessment/jigyo-list.html) | 県掲載の法・条例対象事業。配慮書・方法書・準備書・評価書と廃止公表を含む |

[共通の定刻処理](update-timing.md#定期照会と再試行)は通常と予備の両方で、前回の収集成功から157時間（6日13時間）以上たった出典を選びます。出典のロックを取ってからもう一度確認し、待っている間に別の収集が成功した出典にはアクセスしません。遅延や起動漏れで間隔が延びる場合があります。短期間で掲載が終了する告知は、確認の間に見逃すことがあります。

変更が0件でも成功時刻を記録し、手動収集の成功も次回の起点にします。対象外の出典にはアクセスしません。定期収集に失敗した出典は次の通常または予備起動で再判定します。初回やGitHub側のキャッシュ失効で記録がない出典は、7枠に2出典ずつ割り当てます。初回の組が両方失敗しても同じ枠の予備起動で別の組を追加しません。その枠の2出典がすでに記録済みなら、直近の未確認の組を1組だけ繰り上げます。たとえば6:13の枠が抜け、9:13の組がすでに確認済みなら、9:13に6:13の組を確認できます。

共通ワークフローで `development-projects` を選ぶと、開発計画だけを定期実行と同じ条件で確認できます。すぐに照会する場合は、[開発計画の手動収集](../.github/workflows/collect-development-discovery.yml) で出典IDを指定します。空欄なら開発計画の10出典が対象です。鉄道・大型店の4出典は [Collect official project history](../.github/workflows/collect-project-history.yml) から即時確認できます。

## 収集結果の読み方

実行概要と手元の標準エラー出力に、出典ごとに一覧、明細、リンク先PDF、保存対象の原本の件数を出します。一覧は複数のページを含めて1回の必須確認として数えます。リンク先PDFは現在掲載中の案件について、その時点で判明した直接リンクの重複を除いた数です。未訪問の明細にしかないリンクは母数に入りません。

- `Targeted` は対象、`Selected` は今回の選択、`Succeeded` は成功、`Failed` は失敗、`Unselected` は今回の枠外です。確認できなかった対象数には「—」を表示します。
- 検証済みのPDFへのHTTP 304は変更なしの成功です。本文が同一でETagなどだけが変わった場合は `HTTP validators only` と表示します。PDFの初回照合や差し替えは根拠資料の変更で、工事の進捗を意味しません。
- 任意の明細・PDFの個別失敗は `partial` として表示します。ほかの取得・保存が成功すれば、次の通常周期で再び対象になり得ます。直ちに全件を取り直す処理はありません。一覧や保存必須の大阪市原本の失敗は収集失敗です。
- 前回との比較には、採用済みとレビュー中を合わせた最新の記録を使います。観測の成功後にもPR提出が失敗することがあるため、最終的な成否はジョブ結果を確認します。

## 初回と変更の見分け方

JSONは出典内で安定したIDを使い、都市圏を横断する同一案件の判定は行いません。掲載した案件・告知数を足し合わせても、実際の開発件数にはなりません。出典が撤回や中止を明示するまでは、掲載範囲から外れた記録をそのまま保ちます。

- `baselineObservedAt` は一覧の初回観測。各行の `firstObservedAt` がこれと異なれば後から発見した記録です。資料に載る受付日・公示日・予定日とは区別します。
- `listed` はその時点の収集範囲への掲載状況を示します。審議会の直近4回から外れた議案も過去記録が残ります。
- `trackUrl` があると個別ページも再確認します。一覧は毎回全範囲を比較し、明細は1回・1出典12件までとし、新規と順番に再訪する枠を設けます。明細の `factsObservedAt` はその内容を初めて確認した時刻です。一覧に表示された手続の終了も記録します。
- 直接確認できるPDFは1回・1出典6件まで、1件64 MiBまで読み、同じURLの中身が変わった場合もSHA-256で区別します。発表元がETagやLast-Modifiedを返す場合は、次回から条件付きリクエストを使い、304なら本文を再ダウンロードしません。資料へのリンクがさらに別のHTML目次を経由する場合は、そのリンクの観測までとなるものがあります。通信失敗や容量超過では最後に取得した値を維持し、ジョブログに対象を記録します。確認の合間に起きて元へ戻った変更は拾えない場合があります。
- 大阪市が作成した過去の縦覧期間・件名の表2種は原本も [data/raw/development-discovery](../data/raw/development-discovery) にSHA-256単位で保管します。出典は大阪市「地区計画等原案及び都市計画案の縦覧」。各版の元URLと利用条件を観測JSONに記録します。添付図面・事業者提供資料はリンクと確認できた事実、対象PDFのハッシュを残します。[大阪市の掲載データの利用条件](https://www.city.osaka.lg.jp/main/site_policy/0000000160.html)

## 愛知県の接続を確認する

[県の事業一覧](https://www.pref.aichi.jp/site/assessment/jigyo-list.html)では、調査環境からの通常のGETで自己リダイレクトや403が観測されました。同じURLを改めて取得すると、収集用クライアントと標準クライアントの両方がHTTP 200で「事業一覧」を返し、5表・43行を読めました。拒否の原因は特定できていません。12月11日のGitHub Actionsでは、診断ジョブで県一覧が403となった一方、同じ実行の収集ジョブは一覧43件を取得しました。県も14出典共通の経過時間で確認します。名古屋市の一覧は別ホストで取得します。手動実行の `aichi-access` ジョブでは、GitHubホストランナーから県の一覧・県のアセス入口・名古屋市を照会し、HTTPSの同一ホストへのリダイレクト、最終ステータス、期待するページタイトルの有無を出力します。検索結果やエラーページから県の案件を生成することはありません。

## 実行

Python 3.12、lxml、pdftotextを使います。対象の一覧は `python3 scripts/collect_development_discovery.py --list-sources all` で確認できます。

```sh
python3 scripts/collect_development_discovery.py --source osaka-city-planning-inspections
```

作業用に保存する場合は `--history-dir` と `--originals-dir` で観測・原本のディレクトリを別々に指定できます。
