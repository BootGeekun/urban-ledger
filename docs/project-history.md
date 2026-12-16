# 鉄道計画と大型店の届出の変化を記録する

[観測履歴](../data/published/project-history) は、いつの時点で、どの発表元がどの開業目標・進捗資料・大型店の届出を公表していたかを記録する。出典は公式サイトを管理用ドメインで束ねた単位、収集対象は一覧・公式ページ等を取得する処理、案件は掲載された事業、観測記録はその案件について確認した時点の事実を指す。市況をあとで振り返るときに、当時判断材料にできた情報を参照できる。最初の観測は2026年12月11日。事業者の開業決定日や発表日を推定して過去分を埋めることはしない。

| 収集対象ID | 発表元・公式URL | 今回から追う案件・項目 | 初回の観測 |
|---|---|---|---|
| `osaka-naniwasuji` | [大阪府・なにわ筋線](https://www.pref.osaka.lg.jp/o130080/toshikotsu/naniwasuzisen/index.html) | 「なにわ筋線の概要」に明記された開業目標 | 2031年春（2030年度末）。府のページ表示の更新日は2024年11月1日 |
| `tokyo-yurakucho` | [江東区・地下鉄8号線（有楽町線）の延伸](https://www.city.koto.lg.jp/397101/kurashi/kotsu/kokyo/53247.html) | 豊洲～住吉の事業について「整備概要」に明記された開業目標 | 2030年代半ば。区のページ表示の更新日は2026年11月27日 |
| `tokyo-yurakucho-progress` | [東京メトロ・有楽町線延伸の工事進捗](https://www.tokyometro-newline.jp/yurakucho/progress.html) | 路線別の一覧に載っている進捗資料の対象月とPDFのURL | 2025年12月時点、2026年4月時点の2資料。本文の工事内容や同じURLでのPDF内部の改稿は収集対象外 |
| `osaka-retail-new-fy2026` | [大阪府・令和8年度の大型店新設届出](https://www.pref.osaka.lg.jp/o110060/shogyoshien/daikibokouritenpo/08-5-1.html) | 府所管の第5条第1項の届出。店名・市町村・届出日・審査状況・届出概要URL | 初回4件。例として松源寝屋川店は2026年10月16日届出、審査中 |
| `osaka-city-retail-inspections` | [大阪市・大規模小売店舗立地法 届出書縦覧一覧](https://www.city.osaka.lg.jp/keizaisenryaku/page/0000373985.html) | 市内の新設・変更等の届出番号、店舗名、行政区、根拠条項、届出日、縦覧期間。新設は届出上の予定日と店舗面積も記録 | 2026年12月11日現在の27件のうち新設届出は1件 |

記録には収集対象IDを `source`、発表元を `publisher`、公式ページを `url` として保存し、自治体コード、観測日時（UTC）、ページ表示の更新日（判明した場合）、取得したHTMLのSHA-256、観測値も含む。開業目標にある「年度末」「半ば」などの精度を保ち、予定と実績を区別する。市や区のコードは事業に関係する地域を探すための手がかりで、全域が同じ影響を受けるという意味は持たない。

保存先は `data/published/project-history/<収集対象ID>/<観測日時>.json`。比較対象は開業目標、掲載資料一覧または届出表の項目で、サイトの更新日時や装飾だけの変更は記録を増やさない。大阪市の縦覧一覧では、表の基準日も比較対象に含める。変更があれば新しいファイルを追加する。一度変わって前の値に戻った場合も、新たに観測した事実として残る。通信失敗、項目の欠落や未対応の書式では該当収集対象を失敗にし、手元の前回記録を維持する。観測の間に起きて元に戻った変更は検出できない。

大阪府の大型店は、[公式の年度別一覧](https://www.pref.osaka.lg.jp/o110060/shogyoshien/daikibokouritenpo/index.html#todokedejoukyou)のうち令和8年度の【大阪府】が対象。大阪市・堺市や権限移譲市町の別表を含まない。届出は予定・行政手続きであり、開店実績は事業者等の別資料で確認する。新年度版は表の形式を検証して大阪府の新しい収集対象IDで追加する。[権限移譲の範囲](https://www.pref.osaka.lg.jp/o110060/shogyoshien/daikibokouritenpo/daiten-kengenijou.html)

## 大阪市の縦覧一覧を読む

縦覧期間が終わると一覧から外れ得るので、一覧を確認できた時点の記録を残す。後日掲載される累計表だけでは、いつどの版で読めたかを再現できない。出典は大阪市「大規模小売店舗立地法 届出書縦覧一覧」。[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/deed.ja) が対象の添付ファイルに明記された場合に限り、街模様が項目を選んで加工する。[大阪市の利用条件](https://www.city.osaka.lg.jp/main/site_policy/0000000160.html)

- [初回の記録](../data/published/project-history/osaka-city-retail-inspections/2026-12-12T23-01-42Z.json) では27件中23件が第6条第1項の変更で、9件は同年12月18日に縦覧終了予定。第5条第1項の新設届出には既存店の増床などで規模要件を満たす場合もある。第6条第5項の届出からは閉店を断定できない。[大規模小売店舗立地法](https://laws.e-gov.go.jp/law/410AC0000000091)
- 一覧から消えたことは取下げや開店を意味しない。縦覧期限と届出上の予定日を区別し、同じ店の異なる届出を合算して新店舗数にしない。異なる届出区分で整理番号が同じ場合もある。
- `sourceUpdatedOn` は一覧の基準日、`observedAt` は取得日時。基準日の進んだ一覧は同じ内容でも再確認の記録として保存する。同じ版で同じ抽出結果なら追加せず、同じ基準日の訂正は残す。旧版への逆行、添付の利用条件変更、空の一覧、想定外の形式は自動採用しない。
- XLSXは読み取りのみに使い、URL・バイト数・SHA-256と選んだ事実を残す。届出者、代表者、連絡先や番地、原本は格納しない。候補作成時、公開用ブランチへの提出前、PRの検証時に項目を確認する。PRのブランチも公開されるため、店舗名の個人名や住所らしい表記は抽出時に検査する。ただし自動検査で判別できない表記もあり、市の新しい版は人が確認してマージする。
- 採用を見送る場合は、PRを閉じる際に未採用の内容とブランチの先端を確認する。未採用の同じ先端が残っている場合は次の版を追加せずに停止する。再審査する場合はPRを開き直し、破棄する場合は内容を確認したうえで該当ブランチを削除する。既に公開された情報の取り下げが必要な場合は、ブランチ削除に加えて公開履歴と成果物を確認する。

## 取得と公開

```sh
python3 scripts/collect_project_history.py --source osaka-naniwasuji
python3 scripts/collect_project_history.py --source tokyo-yurakucho
python3 scripts/collect_project_history.py --source tokyo-yurakucho-progress
python3 scripts/collect_project_history.py --source osaka-retail-new-fy2026
python3 scripts/collect_project_history.py --source osaka-city-retail-inspections
python3 scripts/project_history_index.py --output data/published/project-history-index
python3 scripts/verify_project_history.py
```

[定期収集](../.github/workflows/check-data-updates.yml) は起動時に、鉄道・大型店を含む[収集対象](development-discovery.md)ごとの最終成功時刻を確認します。前回の成功から6日13時間（157時間）以上たった対象を照会します。[Collect official project history](../.github/workflows/collect-project-history.yml) で `source` に `osaka-city-retail-inspections` を指定するとこの一覧だけをすぐに確認できます。空欄なら鉄道・大型店の5対象を確認します。前回のPRが未マージの場合もレビューブランチ上の観測を含めて比較し、変更があれば収集対象ごとのPRに追記します。通信障害時は[共通の再試行期限](update-timing.md#取得失敗時の再試行)を使います。検証・採用後に `main` に入ります。[初回・再試行の扱い](development-discovery.md)

公開するのは公表事実と出典の所在。自治体ページの全文、工事写真、図面、進捗PDFは格納しない。[大阪府のサイト利用条件](https://www.pref.osaka.lg.jp/o070050/koho/information/use.html#a1) · [江東区公式サイトの利用条件](https://www.city.koto.lg.jp/011501/8787.html) · [東京メトロのサイト利用条件](https://www.tokyometro.jp/terms/index.html)

## 市況と合わせて見る

[住宅市場の月次統計](housing-market.md)では、2018年1月以降の全国・47都道府県・広域の中古マンションと中古戸建ての成約を確認できる。各路線に関連する地域の登録件数や既存住宅販売量の動向も参照できる。これらは広い地域の参考値であり、個々の路線の開発による価格への影響は特定できない。

資料は統計の定期照会で確認し、開発計画の観測と独立して更新する。2026年10月以降の各号の広域要約は従来のファイル名で保持する。後続の号で訂正された値を追う場合は[地域別目録](../data/published/reins-monthly/current.json)を使う。

出典：公益財団法人不動産流通推進センター「指定流通機構の物件動向」。[資料・引用転載条件](https://www.retpc.jp/chosa/reins/#katsuyo)
