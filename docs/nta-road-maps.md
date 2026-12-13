# 国税庁「財産評価基準書 路線価図」の出典履歴

大阪府堺市西区の図番号 40418 を対象とする。街模様が相続税路線価を掲載しているのは、鳳東町6丁の西区役所前交差点から北へ、府道28号大阪高石線との交差点に至る堺中央線（府道30号大阪和泉泉南線）の区間。2018～2026年分は取得済みの公式PDFから、年・公式URL・PDFのバイト数とSHA-256を記録した。 [国税庁 財産評価基準書](https://www.rosenka.nta.go.jp/index.htm) · [2026年分 図番号40418](https://www.rosenka.nta.go.jp/main_r08/osaka/osaka/prices/html/40418f.htm)

定期確認では国税庁トップの掲載年を読み、記録済みの最新年の図ページとPDFを取得する。新しい年が掲載された回は追加年分も確認する。図ページの年・図番号・堺市西区へのリンク・公式PDFリンクを確認してから、PDFをメモリ上でハッシュ化する。平常時の取得は計3件で、トップに出ていない年は取得を試みない。最新年から外れた年は定期巡回の対象外となるため、過年度の訂正は正誤表も確認する。 [国税庁 路線価図等の正誤表](https://www.nta.go.jp/taxes/shiraberu/senmonjoho/rosenka/seigohyo/seigo.htm)

新しい年や同じURLのPDF差し替えは、出典のメタデータを更新するデータPRの候補になる。PDFが差し替わるたびに同じ年の `revisions` の末尾に追記し、配列の先頭から1、2、3版と数える。PRの準備時は掲載年と図を取り直し、確認時に得た候補との一致を確かめる。一覧に出た新しい年の図が一時的に未公開の場合や、別年に記録済みのPDFとSHA-256が一致した場合は再試行する。図番号や公式リンクに食い違いがあれば人が確認する。

街模様の値を追加または訂正する前に、公式PDFと正誤表を開き、同一区間を指す矢印の両端、路線価の数値と借地権割合の記号を目視で照合する。背景地図には第三者の権利があるため、リポジトリの保存と公開は出典情報と照合用ハッシュに限る。 [路線価図の商用利用について](https://www.rosenka.nta.go.jp/copyright.htm) · [路線価図の説明](https://www.rosenka.nta.go.jp/docs/ref_prcf.htm)

`data/raw/nta-road-maps/manifest.json` から `current.json` をオフラインで再生成できる。公開版の `version` は原本マニフェストのSHA-256で、`through` は収録する最新年。

```sh
python3 scripts/publish_nta_road_maps.py --output /tmp/nta-road-maps
```
