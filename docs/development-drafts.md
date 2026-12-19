# 開発計画の読み解きと利用額の管理

街模様の読者が、どの場所を選ぶか、いつ切り替えるかを決める材料を試す。原典を確認した案件から非公開の原稿を作る。下書きは公開用の JSON、PR 本文、Actions のサマリーに載せない。

## どこで判断するか

- Python で国交省の認定一覧を基準版から再生する。現在の地域、変更・撤回、資料の版、確認期限を調べる。書式修正や月替わりだけでは同じ案件を再発注しない。
- 候補が調査枠を超えたとき、Luna の Decisions で生活者、事業者、逆の選択になる条件、抽象的な期待の4点を採点する。1件の呼び出しで4問を尋ねる。確率は事実の正しさや地価の予測確率を表さない。最初は Python の選び方と比べるだけで、採否や支出をモデルに委ねない。4枠ごとに1枠は上位以外から独立に抽出する。
- 資料の裏付けと具体的な問いがそろった案件だけを執筆に進める。通常は Sol で初稿、執筆、照合の3工程。深掘りは最初に Astra で別の読みを探し、最後に Sol で逆の選択も検査する。同じ時点で独立して進められる同一モデルの依頼をまとめる。Decisions は別料金。
- 検証に合格しても非公開の編集候補に留める。初稿と完成稿を並べ、実際に判断が変わるか、誰がいつ何を観察できるか、出典との対応を点検する。位置、単位、供用の有無、計画と実績を人が確認できるよう、元の事実とページを添える。数字の照合だけで意味までは保証できない。
- 月末の追加確認は合格済みの通常稿のうち、見落とした条件を調べる価値がある1件だけを指定する。Astra の反例と Sol の照合を記録する。公開稿の再作成は含めない。

## 予算

目標はプロジェクト合計で月20米ドル。プロバイダー側の50ドルは別の安全弁で、20ドルを使い切っても自動増額しない。時刻は UTC、金額は10億分の1ドル単位の整数で記録する。

| 用途 | 予約額（米ドル） |
| --- | ---: |
| Decisions 1案件 | 0.001024 |
| 通常1件 | 0.747520 |
| 深掘り1件の合計 | 2.037760 |
| 月末の非公開メモ1件 | 1.372160 |
| 初回試験の上限（選別3件、通常と深掘りが各1件） | 2.788352 |

開発計画の枠は、20ドルから下記の両方を引いた残り。プロジェクト全体の利用明細から計算した残りと、別のクレジット更新期間を使う場合の残りも上限とし、いちばん小さい額を使う。

1. 他用途の確定、未精算、重複しない予定の合計。少なくとも10ドルを残す。内訳の目安は地域解説5ドルと障害診断・修復など5ドル。
2. 開発計画の当月確定見積額と、月をまたぐものも含む未確定予約。

他のツールや端末が共通の台帳を利用しない限り、全プロジェクトの20ドルを技術的に強制できない。利用明細は別途照合する。速報に未精算分が含まれた場合は保守的に二重に差し引く場合がある。上限の外部設定はこのプログラムから変更しない。

月末の追加確認は最後の7日間、月末とクレジット更新まで共に56時間以上あるときに限る。優先案件の未予約予定額と、深掘り3件分の6.113280ドルの大きい方を温存する。最低7.485440ドルの空きが必要。予定が未確認、他の未精算あり、4日以上の滞留がある場合は追加しない。通常と深掘りは3段階の引き渡しを考え、新規着手に84時間を残す。期限をまたぐ新規の発注は次期に送る。

