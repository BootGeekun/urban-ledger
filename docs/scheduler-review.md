# 定期収集の導入判断と切り戻し

[PR #75](https://github.com/BootGeekun/urban-ledger/pull/75) のレビュー記録。2026年12月13日、日本時間。

**条件付きで採用する。** まず [6環境の設定](update-timing.md#導入前の確認)と既定ブランチに対するCIを確認し、運用切り替えを独立して判断する。確認時点で `scheduler-*` は0件。未登録のままマージすると従来の定刻照会が消え、新しい予約も開始できない。

## 何を確かめたか

| 確認方法 | 分かったこと | 判断できないこと |
|---|---|---|
| 既存の収集の定刻イベント [1](https://github.com/BootGeekun/urban-ledger/actions/runs/48460597403)・[2](https://github.com/BootGeekun/urban-ledger/actions/runs/48611375634)・[3](https://github.com/BootGeekun/urban-ledger/actions/runs/48751776535)・[4](https://github.com/BootGeekun/urban-ledger/actions/runs/48919630222) | 実行作成の間隔は15時間05分、15時間09分、17時間19分。3時間ごとの起動を前提にできない | GitHub内部の遅延原因や今後の発生率 |
| [実験の初回](https://github.com/BootGeekun/urban-ledger/actions/runs/48958609375)と[手動復旧](https://github.com/BootGeekun/urban-ledger/actions/runs/48989199381) | 初回の引き継ぎを意図的に省いた後、終了イベントからの復旧は観測できなかった。手動復旧で2回目が起動した | 定刻の自動復旧にかかる実時間 |
| [実験の2回目](https://github.com/BootGeekun/urban-ledger/actions/runs/48989212573) | 00時05分08秒に5分待機開始。ジョブ開始は予定の2秒後、ランナーの記録は3秒後。[3回目](https://github.com/BootGeekun/urban-ledger/actions/runs/48989766056)をボットが別の実行IDで起動した | 運用の最長793分の精度や、収集からPR作成までの連続稼働 |
| 実キャッシュに基づく30日分の模擬計算 | 75回の収集で22対象すべてを確認。対象0件は0回。統計の照会間隔は中央値13時間15分、最長16時間30分。初回の家賃だけ失敗させると、73分の待機後に家賃を再選択し、成功した他の統計7件を除外した | 実際のランナー待ち、キャッシュ失効、公表元の応答、GitHub障害の影響 |

模擬計算の起点は12月13日00時11分27秒。統計36件、開発計画14件のキャッシュ記録を読み、各収集を並列で2分、統計は照会開始時、開発計画は完了時に成功と仮定した。最初の候補は統計8件と開発計画2件。初版の71回とは開始時刻と履歴が異なる。**13時間と157時間は最短の確認間隔**で、期限から多少遅れても起動回数を抑える設計。6時間26分をわずかに超えると613分を選ぶため、切り上げだけで最大約3時間47分遅れる。

## 設計の評価

- **起動と収集の分担**　1つの入口で期限と引き継ぎを管理する。統計と[開発計画などの各収集対象](development-discovery.md)は従来どおり別々のロックと履歴を使う。初回の分散枠をまたぐ場合は親が最初に予定した起床時点の対象を選ぶ。待機は延長しない。国勢調査は週次のまま。[処理の全体図](collection-pipeline.md)
- **連鎖の根拠**　標準トークンでも [workflow_dispatch は後続起動の対象](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow#triggering-a-workflow-from-a-workflow)。[workflow_run の3段制限](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_run)と区別する。[起動API](https://docs.github.com/en/rest/actions/workflows?apiVersion=2026-03-10#create-a-workflow-dispatch-event)の応答IDを照合する。[Wait timer](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments#wait-timer) はランナーを消費しない。親の追加待機はランナー時間に入る。[通常のホスト型ジョブ上限6時間、実行全体35日](https://docs.github.com/en/actions/reference/limits)の範囲内で毎回新規起動する。
- **権限**　予約受付・引き継ぎだけに `actions: write`。待機ジョブの明示的な権限は空、親の対象選択は読み取り専用。環境は[参照](https://docs.github.com/en/rest/deployments/environments?apiVersion=2026-03-10#get-an-environment)のみ。障害照合だけに `issues: write`。PR用の鍵を渡すのは既存の2つの呼び出し経路に限定し、収集と提出のジョブを分ける。管理トークンは不要。
- **公開への影響**　従来のワークフロー名・ファイル名を保持。検証済みパッチの再利用は同一リポジトリ、既定ブランチ、同じ起点コミット・版などの条件付き。専用Appが提出したPRを必須CIと[通常更新の採用条件](data-admission.md)で判定する。予約成功は採用を意味しない。構造変更とこのPR自体は人が判断する。
- **複雑さと限界**　期限計算・予約照合・障害記録を別々のPythonモジュールに置き、待機用ブランチ、外部サービス、定期的なYAML書き換えは持たない。代わりにActions履歴とキャッシュに依存する。復旧と報告の照合範囲は直近48時間。検索が1,000件超、ページ欠損、API障害のときは予約の再発行を止める。実行履歴の手動削除やAPIの一時的な不整合を含む完全な一回性は保証できない。[キャッシュの既定の未使用期限は7日](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching#usage-limits-and-eviction-policy)で157時間との差は11時間。消失時は余分な照会や初回分散への復帰があり得る。

## 失敗時に起きること

| 条件 | 動作と対応 |
|---|---|
| 一部の収集失敗 | 他の対象を継続。終了後の記録を読み直す。期限の過ぎた失敗は最短73分後の候補。キャッシュ一覧の欠損は正常な空一覧として扱わず、統計は子で再判定し、開発計画は専用処理で再照合する。 |
| 予約の応答消失、キャンセル、引き継ぎ失敗 | 書き込みを即時再送しない。履歴反映待ちは読み取りだけ最大10回。次の復旧時に最新の有効な予約がなければ再開。古い実行の再実行は予約を進めない。 |
| タイマーが遅い | 2時間は待機側の暫定猶予。待機中なら実際の待機開始時刻を照合し、確認できなければ止める。満了済みの所有者は次の予約がなく早期終了でもなければ引き継げる。収集は2時間で打ち切らない。48時間に近い滞留は個別に調査する。 |
| 予約が途切れた | 復旧の予定は11時11分と22時22分。待機開始から793分＋2時間で失効し、次の定刻まで最大12時間49分待つ例では合計28時間02分。[定刻の遅延・欠落](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)でさらに延び得る。急ぐ場合は手動復旧する。 |
| 障害通知の欠落 | 復旧の定刻に独立したジョブがボットによる初回実行の失敗を再照合。通常の終了イベントと同じ排他制御・記録キーを使い、同じ実行回とジョブを二重記録しない。定刻自体が来ない停止はこの仕組みだけでは検出できない。 |

## 切り替えと切り戻し

1. 6環境の名前、設定分数、追加の承認ルールや秘密情報がないことを確認。CIが最新の `main` と統合した状態で通り、既存の収集処理が終了してから切り替える。
2. マージ後に `gh workflow run check-data-updates.yml --ref main -f source=all -F recover=true` を実行。新しい収集または待機を確認してから同じ操作をもう一度行い、後継が増えないことを確認する。
3. 収集 → 待機 → 次の収集の実行IDと時刻を照合する。最初の更新で専用AppのPR、必須CI、採用判定を追う。最初の1週間は統計・開発計画の最終成功、失敗の再試行、予約の重複、定刻の到着、待機超過を確認する。待機の遅れを測って2時間の猶予を再評価する。
4. 自動復旧の試験は予定に余裕があるときに待機だけをキャンセルし、次の定刻で後継が1本だけできることを確認する。欠落時は手動復旧する。二重起動や未設定環境への連続起動があれば停止する。
5. 停止はリポジトリ変数 `COLLECTION_SCHEDULER_PAUSED=true` を設定し、既存の自動予約・収集を確認してキャンセルする。待機中の実行が自動で消えるとは限らない。通常の手動照会と障害照合は別に動く。旧方式へ戻す場合は #75 のマージ差分を戻すPRでCIを通し、旧cronの復帰を確認する。必要なら `gh workflow run check-data-updates.yml --ref main -f source=all -F scheduled=true` で期限分だけ補完する。履歴と提出済みPRは維持する。

## Wait timer 実験の結果

2026年12月12日から13日にかけて、5分を10回、30分・60分・180分を各1回測定した。13回とも予定時刻を過ぎてからジョブが動き、ランナーが最初に時刻を記録したのは予定の2〜6秒後だった。下表は日本時間で、差にはランナーの割り当て時間を含む。

| 回 | 待機（分） | 待機開始 | 終了予定 | 時刻記録 | 差（秒） |
|---:|---:|---|---|---|---:|
| [1](https://github.com/BootGeekun/urban-ledger/actions/runs/48958609375) | 5 | 12/12 18:36:46 | 12/12 18:41:46 | 12/12 18:41:51 | +5 |
| [2](https://github.com/BootGeekun/urban-ledger/actions/runs/48989212573) | 5 | 12/13 00:05:08 | 12/13 00:10:08 | 12/13 00:10:11 | +3 |
| [3](https://github.com/BootGeekun/urban-ledger/actions/runs/48989766056) | 5 | 12/13 00:10:34 | 12/13 00:15:34 | 12/13 00:15:39 | +5 |
| [4](https://github.com/BootGeekun/urban-ledger/actions/runs/48990337898) | 5 | 12/13 00:16:07 | 12/13 00:21:07 | 12/13 00:21:10 | +3 |
| [5](https://github.com/BootGeekun/urban-ledger/actions/runs/48990904652) | 5 | 12/13 00:21:36 | 12/13 00:26:36 | 12/13 00:26:40 | +4 |
| [6](https://github.com/BootGeekun/urban-ledger/actions/runs/48991456271) | 5 | 12/13 00:27:02 | 12/13 00:32:02 | 12/13 00:32:05 | +3 |
| [7](https://github.com/BootGeekun/urban-ledger/actions/runs/48992000649) | 5 | 12/13 00:32:24 | 12/13 00:37:24 | 12/13 00:37:28 | +4 |
| [8](https://github.com/BootGeekun/urban-ledger/actions/runs/48992547137) | 5 | 12/13 00:37:46 | 12/13 00:42:46 | 12/13 00:42:50 | +4 |
| [9](https://github.com/BootGeekun/urban-ledger/actions/runs/48993093202) | 5 | 12/13 00:43:07 | 12/13 00:48:07 | 12/13 00:48:13 | +6 |
| [10](https://github.com/BootGeekun/urban-ledger/actions/runs/48993639907) | 5 | 12/13 00:48:37 | 12/13 00:53:37 | 12/13 00:53:41 | +4 |
| [11](https://github.com/BootGeekun/urban-ledger/actions/runs/48994179308) | 30 | 12/13 00:54:07 | 12/13 01:24:07 | 12/13 01:24:09 | +2 |
| [12](https://github.com/BootGeekun/urban-ledger/actions/runs/48997319581) | 60 | 12/13 01:24:44 | 12/13 02:24:44 | 12/13 02:24:50 | +6 |
| [13](https://github.com/BootGeekun/urban-ledger/actions/runs/49003598132) | 180 | 12/13 02:25:18 | 12/13 05:25:18 | 12/13 05:25:21 | +3 |

初回は引き継ぎを意図的に省き、[手動復旧](https://github.com/BootGeekun/urban-ledger/actions/runs/48989199381)で2回目を起動した。その後は自動で次の回を予約した。全4種類の実測がそろったため、当初予定した26回のうち[14回目](https://github.com/BootGeekun/urban-ledger/actions/runs/49022139508)を待機中にキャンセルし、試験を終了した。停止からの定刻復旧はこの実験では確認できていない。

本番では[133分の待機](https://github.com/BootGeekun/urban-ledger/actions/runs/48996875222)から[次の収集](https://github.com/BootGeekun/urban-ledger/actions/runs/49010701376)と[793分の予約](https://github.com/BootGeekun/urban-ledger/actions/runs/49010839521)まで自動で引き継いだ。運用用の6環境は引き続き使用する。

## 定刻起動の比較実験

定刻比較実験は12月14日15時13分以降の集計結果と3ランナーの停止を確認してから、報告用を含む `probe-202612-*.yml` を整理する。
