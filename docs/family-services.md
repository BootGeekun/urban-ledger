# 保育・学童・学校・医療費助成を人口の変化と読む

同じ市区町村で子どもの人口が減っても、年齢によっては入園の申込みが増えます。比較するときは居住地、施設所在地、年齢、集計日を確かめます。保育、学童、学校の人数を足して地域の子どもの人数にはできません。

## 初回収録と原資料

| 系列 | 対象と時点 | 見方 |
|---|---|---|
| [保育所等関連状況](https://www.cfa.go.jp/policies/hoiku/torimatome/r8) と [提供体制の計画](../data/raw/family-childcare/manifest.json) | 2025・2026年の各4月1日と両年度版の計画。全国2表と都道府県別94表 | 申込者には利用中の子も含む。特定の園だけを希望して待機から外れる人数を区別。定員と計画の1歳・2歳は合算 |
| [放課後児童クラブ](https://www.cfa.go.jp/policies/kosodateshien/houkago-jidou/) | 2025年5月1日の年報と2026年5月1日の速報 | 前年の表に数値がある151地域のうち40地域は0人。残る1,590地域は未掲載。直近の105地域は未実施。速報と確報、待機児童と居場所確保要支援児童を区別 |
| [学校基本調査](https://www.e-stat.go.jp/stat-search/files?page=1&toukei=00400001&tstat=000001011528) | 2024〜2026年の各5月1日。学校所在地別の5表ずつ | 幼稚園・幼保連携型認定こども園・小学校・中学校・義務教育学校。小中の合計欄には義務教育学校の前期・後期課程をそれぞれ加える。通学区域外の在籍者も含む |
| [こども医療費助成](https://www.cfa.go.jp/policies/boshihoken/) | 2024・2025年の各4月1日 | 通院と入院の年齢・所得制限・一部自己負担を分ける。学生医療の条件は注記を優先。2025年のコード29345は原表重複、29441は記載なしで判定保留 |
| 既存の住民基本台帳・年齢別人口移動 | 過去4回の1月1日人口と暦年の国内移動 | 0〜14歳人口の方向が2年続いた後の反転、国内の転入・転出超過の入れ替わりを表示。年齢不詳で向きが変わり得る場合は判定しない |

1,741市区町村と政令指定都市の171区を合わせて[1,912地域](../data/published/family-services/current.json)です。区ページの保育・学童・医療費助成は `cityServices` に市全体の値を置き、区単独の学校・人口と分けます。東京都の特別区は単独の集計です。町や丁目の値として市の公表値を流用しません。市計とその配下の区は同時に足せません。

[足立区の例](../data/published/family-services/areas/13121.json)では、2025年と2026年の0〜14歳人口は941人減、保育申込者は587人増、待機児童は7人から106人です。直近のうち1歳児が105人です。放課後児童クラブの待機は179人から速報88人に減りました。対象年齢と時点が違う集計から保育時間の長短や施策の効果は判断できません。

保育の計画は同じ2029年4月を対象に作成年度の違いを比べます。初版は1,718地域で比較でき、原表に端数・整合しない値・未記載等がある23地域は理由を示して計画の比較だけを保留します。見込みと定員の差で待機人数や入園の確率を予測しません。

## 収集と月次公開

- `family-childcare`、`family-schools`、`family-after-school`、`family-medical-aid` は[共通の予約](../.github/workflows/check-data-updates.yml)から独立して確認します。各対象の前回成功から157時間を目安に既存の再試行・停止とPR処理を使います。出典の追加は手動です。
- 学校は公開日や更新回数等を見ます。こども家庭庁の原本は同じURLでの差し替えにも備え、既存計画表は都道府県を4組に分け、経過時間に応じて1組を確認します。新規URLは対象組にかかわらず確認します。変更を検知したときは残りの組も含めて照合し、別の県で同時に公表された訂正も同じ版に反映します。取りこぼした組があれば検知は次の周回以降になります。廃止された速報のURLに再接続せず、保存済みの内容を照合します。
- 取得時は `data/raw/family-*/manifest.json` にURL、SHA-256、サイズを、`originals/` に原本を保存します。各 `data/derived/family-*/series.json` は原本から再生成します。出典ごとのPRが先に採用されても月次公開前の表示は維持します。
- 毎月1日10時17分（日本時間）の[月次ワークフロー](../.github/workflows/update-regional-insights.yml)で、採用済みの版から家族統計、[複数資料の読み解き](regional-insights.md)、地域別解説の順に同じコミットで計算し、変更があればレビュー用PRにまとめます。変更がなければ提出しません。APIへの原稿依頼や自動採用は行いません。
- 元の公表表、出典、加工表示、利用条件は配信用目録の `sources` からたどれます。地域の数字や出典が変わり、[解説の入力](insight-drafts.md)が一致しなくなった場合は以前の原稿を使いません。

## 再現する

Python 3.12と `pdftotext` が必要です。次の検査は外部取得を行いません。

```sh
for name in family-childcare family-schools family-after-school family-medical-aid
do
  python3 -B scripts/update_family_source.py --offline --source "$name" || exit 1
done
python3 -B scripts/publish_family_services.py --verify-retained
python3 -B scripts/publish_insight_comparisons.py --verify-retained
python3 -B -m unittest discover -s tests -p 'test*family*.py'
```

外部の更新確認だけを行う例は `python3 -B scripts/update_family_source.py --check --source family-schools` です。月次の生成時は2つの公開スクリプトをこの順で `--update` に替えます。自治体の増減、集計境界、年齢区分、過年度の消失、原票形式の変更で停止した場合は、対応表や集計条件を見直してから再開します。
