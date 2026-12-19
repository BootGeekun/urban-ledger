# 解説を作る処理の短期認証

新しい地域やモデルを追加するときも、同じ種類のデータに同じ権限でアクセスする処理は共通の認証を使います。現在の境界は障害診断、コード修復、解説作成の3つです。ファイルを扱う解説の権限を、外部の障害記録を読む処理やコードを修正する処理に渡さずに済みます。

## 接続だけを確認する

1. OpenAI 側で既存の GitHub OIDC プロバイダーを使い、解説用の短期認証を作成します。対象は `BootGeekun/urban-ledger`、`refs/heads/main`、`.github/workflows/development-drafts.yml` に限定します。長期キーの設定や既存サービスアカウントの権限追加は不要です。
2. 共通の `OPENAI_WIF_AUDIENCE` と `OPENAI_IDENTITY_PROVIDER_ID` を使い、解説用の ID だけを GitHub Actions 変数 `OPENAI_DEVELOPMENT_DRAFTS_SERVICE_ACCOUNT_ID` に登録します。
3. 所有者が main の **Development drafts** を `connect` で手動起動します。初回の試行だけを受け付けます。課金を伴う `pilot` は[非公開台帳の手順](development-drafts.md)から実行します。停止するときは `DEVELOPMENT_DRAFTS_PAUSED` を `true` にします。既に起動したジョブや API リクエストは別途確認します。

接続確認はトークン交換後に Batch と Files の一覧を各1件だけ読み、一覧の内容は出力しません。推論、ファイルの作成、公開は行いません。GET の成功から作成権限やモデルの利用可否までは確認できません。

実測に必要なのは Decisions、Responses、Files、Batch の各操作です。[Batch の付随権限](https://developers.openai.com/api/docs/guides/rbac#batch-permission-implications)にも注意します。403 の場合はエラーの対象とマッピングを照合し、管理権限や別用途の資格情報で代用しません。
