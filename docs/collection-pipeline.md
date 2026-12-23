# 定期起動から採用まで

収集障害の一次切り分けは[障害Issueの分析](issue-analysis.md)を参照してください。分析結果は収集や採用の判定には使いません。

たとえば家賃と地価の確認日が重なると、GitHub Actionsの実行一覧には **Check public data sources** が1件表示されます。詳細を開くと、家賃と地価のジョブをそれぞれ追えます。両方に更新があれば、家賃用と地価用のPRを別々に作ります。

```text
check-data-updates.yml  復旧・待機・収集は同じ定義の別々の実行
├─ control  復旧時の生存確認と自動予約の照合
├─ clock    タイマー満了後に advance から新しい収集を起動
├─ tick     収集対象を確定し、最長13分待つ
│  ├─ update-source.yml (retail-rent)   → 照会 → 取り込み → 家賃のPR
│  ├─ update-source.yml (land-prices)   → 照会 → 取り込み → 地価のPR
│  └─ collect-development-discovery.yml → 対象ごとの観測と履歴PR
├─ advance  収集後の成功記録から次のタイマーを予約
└─ audit    定刻起動時に自動予約の障害報告漏れを照合

check-census-small-areas.yml  週次・手動
└─ update-source.yml (census-small-areas)

各PR → verify-public-data.yml → Verify public data → 採用判定（既定は手動） → main
```

開発計画にも収集とPR提出の間で[ジョブの分離](../.github/workflows/collect-project-source.yml)を設けています。対象ごとのロックは両ジョブを通じて維持します。確認の成功は差分がないときか、必要なPR提出が成功したときに記録します。権限と採用条件は[通常更新の判定](data-admission.md)にまとめています。

## 何を共通にするか

| 責務 | 担当 | 判断の例 |
|---|---|---|
| いつ実行するか | [定期起動](../.github/workflows/check-data-updates.yml) と [統計の判定](../scripts/statistics_schedule.py) | [資料別の確認間隔](continuous-area-research.md)と公表期、前回の成功時刻を照合。失敗した対象は独立して再試行する |
| 何を取りに行くか | [統計の出典定義](../scripts/source_registry.py) と [共通コマンド](../scripts/source_pipeline.py) | 出典IDから照会と取り込みのプログラムを選ぶ。公表版や表の読み取りは各プログラムが担当 |
| どこまで進めるか | [統計の共通ワークフロー](../.github/workflows/update-source.yml) | 変更なしで終了、レビュー中の版を維持、原本から再生成、または検証失敗で保留 |
| 掲載内容が変化したか | [開発計画などの収集](../.github/workflows/collect-development-discovery.yml) | 一覧・明細・PDFの確認状況と案件の変化を区別。各収集対象の前回成功から157時間以上で確認する |
| 何を一緒に検証するか | [公開前の検証](../scripts/verify_public_data.py) | 地価と駅の片方が変わったら両方から作る周辺地価も検証 |
| どこまで採用されたか | [状態確認](../scripts/collection_status.py) | 取得済みの `origin/main` と統計の出典別PR・開発計画の収集対象別PRを照合。街模様の配信状況は別途確認 |

統計は出典ごとに共通ワークフローを呼び、各出典内で照会、取り込み、PR提出の順に進みます。照会権限とPRの書き込み権限を分けています。開発計画は掲載中の事実を記録するため、専用の収集と検証を使います。どちらの並列処理も `fail-fast: false` です。一部の失敗は全体の実行結果に残り、他のジョブは継続します。

GitHub Releasesに置く[統計表](../scripts/table_sources.py)は、照会で更新候補が見つかり、取り込みが必要なときに復元します。たとえば学校基本調査なら `python3 -B scripts/table_restore.py --prepare family-schools --install` を `source_pipeline.py prepare` の前に実行します。Actionsから手動実行するときもワークフローが復元します。提出時に新しい表を照会結果と突き合わせ、Releaseに追加したファイルを読み直してから、原本のIDとハッシュを[台帳](../data/archive/tables/)に追記します。原本を含む一時パッチはそのままコミットしません。

## 開発計画の出典と収集対象

開発計画などは[出典と収集対象](development-discovery.md)を区別します。東京都の例では、環境影響評価と都市計画審議会を `metro.tokyo.lg.jp` の1出典にまとめます。二つの収集対象は独立して動き、環境影響評価だけが失敗すれば、その対象だけを再試行します。一つの対象から複数の案件や観測記録を得ることもあります。

