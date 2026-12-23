## 国土数値情報の地価データ（全国版）

出典は国土交通省「国土数値情報」です。街模様が利用した全国版ZIPを、配布時の内容を変えず、ファイル名のみSHA-256に変更して保存しています。表示名は基準年、資料名、元ファイル名の順です。末尾の `|r2` などは街模様での保存順を示します。

| 資料と基準日 | [旧約款「商用可」](https://nlftp.mlit.go.jp/ksj/other/agreement_02.html) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | 年別の公式URL・取得記録・SHA-256 |
| --- | --- | --- | --- |
| [地価公示 L01](https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-L01-2026.html)・1月1日 | 2007〜2018年 | 2019〜2026年 | [地価公示の目録](https://github.com/BootGeekun/urban-ledger/blob/main/data/archive/L01.json) |
| [都道府県地価調査 L02](https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-L02-2026.html)・7月1日 | 2017年 | 2018〜2026年 | [都道府県地価調査の目録](https://github.com/BootGeekun/urban-ledger/blob/main/data/archive/L02.json) |

各年の掲載表と[国土交通省の利用条件](https://nlftp.mlit.go.jp/ksj/other/agreement.html)をご確認ください。権利は原著作者等に帰属します。第三者が権利を持つ部分は個別の条件に従ってください。旧約款の対象を再利用するときは、出典と加工の有無、加工した場合は加工者を表示し、適用される条件・制約を最終利用者まで伝えてください。CC BY 4.0の対象を利用するときは、出典、ライセンスへのリンク、改変の有無などの表示を維持してください。

原典の時点や精度により、位置の誤差、古い情報、欠落があり得ます。旧約款では住所に基づく代表点で概ね数百m、時点で1〜5年程度のずれを例示しています。ナビゲーション、公共測量や証明など高い精度を求める用途には適しません。目的に合うかを原典と照合して判断してください。国土交通省および原典提供者は、利用に起因する損害について責任を負いません。

## 収録版について

- 2026年11月30日の[修正情報](https://nlftp.mlit.go.jp/ksj_error.html)は見出しが都道府県地価調査で、掲載ファイル名はL01です。L02の2026年全国版は2026年12月24日（日本時間）に公式配布ファイルとの一致を確認しました。この告知との対応は未確認です。
- L02の初回取得日は未記録です。目録には公式配布ファイルと再照合した日時を記録しています。目録の `publisherNotice` は系列と全国版名が一致した直近の告知日です。個々のZIPへの反映は未確認です。
- 街模様の集計に使う版は各資料の原本目録で確認できます。[L01の過去年](https://github.com/BootGeekun/urban-ledger/blob/main/data/raw/land-prices/historical/manifest.json)・[L01の近年](https://github.com/BootGeekun/urban-ledger/blob/main/data/raw/land-prices/manifest.json)・[L02の各年](https://github.com/BootGeekun/urban-ledger/blob/main/data/raw/prefecture-land-price-survey/history-manifest.json)
