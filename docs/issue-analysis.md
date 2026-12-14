# 収集障害の一次切り分け

[Analyze collection issues](../.github/workflows/analyze-issues.yml) は、人が最初に確認する工程と手順を提案します。分析用ジョブは収集や再試行、Issueの編集、PRの作成・採用を行いません。提案を実行する前に、元の失敗ジョブと照合してください。

## 自動起動の条件

通常の障害監視と定期点検が新しい障害Issueを作成し、GitHubから作成成功（HTTP 201）を受けた場合にだけ番号を出力します。既存Issueへの追記、復旧、過去の起票処理の再生、手動の判定確認は対象外です。通常収集の待機や障害判定のしきい値は変えません。

1. 起票用のロックを解放後、[起動専用ジョブ](../.github/workflows/dispatch-issue-analysis.yml)が `main` に `workflow_dispatch` を送信します。`GITHUB_TOKEN` が作ったIssueの `issues.opened` による起動には依存しません。ジョブは番号だけを受け取り、リポジトリをチェックアウトしません。
2. 分析側でGitHub ActionsのボットID、実行履歴、作成から24時間未満の未解決Issue、実際の失敗ジョブを照合します。新規分で履歴を読み取れない場合は推論しません。過去試験用の補足観測や代替記録は使いません。監視対象の照会、予約受付、PR提出用トークン発行の失敗では、照合済みジョブの該当ステップ内にある特定のエラーだけを固定の分類や終了コードに変換します。ログが読めない場合は、確認できた実行情報だけを使います。
3. 分析は直列に処理します。実行番号を予約として使い、同じIssueの自動分析は1回まで。手動の過去試験を含め、起動日ごとに日本時間で最大3件です。先行する失敗・キャンセル・スキップも保守的に枠に含めます。送信直前にも予約日を照合し、23時59分50秒以降と日をまたいだ予約はスキップします。
4. 実行一覧への反映が遅れた場合は、2秒おきに最大5回、GitHubの履歴だけを読み直します。確認できない場合は送信しません。当日の履歴や実行名を削除・変更しないでください。

上限超過時や起動APIの応答が不明な場合は、障害Issueを残し、翌日への自動繰り越しや再送は行いません。起動元の `analyze-new` の警告と、Actionsの `Issue analysis / incident / 番号` を確認します。暗号化された成果物のない成功実行はスキップの可能性があります。分析の成否にかかわらず、収集の再試行と障害の復旧判定は独立して進みます。

## 手動で試す

所有者が Actions → Analyze collection issues → Run workflow から `main` を選びます。Repository variable `ISSUE_ANALYSIS_PAUSED=true` で新規の分析を止められます。実行中のジョブは必要に応じて別途停止します。

| operation | issue_number | 動作 |
|---|---|---|
| `connect` | `0` | GitHub OIDCとOpenAIの短期トークン交換まで。推論もレポート生成もしない |
| `history` | `105` / `88` / `76` のいずれか | 過去の1件を分析。実行のたびにAPI利用量が発生する |

起動経路だけを試すには、所有者が **Dispatch collection issue analysis** を `main` で手動実行します。後続の `Issue analysis / probe / 0` がボットとして起動し、実行履歴を照合します。Issue作成・OpenAIへの接続・推論・利用枠の消費はありません。分析側の `incident` と `probe` は内部呼び出し専用です。

過去3件は路線価図の照会、予約の受付、PR提出の事例です。通常の障害検出項目に当時の記録から確認できた観測事実を加えています。過去の判定理由はそのまま残します。過去試験だけはActionsの保存期限や参照制限などで実行記録を読めない場合に固定の記録を使用し、結果の根拠に明示します。記録同士が矛盾する場合は停止します。過去試験の再現性は将来の新規障害の正答率を保証しません。

## 権限と送信範囲

- リポジトリ変数は `OPENAI_WIF_AUDIENCE`（`https://api.openai.com/v1`）、`OPENAI_IDENTITY_PROVIDER_ID`、`OPENAI_ISSUE_ANALYSIS_SERVICE_ACCOUNT_ID`。長期APIキーは使用しません。OpenAI側でこのリポジトリの `main` 上の `analyze-issues.yml` に限定し、Responses APIへの書き込みだけを許可します。
- GitHub Actionsのボットが作成した障害Issueを対象に、識別子、出典、工程、失敗した実行とジョブの関係を確認します。本文やコメント、ログの原文、トークン、個人の入力は推論に渡しません。[送信項目の生成](../scripts/issue_analysis_evidence.py)で許可した分類・時刻・状態などに絞ります。
- `gpt-6.2-sol` を使い、1実行につき最大1回、入力の事実部分は3,000バイトまで、出力は推論分を含め1,600トークンまで。ツール呼び出しはありません。`store: false` を指定します。APIの不正利用監視等に関する保持条件は別途適用されます。応答が不明な場合にも再送しません。Actionsの `Re-run` は分析をスキップします。
- 公開ログには処理の状態とトークン数を表示します。クレジット残高や課金の有無はOpenAI側の利用明細で確認してください。

## 結果の確認

ダウンロード対象は実行ごとの `issue-analysis-<run_id>`。公開リポジトリのため、平文をActionsに保存せず、[受取用公開証明書](../scripts/issue-analysis-recipient.crt)で暗号化した `issue-analysis.der` だけを14日間保存します。GitHubに秘密鍵を登録しません。復号は鍵を保管している非公開環境で行います。

```sh
umask 077
gh run download "$RUN_ID" -R BootGeekun/urban-ledger -n "issue-analysis-$RUN_ID" -D "$PRIVATE_DIR"
openssl cms -decrypt -binary -inform DER -in "$PRIVATE_DIR/issue-analysis.der" \
  -inkey "$RECIPIENT_KEY" -out "$PRIVATE_DIR/analysis.json"
```

復号に失敗した場合、出力は使用しません。公開鍵の変更は今後のレポートにのみ有効です。環境を廃棄する前に、必要なレポートと対応する秘密鍵を安全に保管してください。秘密鍵を失うと過去の暗号文は復号できません。
