# 土地・中古マンションの売出価格を手元で追う

自分で入手したCSVのうち、取得元の利用条件で手元での保存・集計が許諾されたものを対象とする。CSV、SQLiteとその付属ファイル、要約CSVは、本人だけがアクセスできるGit作業ツリー外のディレクトリで管理する。公開・共有する集計や、取得元ごとの条件の確認は、この手順の適用範囲外。

売出価格を確認した日ごとに記録する。最初と最後の日は、取り込んだデータで価格を確認できた最古と最新の日を表す。値下げや値上げは、日付順に隣り合う観測の価格差から数える。実際の変更日、初回売出日、掲載終了日、成約の有無・日付・価格は推定しない。観測に含まれない日は未確認として扱う。

## 入力CSV

UTF-8（BOM付きも可）の7列を、この順序で用意する。元のCSVに他の列がある場合、取得元の許諾範囲で必要な7列だけに整形する。

| 列 | 値 |
|---|---|
| `source` | 取得元ごとに決めた識別子。先頭は半角英数字で、以降は半角英数字・ハイフン・アンダースコア。最大64文字 |
| `listing_id` | 同じ取得元で掲載ごとに一意かつ安定した識別子。形式は `source` と同じ。先頭のゼロと大文字・小文字を保持する |
| `property_type` | 土地は `land`、中古マンションは `existing_condominium` |
| `region_code` | 都道府県コード2桁（`01`〜`47`）、または[住民基本台帳の地域目録](../data/published/resident-registry/catalog.json)に収録された市区町村・区のコード5桁。例として `27` は大阪府、`27100` は大阪市、`27127` は大阪市北区 |
| `area_sqm` | 土地は土地面積、中古マンションは専有面積。単位は㎡。半角数字で、整数部8桁・小数部2桁までの正の値 |
| `observed_on` | 売出価格を確認した日。半角数字の `YYYY-MM-DD`。未来日は不可 |
| `asking_price_yen` | 売出価格の円換算値。桁区切りなしの正の整数で、最大15桁 |

番地・建物名・部屋番号・氏名・電話番号・メールアドレス・URLや自由記述は入力しない。識別子にも転記しない。識別子の検査は文字の形式に限るため、値が取得元や掲載だけを指していることは入力前に確認する。

`source` と `listing_id` の組が一つの掲載を示す。取得元をまたいだ同じ物件や再掲載を自動で突合しない。保存済みの掲載と種別・地域・面積が異なる行は、IDの使い回しや入力誤りの可能性があるため拒否する。これらの属性が同じままIDが使い回された場合は入力から判別できないため、取得元で一意性を確認できるIDを使う。

1ファイル内では同じ取得元・掲載ID・観測日の行は1件まで。すでに保存されている同日の同値はスキップする。CSV内の重複、属性または同日価格の不一致、不正な値がある場合は、ファイル全体の観測を取り込まない。過去日の追加も受け付け、要約は日付順で集計し直す。

## 実行例

リポジトリのルートからPython 3.10以降で実行する。以下は架空の取得元・掲載・価格の例。実データでは、許諾を確認済みのCSVを指定する。入出力ディレクトリは事前に用意する。

```sh
listing_dir=$(mktemp -d)
cat > "$listing_dir/observations.csv" <<'CSV'
source,listing_id,property_type,region_code,area_sqm,observed_on,asking_price_yen
demo-feed,demo-001,existing_condominium,27127,71.50,2025-01-03,38000000
demo-feed,demo-001,existing_condominium,27127,71.50,2025-01-16,36000000
demo-feed,demo-001,existing_condominium,27127,71.50,2025-02-01,36500000
demo-feed,demo-002,land,27,105,2025-01-16,18000000
CSV

python3 -B scripts/observe_listing_prices.py --db "$listing_dir/observations.sqlite3" \
  import --csv "$listing_dir/observations.csv"

python3 -B scripts/observe_listing_prices.py --db "$listing_dir/observations.sqlite3" \
  report --output "$listing_dir/summary.csv"
```

次の観測を取り込むときは、同じSQLiteと、その観測を収録したCSVのパスを指定する。要約CSVは新しいファイル名で作成する。ツールは新しいSQLiteと要約CSVを本人専用の権限で作る。Git作業ツリー内の指定と、そこを指すシンボリックリンクは拒否する。

## 要約の読み方

| 列 | 意味 |
|---|---|
| `first_observed_on` / `first_price_yen` | 最初の観測日とその売出価格 |
| `last_observed_on` / `latest_price_yen` | 最後に価格を確認した日とその売出価格 |
| `previous_price_yen` / `latest_change_yen` | 最終観測の直前の観測価格と、直前から最終への差。観測が1回なら空欄。同額なら差は0円 |
| `first_to_latest_change_yen` / `first_to_latest_change_pct` | 最初に確認した価格から直近までの差額と変化率（％）。観測が1回なら空欄 |
| `latest_change_pct` | 直前の観測に対する変化率（％）。観測が1回なら空欄。率は小数第1位まで |
| `decrease_count` / `total_decrease_yen` | 隣り合う観測間で値下げを確認した回数と、値下げ幅を正の額として合計した円額 |
| `increase_count` / `total_increase_yen` | 隣り合う観測間で値上げを確認した回数と、値上げ幅の合計円額 |
| `observation_count` | 価格を確認できた日の数 |
| `elapsed_days` | 初回観測日から最終観測日までの暦日差。初回と最終が同日なら0日 |

例の `demo-001` は観測3日、経過29日、値下げ1回・200万円、値上げ1回・50万円。直前価格は3,600万円、最終価格は3,650万円。

個々の差分を確認するときは、同じSQLiteの `observations` テーブルを手元のSQLiteクライアントで読み取る。下のクエリは掲載ごとに観測日順の価格を並べ、各観測の直前価格と差を返す。

```sql
WITH history AS (
  SELECT source, listing_id, observed_on, asking_price_yen,
         LAG(asking_price_yen) OVER (
           PARTITION BY source, listing_id ORDER BY observed_on
         ) AS previous_price_yen
  FROM observations
)
SELECT *, asking_price_yen - previous_price_yen AS change_yen
FROM history
ORDER BY source, listing_id, observed_on;
```
