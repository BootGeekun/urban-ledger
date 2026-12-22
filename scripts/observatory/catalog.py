"""Admission is explicit. Feed content can add records, never another approved source."""

from dataclasses import dataclass
from types import MappingProxyType

from . import retained
from release_calendar import ANNUAL, MONTHLY, MULTI_YEAR, QUARTERLY


@dataclass(frozen=True)
class Feed:
    title: str
    adapter: str
    index: str
    roots: tuple[str, ...]
    hours: int
    scope: str
    archive: bool = False
    kind: str = "facts"
    license: str = "official-aggregate"

    @property
    def uses_legacy_xls(self):
        return self.kind in ("annual-xls", "store-xls", "nursery-xls")


BODIK = "https://data.bodik.jp/"
SAPPORO = "https://ckan.pf-sapporo.jp/"
TOKYO = "https://catalog.data.metro.tokyo.lg.jp/"
KOBE = "https://catalog.city.kobe.lg.jp/"
CKAN = "api/3/action/package_show?id="
YOKO = "https://data.city.yokohama.lg.jp/"
MEGURO_DATA = BODIK + CKAN + "131105_available_child_care"
SAKAI = "https://www.city.sakai.lg.jp/kosodate/hughug/hoiku/moushikomi/"
OSAKA = "https://www.pref.osaka.lg.jp/o110060/shogyoshien/daikibokouritenpo/"
MLIT = "https://www.mlit.go.jp/"
JHF = "https://www.jhf.go.jp/"
IPSS = "https://www.ipss.go.jp/"
MOVES = "https://www.stat.go.jp/data/idou/sankouhyo.html"
MITSUI = "https://www.mitsuifudosan.co.jp/corporate/news/"
TOKYU = "https://www.tokyu.co.jp/company/"
MEC = "https://www.mec.co.jp/news/"
UR = "https://www.ur-net.go.jp/"
METRO = "https://www.tokyometro-newline.jp/"
PRESS_NOTE = "発表の候補。事業数・着工実績・完成日の確定情報には含めない。"

# An annotation in an immutable predecessor is part of its digest. Never
# accept its wording in a new snapshot, even from the same publication.
ARCHIVED_SCOPES = MappingProxyType({
    ("yokohama-childcare", "21734215d9acb62fc62a9ed92c15e8773cbacc65f1fd9c096900973a9494ed0b"):
        "横浜市・18区。両方の人数が分かる園で集計。申込者は園間で重複する。",
})

ESTAT = "https://www.e-stat.go.jp/stat-search/"
BULLETINS = "https://www.stat.go.jp/data/"
PLANNING = MLIT + "toshi/tosiko/"

