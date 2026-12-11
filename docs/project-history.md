# 鉄道計画と大型店の新設届出の変化を記録する

[観測履歴](../data/published/project-history) は、いつの時点で、どの発表元がどの開業目標・進捗資料・大型店の新設届出を公表していたかを記録する。市況をあとで振り返るときに、当時判断材料にできた情報を参照できる。最初の観測は2026年12月11日。事業者の開業決定日や発表日を推定して過去分を埋めることはしない。

| 出典 | 今回から追うもの | 初回の観測 |
|---|---|---|
| [大阪府公式・なにわ筋線](https://www.pref.osaka.lg.jp/o130080/toshikotsu/naniwasuzisen/index.html) | 「なにわ筋線の概要」に明記された開業目標 | 2031年春（2030年度末）。府のページ表示の更新日は2024年11月1日 |
| [江東区公式・地下鉄8号線（有楽町線）の延伸](https://www.city.koto.lg.jp/397101/kurashi/kotsu/kokyo/53247.html) | 豊洲～住吉の事業について「整備概要」に明記された開業目標 | 2030年代半ば。区のページ表示の更新日は2026年11月27日 |
| [東京メトロ・有楽町線延伸の工事進捗](https://www.tokyometro-newline.jp/yurakucho/progress.html) | 路線別の一覧に載っている進捗資料の対象月とPDFのURL | 2025年12月時点、2026年4月時点の2資料。本文の工事内容や同じURLでのPDF内部の改稿は収集対象外 |
| [大阪府公式・令和8年度の大型店新設届出](https://www.pref.osaka.lg.jp/o110060/shogyoshien/daikibokouritenpo/08-5-1.html) | 府所管の第5条第1項の届出。店名・市町村・届出日・審査状況・届出概要URL | 初回4件。例として松源寝屋川店は2026年10月16日届出、審査中 |

記録には自治体コード、出典名と公式URL、観測日時（UTC）、ページ表示の更新日（判明した場合）、取得したHTMLのSHA-256、観測値を含む。開業目標にある「年度末」「半ば」などの精度を保ち、予定と実績を区別する。市や区のコードは事業に関係する地域を探すための手がかりで、全域が同じ影響を受けるという意味は持たない。

保存先は `data/published/project-history/<出典ID>/<観測日時>.json`。比較対象は開業目標、掲載資料一覧または届出表の項目で、更新日の書き換えやサイト装飾だけの変更は記録を増やさない。変更があれば新しいファイルを追加する。一度変わって前の値に戻った場合も、新たに観測した事実として残る。通信失敗、項目の欠落や未対応の書式ではその回をエラーにし、手元の前回記録を維持する。観測の間に起きて元に戻った変更は検出できない。

大阪府の大型店は、[公式の年度別一覧](https://www.pref.osaka.lg.jp/o110060/shogyoshien/daikibokouritenpo/index.html#todokedejoukyou)のうち令和8年度の【大阪府】が対象。大阪市・堺市や権限移譲市町の別表を含まない。届出は予定・行政手続きであり、開店実績は事業者等の別資料で確認する。新年度版は表の形式を検証して別の出典IDで追加する。[権限移譲の範囲](https://www.pref.osaka.lg.jp/o110060/shogyoshien/daikibokouritenpo/daiten-kengenijou.html)

## 取得と公開

```sh
python3 scripts/collect_project_history.py --source osaka-naniwasuji
python3 scripts/collect_project_history.py --source tokyo-yurakucho
python3 scripts/collect_project_history.py --source tokyo-yurakucho-progress
python3 scripts/collect_project_history.py --source osaka-retail-new-fy2026
```

[定期収集](../.github/workflows/check-data-updates.yml) は3時間ごとの13分に、鉄道・大型店の4出典を含む開発計画14出典の最終成功時刻を確認します。前回の成功から6日13時間以上たった出典を照会します。[Collect official project history](../.github/workflows/collect-project-history.yml) を手動実行すると鉄道・大型店の4出典をすぐに確認できます。前回のPRが未マージの場合もレビューブランチ上の観測を含めて比較し、変更があれば出典別のPRに追記します。検証・採用後に `main` に入ります。[初回・再試行の扱い](development-discovery.md)

公開するのは公表事実と出典の所在。自治体ページの全文、工事写真、図面、進捗PDFは格納しない。[大阪府のサイト利用条件](https://www.pref.osaka.lg.jp/o070050/koho/information/use.html#a1) · [江東区公式サイトの利用条件](https://www.city.koto.lg.jp/011501/8787.html) · [東京メトロのサイト利用条件](https://www.tokyometro.jp/terms/index.html)

## 市況と合わせて見る

[指定流通機構の月次成約統計](../data/published/reins-monthly)には、2026年10・11月の既存マンションと既存戸建について、全国と10広域の成約報告件数・平均成約価格・前年同月比を収録した。東京は首都圏、大阪は近畿圏に含まれる。これらは地域の市況を理解するための参考値で、個々の路線が価格を変えたと判断する根拠にはならない。

**出典：公益財団法人不動産流通推進センター「指定流通機構の物件動向」**。指標ごとに対象と単位を記録し、原表PDFは発行元のものを参照する。月次の過去版を取得できるため、今回追加した週次の観測からは独立させた。公式PDFを取得して次のコマンドで取り込める（Popplerの `pdftotext` を使用）。[資料・引用転載条件](https://www.retpc.jp/chosa/reins/#katsuyo)

```sh
python3 scripts/import_reins_monthly.py 2026-11 /path/to/bukken2611.pdf
```