利用量はAPIの入出力トークン数とキャッシュ内訳から計算する。推論分は出力に含む。試験の単価は [料金表](https://developers.openai.com/api/docs/pricing) と [Decisions](https://developers.openai.com/api/docs/guides/decisions) に基づく。実行前は割引前かつ高いキャッシュ書き込み単価で予約する。[Batch](https://developers.openai.com/api/docs/guides/batch) の照合後のみ標準単価の半額を適用する。税・特典・組織固有の条件は含まない。請求確定額はプロバイダーで確認する。

## 手元の準備

信頼できる単一の Linux ホストで Python 3.12、OpenSSL 3、GitHub CLI を使う。公開用ディレクトリを避けて `~/.local/state/urban-ledger/development-drafts/` の台帳と受領用ファイルを保護する。新しい端末で残高を作り直さない。

```sh
export PYTHONPATH=scripts
python3 -B -m development_drafts plan
python3 -B -m development_drafts init
python3 -B -m development_drafts status
```

`plan` は見積もりだけで、接続・課金・台帳の初期化は行わない。`init` は最初の一度だけ。自動的に新しい空台帳で課金を再開する経路はない。

以下は架空の支出明細の例。作業ツリー外で当月の実績に置き換える。金額はすべて文字列にし、24時間以内の明細を使う。

```json
{
  "as_of": "2026-12-20T00:00:00Z",
  "project_usd": "1.50",
  "other_usd": "1.20",
  "other_pending_usd": "0",
  "other_planned_usd": "8.80",
  "priority_planned_usd": null
}
```

- `project_usd` は当月の全体、`other_usd` はそのうちこの台帳以外の累計。今後の必要額に確定額や予約済みの額を重ねない。速報が遅れた場合でも、この台帳で確定した費用を消さない。
- `priority_planned_usd` は未予約の優先予定。未確認なら null、未予約の予定がないと確認できたら `"0"`。
- 必要に応じて `renewal_at` と `credit_room_usd` を両方追加する。後者は他用途を差し引いた、当台帳の予約を引く前の利用可能額。設定後は同じ更新期間内でこの制約を外せない。

## GitHub の短期認証で試す

[接続確認](editorial-access.md) の専用認証を使う。所有者がクリーンな最新 main で、下記の順に起動する。定時実行や公開は行わない。

初めての試験では承認された3件を固定する。ローカルで `python3 -B -m development_drafts.pilot enroll` を1度だけ実行し、表示された証明書の SHA-256 だけを `data/reference/development-drafts/receipt.sha256` に登録してレビューを通す。署名と結果受け取りを兼ねる7日間の試験用証明書であり、OpenAI の権限は持たない。秘密鍵を Git に入れない。期限を過ぎたら新規の依頼を停止し、過去の台帳と鍵を保持して受領状況を確認する。

```sh
python3 -B -m development_drafts.pilot screen --statement "$STATEMENT"
python3 -B -m development_drafts.pilot receive
python3 -B -m development_drafts.pilot submit --statement "$STATEMENT"
python3 -B -m development_drafts.pilot receive
python3 -B -m development_drafts.pilot read
python3 -B -m development_drafts.pilot receive
python3 -B -m development_drafts status
python3 -B -m development_drafts export
```

- 最初の `screen` で全工程を予約して Decisions を実行する。`receive` は発行済みの依頼の結果だけを取り込む。完了前は同じ `receive` で待つ。受領票の保存は1日。
- `submit` で今回送れる工程だけを Batch にまとめる。`read` は既存ジョブの照会のみ。前の段階が完了したら `submit` と `read` を繰り返し、その都度 `receive` で結果を受け取る。GitHub の実行中に長時間待たない。
- `standard --statement "$STATEMENT"` は、同じ予算内で未着手の1案件を通常料金の Responses で試す任意の別経路。自動切替は禁止。Batch と同じ工程を二重に生成しない。`export` はまだ有効な根拠に対応する原稿と判定を非公開ディレクトリに出力する。
- この試験は登録済み3件まで。後続の調査枠を試算するには `python3 -B -m development_drafts plan --mode regular --seats 2 --deep 1` を使う。月末メモは `plan --mode audit --audit-id 番号` で候補を確認する。汎用のローカル実行は `start --mode regular --statement "$STATEMENT"`、精算は `poll`、次の段階は `advance --statement "$STATEMENT"`。ローカル実行には別途認可された環境変数が必要で、短期認証のトークンはランナーの外へ出さない。

## 安全に止める

GitHub 側は `DEVELOPMENT_DRAFTS_PAUSED=true` で新しい実行を停止する。受領票の消失や POST の応答不明では支払い枠を保持し、再送しない。証跡と請求を確認してから復旧する。期限切れ・キャンセルでも完了分が課金されうる。結果の順番には依存せず、親ジョブ、入力ファイル、依頼内容、各行の識別子を照合する。台帳を空にしての再試行はしない。

原典の差し替え、撤回、確認期限の経過で旧原稿は使用を止める。国交省の認定一覧で新しく見つかった事業の原典に当たり、`reviewed.json` の根拠、対象地域、資料のページと要約、問いを更新する。`approved.json` で対応する採用観測と案件別の照合値を同じレビューにかける。収集側で指紋を保持できない外部 PDF の最新性は別途確認する。
