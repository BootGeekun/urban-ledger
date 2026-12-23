# 原本の保管先

[分類表](../data/archive/groups.json) は、原本を置く場所を調査・用途別に決めます。同じ調査の別年・別表は一つにまとめ、複数の公表元を一緒に参照する少量の資料は用途ごとにまとめます。収集の対象、巡回間隔、失敗時の再試行、審査と利用条件は各資料ごとに管理します。

| 保管先 | 今回までに移した資料 | 初回の添付数 | 出典・利用条件 |
| --- | --- | ---: | --- |
| [`raw-land-price-surveys`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-land-price-surveys) | 地価公示・都道府県地価調査 | 30 | [条件](land-sources.md) |
| [`raw-census`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-census) | 国勢調査 | 97 | [条件](table-sources/raw-census.md) |
| [`raw-housing-survey`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-housing-survey) | 住宅・土地統計調査 | 197 | [条件](table-sources/raw-housing-survey.md) |
| [`raw-population`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-population) | 人口・移動・将来推計 | 40 | [条件](table-sources/raw-population.md) |
| [`raw-family`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-family) | 子育て・教育（保育実績・計画、学校基本調査） | 112 | [条件](table-sources/raw-family.md) |
| [`raw-property-tax`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-property-tax) | 固定資産の評価・税収 | 53 | [条件](table-sources/raw-property-tax.md) |
| [`raw-housing-market`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-housing-market) | 不動産取引・価格・着工（取引・販売量・着工のみ移行） | 46 | [条件](table-sources/raw-housing-market.md) |
| [`raw-urban-planning`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-urban-planning) | 都市計画・縦覧一覧（再開発事業・地区計画のみ移行） | 4 | [条件](table-sources/raw-urban-planning.md) |
| [`raw-economic-census`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-economic-census) | 経済センサス | 3 | [条件](table-sources/raw-economic-census.md) |

地価の全国ZIP30本と統計表552件を9つのReleaseにまとめました。日々の閲覧や更新確認で必要な目録・公開データは引き続きGitで取得できます。過去のGit履歴には当時の原本も残っています。軽量な取得には `git clone --depth 1 --no-tags https://github.com/BootGeekun/urban-ledger.git` を使えます。

分類表の路線価・標準宅地と駅別乗降客数は保管先の候補です。配布条件と復元方法を確認した時点で、最初の添付とともにReleaseを作ります。加工表、抜粋、観測記録は別途判断します。

各保管用タグの参照先は、READMEだけを含む最初のコミット `816ea0de0b3b8f08933eec7a9d9db72d0e438e7f` です。タグとそのコミットを固定し、同じReleaseに添付を追加します。GitHubが自動生成する「Source code」には原本が含まれません。原本の選択は現在のブランチか、再現したい時点のコミットの台帳に従います。

