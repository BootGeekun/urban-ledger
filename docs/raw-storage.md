# 原本の保管先

公開データの閲覧や定期照会に原本の復元は不要です。再集計するときは、[地価のZIP](#地価で使う分だけ取り出す)、[統計表・駅ZIP・PDF](#目的に合わせて取り出す)から必要な例を選んでください。[全件の再生成とテスト、コミット済みの差分の検証](collection-pipeline.md#公開データを手元で確かめる)では、復元前に件数と転送量を確認できます。

Python 3.12とGitを使い、リポジトリ直下で実行します。復元コマンドは `--output` と `--install` を両方省くと、ダウンロードせずに対象と取得元・転送予定量を表示します。`--install` は元のパスに配置し、`--output` は指定した場所に新しいディレクトリを作ります。親ディレクトリは事前に用意してください。

[分類表](../data/archive/groups.json) は、原本を置く場所を調査・用途別に決めます。同じ調査の別年・別表は一つにまとめ、複数の公表元を一緒に参照する少量の資料は用途ごとにまとめます。収集の対象、巡回間隔、失敗時の再試行、審査と利用条件は各資料ごとに管理します。

| 保管先 | 今回までに移した資料 | 移行時の添付数 | 出典・利用条件 |
| --- | --- | ---: | --- |
| [`raw-land-price-surveys`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-land-price-surveys) | 地価公示・都道府県地価調査 | 30 | [条件](land-sources.md) |
| [`raw-census`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-census) | 国勢調査 | 97 | [条件](table-sources/raw-census.md) |
| [`raw-housing-survey`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-housing-survey) | 住宅・土地統計調査 | 197 | [条件](table-sources/raw-housing-survey.md) |
| [`raw-population`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-population) | 人口・移動・将来推計 | 40 | [条件](table-sources/raw-population.md) |
| [`raw-family`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-family) | 子育て・教育（保育実績・計画、学校基本調査、医療費助成） | 114 | [条件](table-sources/raw-family.md) |
| [`raw-property-tax`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-property-tax) | 固定資産の評価・税収 | 53 | [条件](table-sources/raw-property-tax.md) |
| [`raw-housing-market`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-housing-market) | 不動産取引・価格・着工 | 48 | [条件](table-sources/raw-housing-market.md) |
| [`raw-urban-planning`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-urban-planning) | 都市計画・縦覧一覧（再開発事業・地区計画のみ移行） | 4 | [条件](table-sources/raw-urban-planning.md) |
| [`raw-economic-census`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-economic-census) | 経済センサス | 3 | [条件](table-sources/raw-economic-census.md) |
| [`raw-station-passengers`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-station-passengers) | 駅別乗降客数 | 1 | [条件](table-sources/raw-station-passengers.md) |
| [`raw-road-values`](https://github.com/BootGeekun/urban-ledger/releases/tag/raw-road-values) | 大阪市の標準宅地一覧表とみかた | 25 | [条件](table-sources/raw-road-values.md) |

地価の全国ZIP30本、Excel・CSV554件、駅別乗降客数の全国ZIP1本、PDF27件の計612件を11のReleaseにまとめました。日々の閲覧や更新確認で必要な目録・公開データは引き続きGitで取得できます。過去のGit履歴には当時の原本も残っています。

放課後児童クラブの速報と年報、および大阪市の都市計画の縦覧PDFはGitに残しています。年報は[自治体が記入した文章（43ページ、注⑬）](https://www.cfa.go.jp/assets/contents/node/basic_page/field_ref_resources/69799c33-85cb-44f6-8c70-08ed3a292ab5/c253a682/20251222_policies_kosodateshien_houkago-jidou_80.pdf#page=43)の再利用条件を別途確認します。同じ目録で照合する速報も一緒に扱います。縦覧PDFは開発計画の変更履歴が原本を直接参照しています。これらの配布条件と履歴の検証方法は個別に扱い、加工表や抜粋は従来どおり保管します。

各保管用タグの参照先は、READMEだけを含む最初のコミット `816ea0de0b3b8f08933eec7a9d9db72d0e438e7f` です。タグとそのコミットを固定し、同じReleaseに添付を追加します。GitHubが自動生成する「Source code」には原本が含まれません。原本の選択は現在のブランチか、再現したい時点のコミットの台帳に従います。

[GitHubの制限](https://docs.github.com/ja/repositories/releasing-projects-on-github/about-releases)は1 Releaseあたり1,000添付、各ファイル2 GiB未満です。保存済み、予約済み、次に追加する新規と訂正版の実体数を合算します。800件を目安に分割を検討し、上限を超える場合は新しい分の保管先を決めます。古い添付、ID、タグを維持します。

mainの定期・手動検証では、実際の添付数、保管バイト数、出典・利用条件の一致、台帳外の添付を実行サマリーに表示します。手元では `python3 -B scripts/archive_status.py` で確認できます。台帳外の添付にはPR審査中の版も含まれます。添付は自動削除しません。

## 普段の作業用に取得する

必要な履歴の範囲に合わせて、次のどちらかを使います。

```sh
# 最新版だけを使う
git clone --depth 1 --no-tags https://github.com/BootGeekun/urban-ledger.git

# mainの変更履歴もたどる。過去のファイル本体は必要になったときに取得
git clone --filter=blob:none --single-branch --no-tags --branch main https://github.com/BootGeekun/urban-ledger.git
```

どちらも、通常の原本復元には上の表のReleaseを使います。`--from-git` は旧コミットとその原本が手元にある場合の復旧用です。履歴だけがある状態では使えません。過去のファイルを表示する操作や古いブランチへの切り替えで、必要な原本が追加取得されることがあります。

## 地価の全国ZIP

[出典と年度別の利用条件](land-sources.md)を確認してください。[L01](../data/archive/L01.json) と [L02](../data/archive/L02.json) の台帳で、基準日、公式URL、原本のSHA-256とサイズ、年別の条件を追跡します。移行した30本の `publisherNotice` はファイル名に対応する告知の参照日です。以後の告知は原本目録の `official_revision`（L01）、`correctionNotice`（L02）で管理し、台帳には独立に再取得・照合した日と時刻を残します。告知の存在だけで価格の変更を断定しません。

全国ZIPの実ファイル名は `SHA-256の小文字64桁.zip` です。表示名は `2023/地価公示/L01-23_GML.zip`、同じファイルの2版目は `2023/地価公示/L01-23_GML.zip|r2` の形です。ラベルは人が探すためのものです。復元時は各系列の採用目録にあるSHA-256で台帳を引き、リポジトリID、タグの参照先、Release ID、添付ID、サイズとSHA-256を照合します。

### 地価で使う分だけ取り出す

`--year` を指定すると1年分、年を省くとその系列の全年分を復元します。[最新の標準地](../README.md#最新の標準地と価格履歴)と[都道府県地価調査の現行版](../README.md#都道府県地価調査)の手順では、目録から採用年を読み取ります。地価公示の年次集計・前年比と都道府県地価調査の年次履歴には、集計期間の全年分が必要です。

```sh
# 地価公示1年分の取得計画を確認
python3 -B scripts/land_restore.py --series L01 --year 2023
```

```sh
# 地価公示1年分を元の場所に復元
python3 -B scripts/land_restore.py --series L01 --year 2023 --install
```

```sh
# 都道府県地価調査の年次履歴用に全年分を復元
python3 -B scripts/land_restore.py --series L02 --install
```

```sh
# 両系列の全採用版をReleaseから新しいディレクトリに復元
python3 -B scripts/land_restore.py --all --via-release --output ../verified-land
```

```sh
# 保存順で1番目の版を個別に調べる
python3 -B scripts/land_restore.py --series L01 --year 2023 --revision 1 --via-release --output ../land-2023-r1
```

- `--revision` には台帳の保存順を指定します。特定の版は `--output` で取り出せます。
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

## 統計表・駅ZIP・PDFの復元と更新

26系列を[分類表](../data/archive/groups.json)に従って10のReleaseに分けています。[系列別の台帳](../data/archive/tables) と [保管先ごとの出典・利用条件](table-sources) を照合します。集計に使う原本は `data/raw/` の各目録で選び、台帳の添付ID・サイズ・SHA-256と照合します。保存順で最後の版が審査中のこともあります。

- 対象年または対象月、資料、表の組み合わせごとに保存順を管理します。同じ名前の国勢調査の表も、調査項目が異なれば別々に照合します。
- 保管ファイルのSHA-256と拡張子を実ファイル名にします。台帳の `name` は配布時の名前が分かればその名前、分からない場合は従来の保管名や表番号です。`originalName` で区別できます。
- `retrieved` は記録のある取得日または取得日時です。空欄は不明を示します。今後の自動更新では、新規添付の原本を提出前に照合した日時を `verifiedAt`（UTC）に残します。以前の更新案を再利用する場合もあるため、取得日が不明でも照合日時で補いません。`notice` は原本目録にある公表・更新・訂正の日付と、日付の種類を示す項目名です。
- 地方財政状況調査のCSVと住宅着工統計のExcelの一部は、すでにgzipまたはXZで保存されています。再圧縮を避け、保管時のバイト列と展開後の原表をそれぞれサイズとSHA-256で照合します。原本を開くときはマクロの実行や外部リンクの更新を無効にしてください。
- 不動産価格指数（住宅）の2026年4月版と8月版は同じ配布URLで別の対象月を収録しています。4月版の取得日は不明です。[当時の目録](https://github.com/BootGeekun/urban-ledger/blob/f3992915c/data/raw/residential-condo-price-index/manifest.json)を照合し、回帰試験用に残しています。対象月が進むと新しい月の記録を追加します。原本全体の再利用には、[3都府県の不動産鑑定士協会と共同で整備した系列](https://www.mlit.go.jp/common/001083951.pdf#page=4)を含む[出典](table-sources/raw-housing-market.md)を確認してください。
- 駅の原本はファイル名の整備年と対象年度を区別します。大阪市の標準宅地は基準年度と区を識別し、案内を別に保存します。訂正が1区だけなら新しい添付はその1件です。基準年度が進んでも、同じ内容のPDFは既存の添付を参照します。

### 目的に合わせて取り出す

```sh
# 月額家賃の再集計に使う表の取得計画を確認
python3 -B scripts/table_restore.py --source housing-rent
```

```sh
# その表だけを元のパスに復元
python3 -B scripts/table_restore.py --source housing-rent --install
```

添付を1件だけ調べる場合は、[系列別の台帳](../data/archive/tables)の `assetId` を指定して `--output` で取り出します。

```sh
# 大阪府の町丁・字別人口と世帯数（2025年）のCSVだけを取得
python3 -B scripts/table_restore.py --asset-id 930264719 --via-release --output ../osaka-census
```

```sh
# 国勢調査のRelease全体を新しいディレクトリに復元
python3 -B scripts/table_restore.py --group raw-census --output ../census-tables
```

```sh
# 単体テストに必要な原本を復元
python3 -B scripts/land_restore.py --tests --install
python3 -B scripts/table_restore.py --tests --install
```

```sh
# 統計表・駅ZIP・PDFの全添付をReleaseから再取得して照合
python3 -B scripts/table_restore.py --all --via-release --output ../verified-tables
```

```sh
# 初回の移行前コミットがローカルにある場合に、同じ原本をGitから復元
python3 -B scripts/table_restore.py --all --from-git e79bf4707bc40f03b1e3623f1fba202d223c7525 --output ../tables-before
```

`--install` は入力全体を検証した後、存在しないファイルだけを配置します。既存の内容が異なる場合は退避してからやり直してください。未採用の保存記録は `--output` の `archive-only/` 以下で確認します。過去版を再集計するときはその時点の加工コードと目録も使います。旧Gitからの復元は、指定コミットと台帳の全対象が一致する場合に限ります。

`--source` は指定した調査が参照する別の調査の原表も含めます。`--group` は指定した保管先の添付だけを選びます。[都道府県地価調査の現行版](../README.md#都道府県地価調査)は、`table_restore.py --checks prefecture-land-price-survey` で同年の住民基本台帳、`land_restore.py` で地価ZIPを復元します。

検証用のキャッシュは `--cache DIR` で読み取り、元のパス、保管名で引くキャッシュ、公開Releaseの順で探します。`--offline` は不足時に停止します。PRで追加された添付の照合はキャッシュを使いません。PRでは検証対象とテスト用の表を復元します。定期・手動の検証では全件を公開先から再取得し、成功したmainの実行だけがテスト用キャッシュを保存します。公開ダウンロードには認証情報を送りません。

### 新しい表と訂正版の扱い

1. 収集の間隔、前回の成功日時、再試行は各出典のままです。原本の保管先を変えたことで収集対象や頻度は増えません。
2. 定期更新の対象が変わったら、必要な原表を復元して公開データの候補を作ります。目録に出典、版、サイズ、SHA-256を記録します。統計表の一時パッチには照合用に原本を含め、Gitに提出する前に原本を取り除きます。
3. 候補と公式の配布先、出典、利用条件を照合します。公式サイトから独立に再取得した表が一致した場合に限り、提出工程で添付します。同じ内容は再利用します。掲載情報だけの変更では新しい添付を作りません。
4. 添付を読み戻し、確認したIDと版を台帳に記録してPRを提出します。**添付はPRの前に公開されます。集計や解説が参照する版は、PRがmainに採用されたときに切り替わります。**

26系列のうち15系列は既存の更新処理と連携しています。12系列は共通の定期起動、町丁・字別人口は[週次の独立した起動](../.github/workflows/check-census-small-areas.yml)を使います。保育の利用実績・計画と医療費助成は[定期取得の承認待ち](family-services.md)を維持しています。残りの11系列は目録と原表を別途審査してから採用します。

保管先を切り替える前に、対象の未処理PRや `automation/<source>-review` ブランチが残っていないかを確認します。Git原本を含む旧方式の提案は、切り替え後の審査で拒否されます。

```sh
# 取得対象を事前に確認。実際に配置する場合は --install を追加
python3 -B scripts/table_restore.py --prepare residential-condo-price-index
python3 -B scripts/table_restore.py --prepare station-passengers
python3 -B scripts/table_restore.py --prepare osaka-standard-roads
python3 -B scripts/table_restore.py --source family-medical-aid
```

## 中断・訂正への対応

| 状況 | 対応 |
| --- | --- |
| 送信結果が不明 | 一覧を取り直します。同じ添付が検証できれば再利用。不明なままなら停止し、次回は再照合から始めます。 |
| AをBに更新した後、同じ資料の候補が再びAと一致 | AとBを残し、現在の採用版を維持します。Aの添付は複製しません。[障害Issueと一次診断](issue-analysis.md#保管済みの原本と一致した場合)で照合結果を伝え、公表元の告知、配布中の原本、採用履歴を確認します。 |
| Bの審査中に配布元の版が変わった | 既存PRを自動で置き換えず、実行サマリーのリンクから確認します。マージ直前にも公表元を再確認してください。 |
| Bを添付後にPRが作成できなかった | 同じ候補を再試行します。別の版と同年の表示名が競合する場合は手動確認になります。Bを採用しない場合も、検証した添付ID・出典・取得記録を台帳に追記するPRで保存順を確定し、採用目録は維持します。その後のCは次の番号を使えます。 |
| 配布条件の変更、添付欠落、破損 | 既存の採用データを維持します。公表元の条件、タグ、添付IDと実体を確認してください。保留解除後は対象を手動照会します。既存添付の削除・上書き、タグ移動はしません。 |

初回移行時の障害で旧構成に戻す場合は、元の目録・加工コード・出力の揃った移行前コミットを別の作業場所で検証します。必要に応じて切替コミットを取り消すPRで戻します。新規採用分がある場合は新しい版を失わないよう、先にその保管記録と復元を確認します。履歴の書き換えは不要です。
