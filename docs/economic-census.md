# 経済センサスの事業所数と従業者数

2021年6月1日時点の全国、47都道府県、市区町村について、全産業と産業大分類の事業所数・従業者数を配信します。2023年6月27日公表の令和3年経済センサス‐活動調査を使用します。原本は公表後の更新も含めて人が確認し、通常のレビューを経て採用します。定期収集の対象には含めません。 [総務省統計局の公表ページ](https://www.stat.go.jp/data/e-census/2021/kekka/index.html)・[正誤情報](https://www.stat.go.jp/data/seigo/e-census/2021/index.html)

| 公開項目 | 原表 |
|---|---|
| `establishments`、`industries.*.establishments` | [第9-1A表](https://www.e-stat.go.jp/stat-search/files?stat_infid=000040067884)の全産業と大分類A–Sの事業所数 |
| `employees`、`industries.*.employees` | [第9-1B表](https://www.e-stat.go.jp/stat-search/files?stat_infid=000040067885)の全産業と大分類A–Sの従業者数（男女計） |
| `establishmentsIncludingUnknownBusiness` | [第1-1表](https://www.e-stat.go.jp/stat-search/files?stat_infid=000040067800)の経営組織総数「事業所数（事業内容等不詳を含む）」 |

第1-1表の事業所数・従業者数を照合用に使い、全1,966地域の全産業計を確認します。全国値は47都道府県の合計でも照合します。産業別の構成比は、第9-1A表と第9-1B表のそれぞれの全産業計を分母に使います。福岡市東区（40131）は全産業で9,490事業所・129,861人、卸売業・小売業は2,651事業所・29,304人です。事業内容等不詳を含む事業所数は10,914です。従業者は事業所の所在地に基づく集計です。 [全国結果の概要](https://www.stat.go.jp/data/e-census/2021/kekka/pdf/k_outline.pdf)・[利用上の注意](https://www.stat.go.jp/data/e-census/2021/kekka/pdf/k_riyou.pdf)

## ファイルの読み方

- [公開目録](../data/published/economic-census/current.json)には調査日、公表日、出典、産業・地域区分、全国の値、県別ファイル情報を収録しています。 `version` は `version` フィールドを除いた目録を正規JSON形式（キー順、空白なし、UTF-8、末尾LF）で符号化したSHA-256です。県別の目録に並ぶ `path`、`bytes`、`sha256` で取得したUTF-8のバイト列を照合できます。
- `prefectures/<都道府県2桁コード>.json` の `areas` を原表の5桁コードで引きます。調査時点の行政区を保持し、その後の再編によるコードや境界の変換はこのデータには含めていません。県・政令指定都市・東京都特別区部の計と、個別の市区町村・行政区は集計範囲が重なります。特別区部計（13100）は23特別区（13101〜13123）と境界未定地域（13199）を含みます。全産業の特別区部計は508,722事業所・8,493,109人、23区のみの合計は508,264事業所・8,480,484人です。特別区部計には原表の13100を使います。 [地域一覧](https://www.stat.go.jp/data/e-census/2021/kekka/zuhyou/area.xlsx)
- 公表された数値は非負整数、原表の空欄は `null` です。`X` は秘匿、`-` は該当数値なし等、`．．．` は未調査で、数値のゼロとは区別します。秘匿値の復元・補完は行いません。 [利用上の注意](https://www.stat.go.jp/data/e-census/2021/kekka/pdf/k_riyou.pdf)

## 原本と再生成

[e-Stat利用規約](https://www.e-stat.go.jp/terms-of-use)に基づき、出典と加工したことを明示します。 [原本目録](../data/raw/economic-census/2021/manifest.json)に、公式配布URL、取得時刻、バイト数とSHA-256を収録しています。[GitHub Releasesから原本3ファイルを復元](raw-storage.md)した後は、再生成と検証を通信なしで実行できます。Pythonの依存は他の収集処理と共通の `lxml` です。

```sh
python3 -B scripts/table_restore.py --source economic-census --install
work=$(mktemp -d)
python3 -B scripts/publish_economic_census.py --output "$work/economic-census"
python3 -B scripts/publish_economic_census.py --verify
python3 -B -m unittest discover -s tests -p test_economic_census.py
```