[GitHubの制限](https://docs.github.com/ja/repositories/releasing-projects-on-github/about-releases)は1 Releaseあたり1,000添付、各ファイル2 GiB未満です。保存済み、予約済み、次に追加する新規と訂正版の実体数を合算します。800件を目安に分割を検討し、上限を超える場合は新しい分の保管先を決めます。古い添付、ID、タグを維持します。

mainの定期・手動検証では、実際の添付数、保管バイト数、出典・利用条件の一致、台帳外の添付を実行サマリーに表示します。手元では `python3 -B scripts/archive_status.py` で確認できます。台帳外の添付にはPR審査中の版も含まれます。添付は自動削除しません。

## 地価の全国ZIP

[出典と年度別の利用条件](land-sources.md)を確認してください。[L01](../data/archive/L01.json) と [L02](../data/archive/L02.json) の台帳で、基準日、公式URL、原本のSHA-256とサイズ、年別の条件を追跡します。移行した30本の `publisherNotice` はファイル名に対応する告知の参照日です。以後の告知は原本目録の `official_revision`（L01）、`correctionNotice`（L02）で管理し、台帳には独立に再取得・照合した日と時刻を残します。告知の存在だけで価格の変更を断定しません。

全国ZIPの実ファイル名は `SHA-256の小文字64桁.zip` です。表示名は `2023/地価公示/L01-23_GML.zip`、同じファイルの2版目は `2023/地価公示/L01-23_GML.zip|r2` の形です。ラベルは人が探すためのものです。復元時は各系列の採用目録にあるSHA-256で台帳を引き、リポジトリID、タグの参照先、Release ID、添付ID、サイズとSHA-256を照合します。

### 地価で使う分だけ取り出す

普段の地域別JSON・解説の閲覧と定期照会に原本の復元は不要です。Python 3.12とGitを使い、リポジトリ直下で実行します。`--output` と `--install` の両方を省くと、対象と取得元・転送予定量だけを確認できます。

```sh
# 地価公示1年分を作業ツリーの元の場所に復元
python3 -B scripts/land_restore.py --series L01 --year 2023 --install

# 都道府県地価調査の全年分を復元
python3 -B scripts/land_restore.py --series L02 --install

# 公開先だけを使い、全採用版を新しいディレクトリに復元
python3 -B scripts/land_restore.py --all --via-release --output ../verified-land

# 過去の版を個別に調べる。集計には取り込まない
python3 -B scripts/land_restore.py --series L01 --year 2023 --revision 1 --via-release --output ../land-2023-r1
```

- `--install` は検証済みのZIPを `data/raw/` 以下に置きます。Gitはこれらを無視します。既存ファイルと異なる場合は上書きせず停止します。更新後に旧版が残っていたら作業ツリーの外に退避し、該当年を復元してください。
- `--cache DIR` では手元の原本、`DIR/<SHA-256>.zip`、Releaseの順に探します。`--offline` を加えると不足時に停止します。公開APIの読み取り制限に達した場合は、既存の読み取り用 `GH_TOKEN` がある環境のみ `--github-token` を指定できます。認証情報はダウンロード先の別ホストに送りません。
- CIはPRの再生成対象と単体テストで使う版を選びます。導入時点で単体テストは11本です。通常のデータPRではmainの検証済みキャッシュを利用し、復元のたびに実体を再検査します。定期・手動の全件検証は公開先から直接復元し、成功後にテスト用の版だけをキャッシュします。
- 初回移行の30本は旧コミット `4731502b7f05586175bfc0530301986b77846047` でも保管しています。その履歴を手元に持つ場合のみ次のコマンドで取り出せます。後から追加した版は、その版の保管記録と一致する入力が必要です。

```sh
python3 -B scripts/land_restore.py --all --from-git 4731502b7f05586175bfc0530301986b77846047 --output ../land-before
```

### 地価の更新時の流れ

1. `check` は公表元の新着・正誤情報や条件付きHEADを調べます。地価公示では目録と台帳が一致する年度を保管済みと判断します。変更なしなら確認時刻のみが進みます。
2. `prepare` は必要な版を復元し、候補を読み取り専用の環境で検証・再集計します。原本ZIP、旧版のコピー、添付IDは候補パッチに含めません。
3. `review` は提出元のmainとパッチの許可範囲を検査します。公開権限を渡す前に、国土交通省の配布ページで当該年の利用条件と全国版のURLを再確認し、同じZIPを公式の固定URLから独立に再取得します。全候補でサイズとSHA-256が一致した場合だけ保管に進みます。
4. 既存の提出権限を使い、確認済みの内容だけを同じReleaseへ追記します。両系列の提出ジョブを直列化します。添付を読み戻した後で台帳にIDを入れ、審査用PRを作成します。**この時点で添付は公開されます。街模様の集計が切り替わるのは、検証を通ったPRがmainにマージされた時です。** [出典表示](land-sources.md)を変えるときはRelease本文も合わせます。
5. 調査の基準日、保存順、取得日時は別々に記録します。同じ内容なら保存版を増やしません。ZIPが変わっても集計値が変わるとは限りません。PRでは元の数値や地点構成の差も確認してください。

## Excel・CSVの復元と更新

22系列の統計表を[分類表](../data/archive/groups.json)に従って8つのReleaseに分けています。[系列別の台帳](../data/archive/tables) と [保管先ごとの出典・利用条件](table-sources) を照合します。集計に使う原本は `data/raw/` の各目録で選び、台帳の添付ID・サイズ・SHA-256と照合します。保存順で最後の版が審査中のこともあります。

- 対象年または対象月、資料、表の組み合わせごとに保存順を管理します。同じ名前の国勢調査の表も、調査項目が異なれば別々に照合します。
- 保管ファイルのSHA-256と拡張子を実ファイル名にします。台帳の `name` は配布時の名前が分かればその名前、分からない場合は従来の保管名や表番号です。`originalName` で区別できます。
- `retrieved` は記録のある取得日または取得日時です。空欄は不明を示します。`notice` は原本目録にある公表・更新・訂正の日付と、日付の種類を示す項目名です。
- 地方財政状況調査のCSVと住宅着工統計のExcelの一部は、すでにgzipまたはXZで保存されています。再圧縮を避け、保管時のバイト列と展開後の原表をそれぞれサイズとSHA-256で照合します。原本を開くときはマクロの実行や外部リンクの更新を無効にしてください。
- 不動産価格指数（住宅）の旧版と現行版は対象外です。一部に[3都府県の不動産鑑定士協会と共同で整備した系列](https://www.mlit.go.jp/common/001083951.pdf#page=4)があります。第三者のデータが入るブック全体の再配布について確認が必要です。PDFと駅別乗降客数のZIPも今回の対象外です。

### 目的に合わせて取り出す

```sh
# まずダウンロードせずに、ファイルの一覧、取得元、転送予定量を確認
python3 -B scripts/table_restore.py --source housing-rent

# 大阪府の町丁・字別人口と世帯数（2025年）のCSVだけを取得。添付IDは各台帳の assetId
python3 -B scripts/table_restore.py --asset-id 930264719 --via-release --output ../osaka-census

# 月額家賃の再集計に使う表だけを元のパスに復元
python3 -B scripts/table_restore.py --source housing-rent --install

# 一つのReleaseを独立した空の作業場所に展開（出力ディレクトリは新規作成）
python3 -B scripts/table_restore.py --group raw-census --output ../census-tables

# 両方の単体テスト用原本を取得
python3 -B scripts/land_restore.py --tests --install
python3 -B scripts/table_restore.py --tests --install

# キャッシュやローカル原本を使わず、Excel・CSVの全添付を再取得して照合
python3 -B scripts/table_restore.py --all --via-release --output ../verified-tables

# 初回の移行前コミットがローカルにある場合に、同じ統計表をGitから復元
python3 -B scripts/table_restore.py --all --from-git e79bf4707bc40f03b1e3623f1fba202d223c7525 --output ../tables-before
```

`--install` は入力全体を検証した後、存在しないファイルだけを配置します。既存の内容が異なる場合は退避してからやり直してください。未採用の保存記録は `--output` の `archive-only/` 以下で確認します。過去版を再集計するときはその時点の加工コードと目録も使います。旧Gitからの復元は、指定コミットと台帳の全対象が一致する場合に限ります。

`--source` ではほかの調査から参照する原表も含めます。`--group` は指定した保管先の表だけを選びます。都道府県地価調査の現行版には地価ZIPと住民基本台帳が必要なため、[READMEの再生成手順](../README.md)では両方を取得します。

検証用のキャッシュは `--cache DIR` で読み取り、元のパス、保管名で引くキャッシュ、公開Releaseの順で探します。`--offline` は不足時に停止します。PRで追加された添付の照合はキャッシュを使いません。PRでは検証対象とテスト用の表を復元します。定期・手動の検証では全件を公開先から再取得し、成功したmainの実行だけがテスト用キャッシュを保存します。公開ダウンロードには認証情報を送りません。

### 新しい表と訂正版の扱い

1. 収集の間隔、前回の成功日時、再試行は各出典のままです。原本の保管先を変えたことで収集対象や頻度は増えません。
2. 定期更新の対象が変わったら、必要な原表を復元して公開データの候補を作ります。目録に出典、版、サイズ、SHA-256を記録します。統計表の一時パッチには照合用に原本を含め、Gitに提出する前に原本を取り除きます。
3. 候補と公式の配布先、出典、利用条件を照合します。公式サイトから独立に再取得した表が一致した場合に限り、提出工程で添付します。同じ内容は再利用します。掲載情報だけの変更では新しい添付を作りません。
4. 添付を読み戻し、確認したIDと版を台帳に記録してPRを提出します。**添付はPRの前に公開されます。集計や解説が参照する版は、PRがmainに採用されたときに切り替わります。**

統計表22系列のうち11系列は既存の更新処理と連携しています。9系列は共通の定期起動、町丁・字別人口は[週次の独立した起動](../.github/workflows/check-census-small-areas.yml)を使います。保育の利用実績・計画は[定期取得の承認待ち](family-services.md)を維持しています。残りの11系列は目録と原表を別途審査してから採用します。

## 中断・訂正への対応

| 状況 | 対応 |
| --- | --- |
| 送信結果が不明 | 一覧を取り直します。同じ添付が検証できれば再利用。不明なままなら停止し、次回は再照合から始めます。 |
| AをBに更新した後、配布元がAへ戻った | 過去のSHA-256への復帰を保留します。AとBを残し、告知と元ファイルの内容を調べてから、どちらを採用するか決めます。Aの添付を複製しません。 |
| Bの審査中に配布元の版が変わった | 既存PRを自動で置き換えず、実行サマリーのリンクから確認します。マージ直前にも公表元を再確認してください。 |
| Bを添付後にPRが作成できなかった | 同じ候補を再試行します。別の版と同年の表示名が競合する場合は手動確認になります。Bを採用しない場合も、検証した添付ID・出典・取得記録を台帳に追記するPRで保存順を確定し、採用目録は維持します。その後のCは次の番号を使えます。 |
| 配布条件の変更、添付欠落、破損 | 既存の採用データを維持します。公表元の条件、タグ、添付IDと実体を確認してください。保留解除後は対象を手動照会します。既存添付の削除・上書き、タグ移動はしません。 |

初回移行時の障害で旧構成に戻す場合は、元の目録・加工コード・出力の揃った移行前コミットを別の作業場所で検証します。必要に応じて切替コミットを取り消すPRで戻します。新規採用分がある場合は新しい版を失わないよう、先にその保管記録と復元を確認します。履歴の書き換えは不要です。
