# 地域別将来推計人口

国立社会保障・人口問題研究所（IPSS）が2023年12月22日に公表した「日本の地域別将来推計人口（令和５年推計）」を収録します。2020年は国勢調査を基にした実績、2025・2030・2035・2040・2045・2050年は推計です。各年の基準日は10月1日、単位は人です。2025年の値もこの版の推計です。個別の再開発の効果や、公表された年の間の人口はこの資料から求めません。[IPSS公表ページ](https://www.ipss.go.jp/pp-shicyoson/j/shicyoson23/t-page.asp)

## 地域と収録内容

全国表は2023年12月1日の行政区域で、47都道府県と1,903市区町村コードがあります。このうち政令指定都市20市の市全体は区と重複するため、IPSSの市区町村推計単位数は1,883です。政令市の値を都道府県の内訳に集計する際は、市全体か構成区のどちらかを使用します。東京23特別区はそれぞれ収録しています。

浜松市の新しい中央区 `22138`、浜名区 `22139`、天竜区 `22140` は、2024年1月1日の区再編後の区域を集計したIPSS参考表から収録します。旧7区には `retiredOn` を付けています。天竜区の区域は同じですが、コードは `22137` から `22140` に変更されました。浜松市全体のコード `22130` は引き継がれています。[浜松市の区再編](https://www.city.hamamatsu.shizuoka.jp/kikaku/kuseido/) [浜松市の自治体コード](https://www.city.hamamatsu.shizuoka.jp/ksh/imf/tkdk.html)

IPSSは福島県浜通りの13市町村を一体で推計しています。この集約値は `prefectures/07.json` の `combinedAreas.fukushima_hamadori` に入り、行政区域の `areas` からは参照できません。`current.json` の `missingAreas` に個別値がない13コードを記録しています。初回照合の都市解説対象986市区では、いわき市（`07204`）、相馬市（`07209`）、南相馬市（`07212`）がこの対象です。全国表と一致した980市区に浜松市の新3区を加え、983市区に個別系列がそろいました。[IPSS公表ページ「よくある質問」](https://www.ipss.go.jp/pp-shicyoson/j/shicyoson23/t-page.asp)

都道府県47と市区町村1,906の計1,953コードを47県ファイルで配信します。年次行には総人口、5歳刻みの階級別人口、および0〜14歳、15〜64歳、65歳以上、65〜74歳、75歳以上、20〜29歳の人口があります。20代人口は男女計の20〜24歳と25〜29歳の合計です。年齢構成比は、年齢区分の人口を同じ行の総人口で割って算出できます。

## 原本と利用条件

全国原本と浜松参考表は [原本目録](../data/raw/population-projections/2023/manifest.json) 記載のとおり保存します。目録には公式URL、ファイルのSHA-256、サイズ、UTC取得日時、サーバーが返したETagとLast-Modifiedを記録しています。公表日はIPSSの案内に基づきます。[全国の原本](https://www.ipss.go.jp/pp-shicyoson/j/shicyoson23/3kekka/suikei_kekka.xlsx) [浜松市3区の原本](https://www.ipss.go.jp/pp-shicyoson/j/shicyoson23/3kekka/sankou1.xlsx)

IPSSのサイト利用条件では、特記や権利表記のないコンテンツに公共データ利用規約1.0（PDL1.0）に準拠した条件が適用されます。PDL1.0は出典表示を条件に複製・公衆送信・商用利用を認め、第三者が権利を持つ部分はその条件に従います。今回の対象ページと原本2点では個別の再配布制限や第三者の権利表示を確認できませんでした。加工結果の利用時には、配信目録の `credit` と `sourceUrl` を使い、IPSSの資料を街模様が加工したことを表示します。[IPSSサイト利用条件](https://www.ipss.go.jp/site-ad/link/anlink.html) [公共データ利用規約1.0](https://www.digital.go.jp/resources/open_data/public_data_license_v1.0)

2026年12月17日（UTC）の確認時、IPSSの `robots.txt` と利用条件ページから参照される「著作権に関する研究所の取り組みについて」はHTTP 404でした。初回は2つの原本を手動採用しました。新しい推計や原本差し替えを採用する際は、公式ページの公表日、対象区域、利用条件、原本ハッシュと値の差分を確認します。[robots.txt](https://www.ipss.go.jp/robots.txt) [IPSSサイト利用条件](https://www.ipss.go.jp/site-ad/link/anlink.html)

## 読み取りと検証

[配信目録](../data/published/population-projections/current.json) の `prefectures` は2桁の都道府県コードをキーとし、県ファイルの相対パス、SHA-256、地域件数を持ちます。地域コードは先頭のゼロを含む5桁の文字列です。例として福岡市東区 `40131` は [福岡県のファイル](../data/published/population-projections/prefectures/40.json) の `areas["40131"]` にあります。地域情報には `geographyType`、`geographyDate`、`retiredOn`、使用原本 `source` があります。 `series["2020"].kind` は `census_base`、2025年以降は `projection` です。 `age5` の並び順は目録の `age5Bands` に対応します。

Pythonの読み取りでは `read_published_manifest` で目録の版を、`read_prefecture` または `read_area` で県ファイルのパス・SHA-256・地域コードを照合します。地域が未掲載のときに `read_area` は `None` を返します。目録の版は `version` を除いた目録の正規化JSONのSHA-256です。最大の県ファイルは北海道の約346 KB、47県ファイルの合計は約3.76 MBです。

```sh
# GitHub Releasesから全国表と浜松参考表を復元
python3 -B scripts/table_restore.py --source population-projections --install

# 公式原本から配信ファイルを一時ディレクトリに再生成
work=$(mktemp -d)
python3 -B scripts/publish_population_projections.py --output "$work/population-projections"

# 軽量照合。原本2点と全47県ファイルのハッシュ・地域を検証
python3 -B scripts/publish_population_projections.py --verify-published

# Excelを全件読み直し、配信内容をバイト単位で比較
python3 -B scripts/publish_population_projections.py --verify
IPSS_TEST_REBUILD=1 python3 -B -m unittest discover -s tests -p test_population_projections.py
```

[原本の復元](raw-storage.md)後の再生成・照合・テストはオフラインで実行できます。再集計では年・地域の欠落や重複、年齢階級の総数と原表再掲値、都道府県とその内訳、浜松市全体と新3区を照合します。作業環境での実測は軽量照合約0.2秒、全件再計算約3.5秒でした。