FEEDS = MappingProxyType(
    {
        **{
            code: Feed(
                title,
                "retained.collect",
                retained.dataset_page(code),
                retained.origins(code),
                MULTI_YEAR,
                scope,
                kind="archive-check",
                license="metadata-only",
            )
            for code, title, scope in (
                (
                    retained.CENSUS,
                    "国勢調査の採用原表と町丁別借家統計の掲載版",
                    "2020年の昼間人口と2025年の人口集計は原本を照合。2025年の住宅所有関係は47都道府県の掲載版を照合し、変更時に再取得を審査。",
                ),
                (
                    retained.HOUSING,
                    "住宅・土地統計調査の月額家賃・住宅数・建築時期別の1畳当たり家賃の採用原表",
                    "2023年の表130、表1-2、表107-2の配布ファイルを照合。既存の数値に訂正を自動で反映しない。",
                ),
                (
                    retained.BUSINESS,
                    "経済センサスの事業所・従業者の採用原表",
                    "2021年の表1-1、9-1A、9-1Bを照合。2026年調査の公表とは別の確認。",
                ),
            )
        },
        "housing-table-calendar": Feed(
            "総務省統計局の2023年住宅・土地統計調査公表状況",
            "bulletins.collect",
            BULLETINS + "jyutaku/2023/tyousake.html",
            (BULLETINS + "jyutaku/2023/tyousake.html", ESTAT),
            MULTI_YEAR,
            "調査年の公表予定とe-Statの統計表の掲載を区別する。掲載時は新たな表の候補とし、未照合の値で既存統計を上書きしない。",
            kind="calendar",
        ),
        "business-table-calendar": Feed(
            "総務省統計局の2026年経済センサス活動調査公表状況",
            "bulletins.collect",
            BULLETINS + "e-census/2026/kekka/index.html",
            (BULLETINS + "e-census/2026/kekka/index.html", ESTAT),
            ANNUAL,
            "調査年の公表予定とe-Statの統計表の掲載を区別する。掲載時は新たな表の候補とし、未照合の値で既存統計を上書きしない。",
            kind="calendar",
        ),
        "population-table-calendar": Feed(
            "総務省統計局の2025年国勢調査公表状況",
            "bulletins.collect",
            BULLETINS + "kokusei/2025/kekka.html",
            (BULLETINS + "kokusei/2025/kekka.html", ESTAT),
            ANNUAL,
            "調査年の公表予定とe-Statの統計表の掲載を区別する。掲載時は新たな表の候補とし、未照合の値で既存統計を上書きしない。",
            kind="calendar",
        ),
        "road-traffic-survey": Feed(
            "国土交通省の全国道路・街路交通情勢調査（一般道路計）",
            "mobility.roads",
            MLIT + "road/ir/ir-data/ir-data.html",
            (MLIT + "road/ir/ir-data/ir-data.html", MLIT + "road/census/"),
            MULTI_YEAR,
            "道路交通センサスの「一般道路計」です。平均交通量と混雑度は交通量を推定できない区間を除いています。個別の道路を通る時間は経路や時間帯で変わります。",
        ),
        "police-injury-crashes": Feed(
            "警察庁の交通事故統計情報のオープンデータ（本票）",
            "mobility.collisions",
            "https://www.npa.go.jp/publications/statistics/koutsuu/opendata/index_opendata.html",
            ("https://www.npa.go.jp/publications/statistics/koutsuu/opendata/",),
            ANNUAL,
            "死亡・負傷を伴う事故の本票。年版と発生年は異なる場合があります。物損のみの事故は対象外。交通量の差を含むため危険度の順位には使えません。",
            license="PDL 1.0",
        ),
        "yokohama-nursery-cohort": Feed(
            "横浜市の同じ園・同じ月でみる空きと入所待ち",
            "families.yokohama_matched",
            "https://www.city.yokohama.lg.jp/kosodate-kyoiku/hoiku-yoji/shisetsu/riyou/info/nyusho-jokyo.html",
            (
                YOKO + "api/3/action/",
                "https://www.city.yokohama.lg.jp/kosodate-kyoiku/hoiku-yoji/shisetsu/riyou/info/",
            ),
            MONTHLY,
            "同じ月の3時点で空き・待ちの両方が分かる同一区・同一施設番号のみ。空きなしで入所待ちありの園数。入園確率は示さない。",
            True,
        ),
        "projected-age-structure": Feed(
            "社人研の市区町村別の年齢構成の見通し",
            "government.local_projections",
            IPSS + "syoushika/tohkei/Mainmenu.asp",
            (IPSS + "syoushika/tohkei/", IPSS + "pp-shicyoson/j/"),
            MULTI_YEAR,
            "2020年国勢調査を基準とする推計。浜松市は再編後の3区。まとめて推計された区域を個別自治体に配分しない。",
        ),
        "address-format": Feed(
            "デジタル庁の町字データの仕様変更・更新休止",
            "address.transition",
            "https://www.digital.go.jp/policies/base_registry_address/csv-format-change",
            (
                "https://www.digital.go.jp/policies/base_registry_address/",
                "https://www.digital.go.jp/assets/contents/node/basic_page/",
            ),
            MONTHLY,
            "切替日・更新休止は予定。配布サンプルで形式のみ確認し、実在の町字や住所検索には流用しない。",
            True,
            "metadata",
            "metadata-only",
        ),
        "census-prior-residence": Feed(
            "国勢調査の5年前の常住地（不詳補完値）",
            "government.census_moves",
            ESTAT + "files?page=1&layout=datalist&lid=000001496990",
            (ESTAT,),
            MULTI_YEAR,
            "現住者の5年前の常住地。年齢は調査時。転居回数ではなく人。県内他市町村、他県、国外を区別。",
        ),
        "migration-age-balance": Feed(
            "住民基本台帳人口移動報告の年齢別の転入超過",
            "government.net_migration",
            ESTAT
            + "files?toukei=00200523&tstat=000000070001&tclass1=000001148746&layout=datalist&cycle=7",
            (ESTAT,),
            ANNUAL,
            "国内の転入者数から転出者数を引いた人数。外国人を含む。年齢不詳の差は各年代に配分しない。",
        ),
        "rental-stock-structure": Feed(
            "住宅・土地統計調査の賃貸用空き家と世帯別家賃",
            "government.housing",
            ESTAT + "files?page=1&layout=datalist&lid=000001443763",
            (ESTAT,),
            MULTI_YEAR,
            "賃貸用の空き家は推計戸数です。家賃は入居中の世帯が払う月額で、家賃0円の世帯は除き、家計を主に支える人の年齢で分けています。新たに借りるときの募集家賃とは異なります。",
        ),
        "district-plan-inventory": Feed(
            "国土交通省の地区計画の都市・地区数",
            "government.planning",
            PLANNING + "genkyou.html",
            (PLANNING,),
            ANNUAL,
            "3月末時点の地区計画。都市数と地区数は別。",
            True,
            "annual-xls",
        ),
        "redevelopment-inventory": Feed(
            "市街地再開発事業の都市・地区数",
            "government.planning",
            PLANNING + "genkyou.html",
            (PLANNING,),
            ANNUAL,
            "3月末時点の市街地再開発事業の地区数。新たな着工件数には数えない。",
            True,
            "annual-xls",
        ),
        "meguro-childcare": Feed(
            "目黒区の年齢別保育空き状況",
            "cities.meguro",
            TOKYO + CKAN + "t131105d0000000147",
            (
                TOKYO + "api/3/action/",
                BODIK + "dataset/",
                MEGURO_DATA,
                BODIK + "ja/dataset/4c8591a5-dff1-4e12-ad9a-420db9a960fe/resource/",
            ),
            MONTHLY,
            "利用調整日現在。年齢合算欄は各歳に配分しない。",
            True,
            license="CC BY 4.0",
        ),
        "osaka-nursery-tables": Feed(
            "大阪市の保育施設の空き状況（20区の表）",
            "osaka_nursery.collect",
            "https://www.city.osaka.lg.jp/kodomo/page/0000293428.html",
            ("https://www.city.osaka.lg.jp/",),
            MONTHLY,
            "各区が公表した利用可能数。年齢ごとに数字が書かれた欄だけを集計し、空欄や記号は除外。募集人数の確約や入園の確率とは異なります。",
            True,
            kind="facts",
        ),
        "osaka-nursery-attachments": Feed(
            "大阪市の保育施設の空き状況（4区の添付資料）",
            "osaka_nursery.collect",
            "https://www.city.osaka.lg.jp/kodomo/page/0000293428.html",
            ("https://www.city.osaka.lg.jp/",),
            MONTHLY,
            "各区が公表した利用可能数。年齢ごとに数字が書かれた欄だけを集計し、空欄や記号は除外。募集人数の確約や入園の確率とは異なります。",
            True,
            kind="nursery-xls",
        ),
        "osaka-childcare-guides": Feed(
            "大阪市の保育空き情報の公表月と24区の案内",
            "cities.osaka_directory",
            "https://www.city.osaka.lg.jp/kodomo/page/0000293428.html",
            ("https://www.city.osaka.lg.jp/",),
            MONTHLY,
            "対象月と各区公表ページ。空き人数は各区資料で確認。",
            True,
            "directory",
            "metadata-only",
        ),
        "sapporo-ward-population": Feed(
            "札幌市の年齢3区分別人口",
            "cities.sapporo",
            SAPPORO + CKAN + "juuki_9",
            (SAPPORO + "api/3/action/", SAPPORO + "dataset/"),
            ANNUAL,
            "全市と10区の住民基本台帳人口。町丁目の秘匿セルは復元しない。",
            license="CC BY 4.0",
        ),
        "saitama-town-population": Feed(
            "さいたま市の町別人口と世帯数",
            "cities.saitama",
            "https://www.city.saitama.lg.jp/006/013/005/001/index.html",
            ("https://www.city.saitama.lg.jp/006/013/005/001/",),
            MONTHLY,
            "住民基本台帳の町別人口と世帯数。同名の町は区コードで区別。",
        ),
        "kobe-arrivals": Feed(
            "神戸市の年齢別市外転入数",
            "cities.kobe",
            KOBE + CKAN + "30092-2-2-0-10-446cf9d20d6839a3-507b81df457f25ab",
            (KOBE + "api/3/action/", "https://www.city.kobe.lg.jp/documents/30092/"),
            MONTHLY,
            "全市と9区の市外からの転入者。転出を差し引く前の人数。",
            True,
            license="CC BY",
        ),
        "kyoto-moves": Feed(
            "京都市の国内市外と国外の転入・転出",
            "cities.kyoto",
            "https://data.city.kyoto.lg.jp/dataset/00119/",
            (
                "https://data.city.kyoto.lg.jp/dataset/00119/",
                "https://data.city.kyoto.lg.jp/resource/",
                "https://www2.city.kyoto.lg.jp/sogo/toukei/Population/Data/Doutai/Data/",
            ),
            MONTHLY,
            "外国人を含む。国内市外と国外は別。市内他区や不明・その他は除外。",
            True,
        ),
        "kawasaki-demography": Feed(
            "川崎市の自然増減と社会増減",
            "cities.kawasaki",
            "https://www.city.kawasaki.jp/shisei/category/51-4-0-0-0-0-0-0-0-0.html",
            (
                "https://www.city.kawasaki.jp/shisei/category/51-4-0-0-0-0-0-0-0-0.html",
                "https://www.city.kawasaki.jp/170/",
            ),
            MONTHLY,
            "推計人口。公表月の前月中に起きた増減。",
            True,
        ),
        "yokohama-childcare": Feed(
            "横浜市の年齢別保育の空きと入所待ち",
            "families.yokohama",
            YOKO + CKAN + "kodomo_nyusho-jokyo",
            (
                YOKO + "api/3/action/",
                "https://www.city.yokohama.lg.jp/kosodate-kyoiku/hoiku-yoji/shisetsu/riyou/info/nyusho-jokyo.files/",
            ),
            MONTHLY,
            "横浜市・18区。空きの集計は空き人数を公表した園が対象。「空きなし・待ちあり」は空きと待ちの両方を公表した園で集計。申込者は園間で重複する。",
            True,
            license="CC BY 4.0",
        ),
        "sakai-childcare": Feed(
            "堺市の月次の新規利用可能予定数",
            "families.sakai",
            SAKAI + "75629020210427144357346.html",
            (SAKAI,),
            MONTHLY,
            "堺市・7区。対象月の入所向け。空白欄は分母に含めない。",
            True,
        ),
        "fukuoka-district-population": Feed(
            "福岡市の小学校区別年齢構成",
            "families.fukuoka",
            BODIK + CKAN + "401307_population_school",
            (BODIK + "api/3/action/", BODIK + "dataset/"),
            QUARTERLY,
            "日本人登録人口。就学者数とは区別。",
            True,
            license="CC BY",
        ),
        "nagoya-childcare-capacity": Feed(
            "名古屋市の認可施設の利用定員",
            "families.nagoya",
            BODIK + CKAN + "231002_1479010000_01",
            (BODIK + "api/3/action/", BODIK + "dataset/"),
            QUARTERLY,
            "認可施設の定員。空き枠や入園実績とは区別。辞退済み施設の一覧を除く。",
            True,
            license="CC BY 4.0",
        ),
        "osaka-police-directory": Feed(
            "大阪府の警察署・交番所在地",
            "families.osaka_police",
            BODIK + CKAN + "270008_policeoffice_list",
            (BODIK + "api/3/action/", BODIK + "ja/dataset/", BODIK + "dataset/"),
            ANNUAL,
            "原表の基準日時点。現在の開所や治安の評価には使わない。",
            license="CC BY 4.0",
        ),
        "sakai-store-filings": Feed(
            "堺市の大規模小売店舗の新設・廃止届",
            "projects.sakai_stores",
            "https://www.city.sakai.lg.jp/sangyo/shienyuushi/kojoricchi/daikibo/todokede/index.html",
            ("https://www.city.sakai.lg.jp/sangyo/shienyuushi/kojoricchi/daikibo/todokede/",),
            MONTHLY,
            "堺市の届出を年度ごとに集計。記載日は届出にある新設日・廃止日。営業開始の実績や店舗の純増減とは区別。",
            True,
        ),
        "osaka-city-store-trends": Feed(
            "大阪市の大規模小売店舗の新設・廃止届と市内店舗一覧",
            "osaka_stores.collect",
            "https://www.city.osaka.lg.jp/keizaisenryaku/page/0000373985.html",
            (
                "https://www.city.osaka.lg.jp/keizaisenryaku/page/0000373985.html",
                "https://www.city.osaka.lg.jp/keizaisenryaku/cmsfiles/contents/0000373/373985/",
            ),
            QUARTERLY,
            "同じ基準日の届出一覧と市内店舗一覧。新設・廃止は届出日で集計し、名義や売場の変更等は含めません。一覧の掲載行数は稼働店数とは異なります。",
            True,
            kind="store-xls",
            license="CC BY 4.0",
        ),
        "osaka-retail-filings": Feed(
            "大阪府の大規模小売店舗の届出",
            "projects.stores",
            OSAKA + "index.html",
            (OSAKA,),
            MONTHLY,
            "大阪府の所管分。新設、変更、基準面積以下になる届出を区別。開業・閉店の実績は別に確認。",
            True,
        ),
        "flat35-used-condo": Feed(
            "住宅金融支援機構のフラット35中古マンション利用者",
            "national.flat35",
            JHF + "about/research/loan/flat35/index.html",
            (JHF + "about/research/loan/flat35/", JHF + "files/topics/"),
            ANNUAL,
            "この地域でフラット35を利用した人だけを対象に、年度ごとに集計しています。借入限度額は申込条件によって変わります。",
        ),
        "household-outlook": Feed(
            "社人研の都道府県別一般世帯数の将来推計",
            "national.households",
            IPSS + "syoushika/tohkei/Mainmenu.asp",
            (IPSS + "syoushika/tohkei/", IPSS + "pp-pjsetai/j/"),
            MULTI_YEAR,
            "全国と都道府県別の一般世帯の推計です。「夫婦と子」の子には、同居する成人の子も含まれます。",
        ),
        "migration-origins": Feed(
            "住民基本台帳人口移動報告の年齢別転入元",
            "national.migration",
            MOVES,
            (MOVES, "https://www.e-stat.go.jp/stat-search/"),
            ANNUAL,
            "国内移動。総数・順位は域内の市区町村間の移動を含む。域外は域内計を控除。政令市・特別区部の合計とその他市町村は転入元の順位から除く。各年代で10人以上の公表行の上位3件。",
        ),
        "tokyo-metro-progress": Feed(
            "東京メトロの延伸工事の進捗資料",
            "projects.metro",
            METRO,
            (METRO + "namboku/", METRO + "yurakucho/"),
            MONTHLY,
            "南北線と有楽町線。月は資料の基準月。工事の完了日は別。",
            True,
            "documents",
            "metadata-only",
        ),
        "ur-project-news": Feed(
            "都市再生機構の事業発表",
            "projects.ur",
            UR + "produce/",
            (UR + "produce/", UR + "news/"),
            MONTHLY,
            PRESS_NOTE,
            True,
            "discovery",
            "metadata-only",
        ),
        "mitsui-project-news": Feed(
            "三井不動産の事業発表",
            "projects.mitsui",
            MITSUI,
            (MITSUI,),
            MONTHLY,
            PRESS_NOTE,
            True,
            "discovery",
            "metadata-only",
        ),
        "mec-project-news": Feed(
            "三菱地所の事業発表",
            "projects.mitsubishi",
            MEC + "data/list.json",
            (MEC,),
            MONTHLY,
            PRESS_NOTE,
            True,
            "discovery",
            "metadata-only",
        ),
        "tokyu-project-news": Feed(
            "東急の事業発表",
            "projects.tokyu",
            TOKYU + "api/news.json",
            (TOKYU + "api/", TOKYU + "news/"),
            MONTHLY,
            PRESS_NOTE,
            True,
            "discovery",
            "metadata-only",
        ),
    }
)
