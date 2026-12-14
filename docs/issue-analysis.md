# 収集障害の一次切り分け

[Analyze collection issues](../.github/workflows/analyze-issues.yml) は、人が最初に確認する工程と手順を提案します。分析用ジョブは収集や再試行、Issueの編集、PRの作成・採用を行いません。提案を実行する前に、元の失敗ジョブと照合してください。

## 手動で試す

所有者が Actions → Analyze collection issues → Run workflow から `main` を選びます。Repository variable `ISSUE_ANALYSIS_PAUSED=true` で新規の分析を止められます。実行中のジョブは必要に応じて別途停止します。

| operation | issue_number | 動作 |
|---|---|---|
| `connect` | `0` | GitHub OIDCとOpenAIの短期トークン交換まで。推論もレポート生成もしない |
| `history` | `105` / `88` / `76` のいずれか | 過去の1件を分析。実行のたびにAPI利用量が発生する |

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
