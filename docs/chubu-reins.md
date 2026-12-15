# 中部レインズの成約・在庫価格

[定期収集](regional-reins.md)は2026年11月分までの成約・在庫の指標を採用した。原本確認のための個人用の収集コマンドは、公益社団法人中部圏不動産流通機構が「中部圏市場動向」に掲載する「成約・在庫価格推移」の最新版PDFを取得する。確認した2026年11月16日更新版には、2025年10月〜2026年10月の13か月分が載る。初回に `--history` を付けると、各県の掲載ページにある2019〜2021年、2022〜2024年、2025〜2027年のバックナンバー45本も取得する。2025〜2027年版で数値を確認できるのは2025年12月までで、最新版と合わせると2019年1月から2026年10月までつながる。 [中部圏市場動向](https://www.chubu-reins.or.jp/report)・[愛知県の掲載ページ](https://www.chubu-reins.or.jp/pref_report?key=aichi)・[愛知県中古マンションの2025〜2027年版](https://www.chubu-reins.or.jp/reinspdf/data/p1414_aichi1.pdf)

| 地域 | 中古マンション | 土地（住宅地） |
|---|---|---|
| 富山県 `16`、石川県 `17`、福井県 `18`、岐阜県 `21`、静岡県 `22`、三重県 `24` | 県全域 | 県全域 |
| 愛知県 | 県全域 `23` | 名古屋市 `23100` と名古屋市以外 `aichi-excluding-nagoya` |

収録するのは成約 `contract` と在庫 `inventory` の件数、平均価格（万円）、㎡単価（万円/㎡）。原表の公表桁を使う。バックナンバーで全列が空欄の月は収録せず、件数だけ載る場合は件数を保持し、欠けている価格や㎡単価を `null` とする。在庫の価格は売り物件の在庫価格で、新規登録時点の価格や成約価格とは別の系列。原表にある平均面積は列順の検証に使う。 [愛知県の中古マンション原表](https://www.chubu-reins.or.jp/reinspdf/data/pr_aichi1.pdf)・[名古屋市の住宅地原表](https://www.chubu-reins.or.jp/reinspdf/data/pr_aichi6.pdf)・[愛知県の名古屋市以外の住宅地原表](https://www.chubu-reins.or.jp/reinspdf/data/pr_aichi4.pdf)

## 個人用の保存

PDFから表を抽出するため、実行環境に Poppler の `pdftotext` が必要。保存先にはリポジトリ外の個人用ディレクトリを指定する。

```sh
# 初回に過去分も取得する
python3 scripts/collect_sale_market.py --source chubu --history --store /path/to/private/market

# 最新版を取得する
python3 scripts/collect_sale_market.py --source chubu --store /path/to/private/market
```

同じURLの原表が月ごとに入れ替わる。収集時のURLと原本のハッシュを記録し、後で確認するときはその版を使う。確認した中部レインズの掲載ページと原表では二次配布の明示的な許諾を確認できなかったため、原本を個人用の領域にとどめ、配信時は出典を明記した地域別の指標に絞る。 [中部圏市場動向](https://www.chubu-reins.or.jp/report)