- [出典の定義](../scripts/project_sources.py)にドメイン、提供元名、収集対象ID、初回の実行枠を登録します。収集の起点URLを定義と照合します。ドメインの集約で各処理がアクセスできるホストやパスは広がりません。
- Actionsの実行概要では、今回の予定を出典別にまとめ、各ジョブの観測結果にドメインと収集対象IDを表示します。実行の排他制御、成功時刻、障害の判定、履歴、PRは収集対象別です。
- 従来の手動入力 `source`、保存済みJSONの `source`、コマンドの `--source` は引き続き収集対象IDです。次のコマンドは全対象の予定表をファイルに追記し、標準出力にはジョブ用のID一覧を返します。公表元への通信は発生しません。

```sh
python3 -B scripts/project_collection_schedule.py --mode force --family all --summary /tmp/urban-ledger-plan.md
```

## 二重実行と失敗時の扱い

1. 収集開始時に[親ジョブ](../scripts/collection_schedule.py)が既定ブランチのActionsキャッシュと[控え](update-timing.md#成功時刻と再試行記録の復元)を読み、13分以内に期限を迎える統計と開発計画を各64件まで選びます。統計は同じ配布元から2件まで選び、残りは次回以降に再判定します。
2. 出典ごとに最新の記録を選び、成功時刻から通常の期限を、再試行の記録から次に照会できる時刻を読みます。照会と原本取得の間で中断しても、後続工程の連続失敗を維持します。記録の欠落や同時刻の矛盾は子ジョブで再確認します。
3. 同じ収集対象の実行を直列化し、子ジョブで期限とアクセス保留を再確認します。キャッシュが失効しても控えがあれば元の成功時刻と再試行期限を使います。控えの取得に失敗した場合、キャッシュにも記録のない対象は次回の判定を待ちます。照会も取り込みも完了していない状態では成功時刻を進めません。
4. 統計・国勢調査・開発計画は[取得失敗時の再試行](update-timing.md#取得失敗時の再試行)を共有します。開発計画の初回は[分散枠](development-discovery.md)を維持します。必須の観測結果はPRの準備前に記録し、公開候補がある場合はPR提出にも成功してから通常周期へ戻します。任意の明細や添付だけが取れなかった場合の `partial` では、一覧全体をすぐに取り直しません。

詳しい時刻と手動実行の違いは[定期照会と再試行](update-timing.md#定期照会と再試行)にあります。

## 公開データを手元で確かめる

Python 3.12、Git、Node.js、`pdftotext` を使います。依存パッケージと[原本](raw-storage.md)を用意した後は、再生成とテストをオフラインで実行できます。

```sh
python3 -m pip install --require-hashes --only-binary=:all: -r requirements-housing-rent.txt -r requirements-development-discovery.txt
```

復元コマンドの `--install` を省くと、ダウンロードせずに件数と転送予定量（`Release bytes`）を確認できます。以下の例で `> /dev/null` を外すと、ファイルごとの取得元も表示します。

初回は[GitHubの認証なしのAPI利用上限](https://docs.github.com/ja/rest/using-the-rest-api/rate-limits-for-the-rest-api)を超える場合があります。読み取り用の `GH_TOKEN` を設定済みなら、両方の復元コマンドに `--github-token` を追加できます。認証なしで上限に達した場合は、利用枠が戻った後に失敗した復元コマンドから再開できます。

### 全件の再生成とテスト

移行時の原本を初めて全件取得すると、地価のZIP30本と統計表・駅ZIP・PDF582件で約697 MiBです。まず手元で必要な転送量を確認します。

```sh
python3 -B scripts/land_restore.py --all --include-tests > /dev/null
python3 -B scripts/table_restore.py --all --include-tests > /dev/null
```

単体テストだけなら、計画と復元の両方で `--all --include-tests` を `--tests` に替え、最後の `verify_public_data.py` は省きます。

```sh
python3 -B scripts/land_restore.py --all --include-tests --install
python3 -B scripts/table_restore.py --all --include-tests --install
python3 -B -m unittest discover -s tests
node --test tests/retail-rent.test.mjs
python3 -B scripts/verify_public_data.py
```

### コミット済みの差分に絞って再生成する

`--base origin/main` は手元に取得済みの `origin/main` と `HEAD` を比較します。変更をコミットし、`git status --porcelain` の出力が空の状態で使います。**差分が空、比較元が未取得、未コミットの変更がある場合は全件が対象です。** コード変更、未登録のパス、複数の独立した出典を含む場合も全件になります。

```sh
python3 -B scripts/verify_public_data.py --base origin/main --plan
python3 -B scripts/land_restore.py --base origin/main > /dev/null
python3 -B scripts/table_restore.py --base origin/main > /dev/null
```

`Scoped rebuild` と表示され、対象と転送量が意図どおりなら、同じ比較元と作業ツリーで次を実行します。`Full rebuild` の場合は表示された理由を確認してください。特定の資料だけなら[資料別の復元手順](raw-storage.md)を使えます。

```sh
python3 -B scripts/land_restore.py --base origin/main --install
python3 -B scripts/table_restore.py --base origin/main --install
python3 -B scripts/verify_public_data.py --base origin/main
```

PRではテスト用マージコミットの第一親と比較し、変更範囲を特定できた場合に関連する再生成だけを実行します。削除と移動の両側を含む全パスを使います。単体テストは常に実行します。PRでは既定ブランチの検証済みキャッシュを利用でき、台帳に追加された統計表はReleaseから直接取得して照合します。手動実行と毎週日曜の13:37（日本時間）には、Releaseから全件を取得して照合します。

- 駅と地価の共有成果物は、入力と同じPRで差し替えます。レビュー中に相手側が更新されていたら次の照会で同じ版でも作り直します。閉じて保留した版は維持します。
- 国勢調査は同一基準日の市区町村・区計を照合します。第7-1表は秘匿先と合算元の対応を検証します。
- 地区計画の比較版は現行の調査版に結び付いているか確認します。旧版の訂正日や当年だけの地区を含むと、現行の街模様の読み込み処理が受け取れません。値を削らず、読み込み側の対応を先に確認します。
- 開発計画では原本と履歴の整合を検証します。比較元のGitコミットがあれば、既存履歴の改変・削除と、過去にさかのぼる追加も検出します。

## 取得と承認待ちを分けて調べる

```sh
git fetch origin
python3 -B scripts/collection_status.py
```

結果の `projects.sources` に、開発計画の出典ごとの収集対象IDと未マージのPR数が入ります。各対象の採用版とPR候補は、従来どおり最上位の `sources` から収集対象IDで引けます。たとえば東京都の集計は `projects.sources["metro.tokyo.lg.jp"]`、環境影響評価の履歴情報は `sources["tokyo-eia"]` にあります。

GitHub CLIで開いているPRのメタデータを照会します。既に取得したGitHub REST APIのPR一覧があれば `--pulls-json ファイル名` を指定できます。レビュー候補のコミットが手元にない場合、`proposed` は `null` です。`age_days` はPR作成からの経過日数で、データの古さとは異なります。履歴の `latest_observation` は最後に差分が記録された日時です。確認に成功しても内容が変わらないと記録は増えません。

たとえば江東区の有楽町線延伸では、[区の記録](../data/published/project-history/tokyo-yurakucho/)にある「2030年代半ば」は開業目標です。[東京メトロの記録](../data/published/project-history/tokyo-yurakucho-progress/)にある2025年12月と2026年4月は資料の対象月で、両出典を最初に観測したのは2026年12月11日です。目標、資料の対象月、観測日の三つを分けると、古い資料を新しい進捗として表示せずに済みます。

## 統計の出典を追加するとき

1. 出典の利用条件と期間、訂正、単位、欠測を確認し、照会と取り込みを実装します。`source_registry.py` に登録し、照会用の部分チェックアウトに必要な原本目録を含めます。定期対象に加える場合は手動選択肢も更新します。
2. `source_update_pr.py` で変更してよいパス、読み込む他出典の入力、生成に使うスクリプトを別々に指定します。`verify_public_data.py` には再生成と検証の対象を登録します。出典定義だけでは書き込み権限を広げられません。
3. 単体テストで変更なし、新規、訂正、取得失敗、保留を確認します。共通の照会は `python3 -B scripts/source_pipeline.py check --source land-prices` の形式です。これは公表元にアクセスします。
