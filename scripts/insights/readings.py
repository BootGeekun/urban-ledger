"""Editorial choices. A reading can only cite evidence on the current area page."""
from .model import Analysis, PURPOSES


def _change(n, unit):
    if n == 0:
        return "横ばい"
    return f"{abs(n):,}{unit}" + ("増" if n > 0 else "減")


def _direction(n):
    return "上昇" if n > 0 else "低下" if n < 0 else "横ばい"


def _make(ids, title, body, next_step, caution=""):
    return {"evidence": ids, "title": title, "body": body, "next": next_step, "caution": caution}


def _common(a):
    facts = a.facts
    if "population" not in facts or "households" not in facts:
        if "land_level" in facts:
            return _make(["land_level"], "住宅地の公示地価を読む", facts["land_level"]["text"],
                         "標準地の位置と用途を、検討中の土地と比べます。",
                         "人口と世帯を同じ期間で比較できないため、地価の水準を示しています。")
        return None
    pop, households = [facts[k]["values"]["delta"] for k in ("population", "households")]
    start, end = [s[:4] for s in facts["population"]["period"].split("/")]
    title = f"人口は{_change(pop, '人')}、世帯数は{_change(households, '世帯')}"
    ids = ["population", "households"]
    body = (f"{a.name}の{end}年1月1日の人口は{facts['population']['values']['after']:,}人、"
            f"世帯数は{facts['households']['values']['after']:,}世帯です。{start}年の同じ日と比べました。")
    size = facts.get("household_size", {}).get("values")
    if "net_migration_social_opposite" in a.signals:
        move = facts["movement"]["values"]
        ids.append("movement")
        direction = "転入超過" if move["netMigration"] > 0 else "転出超過"
        body = (f"{a.name}の{start}年は{abs(move['netMigration']):,}人の{direction}でした。"
                f"住民票のその他の記載・消除（差し引き{move['otherChange']:+,}人）も含めると、"
                f"社会増減は{move['socialChange']:+,}人と符号が逆になります。"
                f"出生数から死亡数を引いた自然増減は{move['naturalChange']:+,}人です。")
        return _make(ids, title, body, "引っ越しによる人の動きを見るには、転入者数と転出者数を別々に比べます。")
    if size and size["delta"] and size["before"] != size["after"] and pop * households < 0:
        ids.append("household_size")
        body = (f"{a.name}で{start}年初から{end}年初にかけて、"
                f"1世帯当たりの人口は{size['before']:.2f}人から{size['after']:.2f}人に"
                + ("減りました。" if size["delta"] < 0 else "増えました。"))
        if pop < 0:
            body += "人口だけを見ていると、より少ない人数で暮らす傾向を見落とします。"
        else:
            body += "住む人が増えても、世帯数は減っています。"
        return _make(ids, title, body, "住まいの広さを検討するなら、国勢調査の世帯人員別の内訳で、どの規模の世帯が増えたかを確かめます。",
                     "平均世帯人員だけで単身世帯の増減は分かりません。")
    if "movement" in facts:
        move = facts["movement"]["values"]
        ids.append("movement")
        natural, social = move["naturalChange"], move["socialChange"]
        body = (f"{a.name}の{start}年の人口増減を分けると、"
                f"出生数から死亡数を引いた自然増減は{natural:+,}人、"
                f"転出入などによる社会増減は{social:+,}人でした。")
        if natural * social < 0:
            positive, negative = ("自然増", "社会減") if natural > 0 else ("社会増", "自然減")
            body += (f"{positive}が{negative}を上回りました。" if pop > 0 else
                     f"{negative}が{positive}を上回りました。" if pop < 0 else
                     f"{positive}と{negative}が同数でした。")
    if ("age_65_plus_count_share_opposite" in a.signals and
            facts["age_65_plus"]["period"] == facts["population"]["period"]):
        age = facts["age_65_plus"]["values"]
        ids.append("age_65_plus")
        body += (f"65歳以上は{_change(age['afterCount'] - age['beforeCount'], '人')}ですが、"
                 f"人口に占める割合は{age['before']:.1f}%から{age['after']:.1f}%に変わりました。")
        return _make(ids, title, body, "高齢の人がどれだけ暮らしているかを見るには、割合と実人数の両方を使います。")
    return _make(ids, title, body, "この1年だけの動きかを確かめるには、過去の人口と世帯数の推移を比べます。")


def _contract(a, kind, *, buyer):
    key = f"{kind}_contract"
    row = a.facts[key]
    v = row["values"]
    ids = [key]
    unit = _direction(v["after"] - v["before"])
    label = "中古マンション" if kind == "condo" else "住宅地"
    detail = "築年数・広さ・駅までの距離" if kind == "condo" else "用途地域・面積・接道条件"
    if row["dataset"] == "reins-west":
        label += "（専有面積350㎡未満）"
    last = row["period"].split("/")[-1]
    east = row["dataset"] == "reins-east"
    when = f"{last[:4]}年{int(last[-2:])}月"
    scope = f"{when}までの3か月と前年同期" if east else f"{when}と前年同月"
    body = (f"レインズの{a.name}の集計で{scope}を比べると、{label}の平均成約単価は"
            f"{v['before']:,.2f}万円/㎡から{v['after']:,.2f}万円/㎡になりました。")
    if buyer:
        money = _direction(v["afterPrice"] - v["beforePrice"])
        title = (f"平均総額は{money}、㎡単価は{unit}" if f"{kind}_unit_price_total_price_opposite" in a.signals else
                 f"{label}の購入予算を総額と㎡単価で見る")
        before, after = (f"{v[k]:,.2f}".rstrip("0").rstrip(".") for k in ("beforePrice", "afterPrice"))
        body += f"平均成約総額は{before}万円から{after}万円です。"
        if f"{kind}_unit_price_total_price_opposite" in a.signals:
            body += "総額と単価では、値動きの方向が逆です。"
        next_step = ("希望の広さが近い事例に絞り、購入後の管理費や修繕積立金も含めて比べます。" if kind == "condo"
                     else "面積と接道条件の近い事例に絞り、土地代と建築費を分けて見積もります。")
        caution = "物件の広さや立地の違いでも平均は動きます。"
    else:
        counts = v["afterCount"] - v["beforeCount"]
        num = "増加" if counts > 0 else "減少" if counts < 0 else "横ばい"
        title = f"{label}の成約単価は{unit}、件数は{num}"
        body += (f"成約報告は{'月平均' if east else ''}{v['beforeCount']:,}件から{v['afterCount']:,}件です。")
        if f"{kind}_unit_price_up_count_down_two_months" in a.signals:
            body += "当月と前月は、どちらも前年同月に比べ単価が5%以上上がり、件数が5%以上減りました。"
        for stage, name in (("inventory", "在庫"), ("new", "新規登録")):
            extra = f"{kind}_{stage}"
            if extra in a.facts and a.facts[extra]["period"] == row["period"]:
                ids.append(extra)
                values = a.facts[extra]["values"]
                body += f"同じ集計の{name}は{'月平均' if east else ''}{values['before']:,}件から{values['after']:,}件です。"
                break
        next_step = f"{detail}が近い成約事例と、検討している売出価格を比べます。"
        caution = "成約した物件の構成でも平均は動きます。個別の値下げ幅や売却までの日数は分かりません。"
    if east:
        caution = "各3か月の月次公表値を、件数も価格も単純平均しました。" + caution
    return _make(ids, title, body, next_step, caution)


def _sell(a):
    f = a.facts
    for kind in ("condo", "land"):
        if f"{kind}_contract" in f:
            return _contract(a, kind, buyer=False)
    land = f.get("land_price")
    sites = f.get("land_sites")
    if land and sites and "land_sites_small_sample" not in a.signals:
        title = ("掲載地点の価格と継続地点の動きが逆方向" if "land_trends_opposite" in a.signals
                 else "住宅地の公示地価を、同じ地点で比べる")
        price, trend = land["values"], sites["values"]
        begin, end = [p[:4] for p in land["period"].split("/")]
        body = (f"{a.name}では{begin}年から{end}年に、住宅地の公示地価は、各年の掲載地点の中央値が"
                f"{price['before']:,}円/㎡から{price['after']:,}円/㎡になりました。"
                f"両年で照合できた{trend['matchedPointCount']}地点の変動率の中央値は{trend['percent']:+g}%です。")
        return _make(["land_price", "land_sites"], title, body,
                     "自宅に近い標準地を選び、最寄り駅や前面道路が似た土地の取引と比べます。",
                     "標準地が入れ替わると、二つの指標の動きは異なります。公示地価から住宅の成約額は決まりません。")
    if "land_level" in f:
        return _make(["land_level"], "売却の参考にできる標準地の数", f["land_level"]["text"],
                     "近隣の標準地の住所と前面道路を確認し、対象地との違いを整理します。",
                     "ここでは地点数や照合条件から、地域全体の値動きの判断を見送ります。")
    if "vacancy" in f:
        return _make(["vacancy"], "地域の住宅ストックを確認する", f["vacancy"]["text"],
                     "売却を考える住宅と同じ種別の成約事例で、価格帯と件数を確かめます。",
                     "空き家には売りに出ていない住宅も含まれます。売却相場や販売中の在庫は判断できません。")
    return None


def _buy(a):
    f = a.facts
    for kind in ("condo", "land"):
        values = f.get(f"{kind}_contract", {}).get("values", {})
        if values.get("beforePrice") and values.get("afterPrice"):
            return _contract(a, kind, buyer=True)
    if "condo_starts" in f and (f["condo_starts"]["values"]["after"] or f["condo_starts"]["values"]["before"]):
        row = f["condo_starts"]
        change = _change(row["values"]["delta"], "戸")
        return _make(["condo_starts"], f"分譲向けの共同住宅は着工が{change}", row["text"],
                     "入居したい月までに引き渡される物件に絞り、中古の成約価格と新築の販売価格を比べます。",
                     "着工した戸数と、その年に販売・引き渡しされる戸数は異なります。")
    if "land_price_5y" in f and "land_small_sample" not in a.signals and f["land_price_5y"]["values"]["beforePointCount"] >= 5:
        return _make(["land_price_5y"], "土地の予算を考えるための5年間の変化", f["land_price_5y"]["text"],
                     "候補地の面積と近くの標準地の単価から土地代の目安を置き、建物代・諸費用と分けて比べます。",
                     "年ごとに掲載地点は入れ替わります。今後の価格や個別の土地の査定額は示していません。")
    if "condo_starts" in f:
        return _make(["condo_starts"], "分譲向け共同住宅の着工は2年続けて0戸", f["condo_starts"]["text"],
                     "既存住宅と、以前に着工して引き渡しを迎える物件も探すと候補を広げられます。",
                     "その年に購入可能な物件が0戸という意味ではありません。")
    if "land_level" in f:
        return _make(["land_level"], "土地と建物の予算を分ける", f["land_level"]["text"],
                     "候補地と近い条件の標準地を選び、土地代と建築費を分けて見積もります。",
                     "地点数と立地条件によって、個別の土地の価格には差が生じます。")
    return None


def _move(a):
    f = a.facts
    key = next((k for k in ("housing_rent", "housing_rent_50_69") if k in f), None)
    next_step = "同じ広さと築年数の募集を比べ、管理費と通勤費も足して月々の負担を見積もります。"
    if key:
        year = f[key]["period"][:4]
        size = "30〜49㎡" if key == "housing_rent" else "50〜69㎡"
        title = f"{size}の住戸で見る{year}年の支払家賃"
        if "housing_rent_small_base" in a.signals:
            missing = "30〜49㎡の家賃は未掲載です。" if key == "housing_rent_50_69" else ""
            return _make([key], f"{a.name}の家賃を読むときの注意点",
                         f"{missing}{year}年の住宅・土地統計調査で、{size}の民営借家は推計100戸以下です。"
                         "この広さの平均支払家賃だけでは、今の募集相場を判断しにくい地域です。",
                         next_step, "戸数は家賃が0円または不詳の住戸も含む推計です。")
        if "rent_change" in f and f[key]["values"]["value"]:
            rent = f["rent_change"]
            scope = rent["areaName"]
            unit = f[key]["values"]["value"]
            last = rent["period"].split("/")[-1]
            rate = rent["values"]["percent"]
            when = f"{last[:4]}年{int(last[-2:])}月"
            title = f"{a.name}の{size}は平均月{unit:,}円（{year}年）"
            body = (f"住宅・土地統計調査による、入居中の民営借家1住戸当たりの支払家賃の推計です。"
                    f"別の月次調査では、{scope}の調査地区の{when}の民営家賃は"
                    f"3.3㎡当たり月{rent['values']['after']:,}円（前年同月比{rate:+.2f}%）でした。")
            caution = "時点・面積単位・調査対象が異なるため、両者を直接比べたり、今の募集額に換算したりはできません。"
            if rent["areaCode"] != a.code:
                caution = f"月次の変化は{a.name}単独の値ではありません。" + caution
            return _make([key, "rent_change"], title, body, next_step, caution)
        note = "調査時点の支払額と、現在の入居募集額は調べ方が異なります。"
        if "rent_ended" in a.signals:
            note = "月次の民営家賃は調査または掲載が終了しています。" + note
        return _make([key], title, f[key]["text"], next_step, note)
    if "rent_change" in f:
        rent = f["rent_change"]
        title = f"{rent['areaName']}の調査地区で支払家賃は{_direction(rent['values']['delta'])}"
        note = "入居中の世帯が支払う家賃の動きです。新たな募集家賃とは異なります。"
        if rent["areaCode"] != a.code:
            note = f"{a.name}だけを集計した値ではありません。" + note
        return _make(["rent_change"], title, rent["text"], next_step, note)
    for key in ("age_0_to_14", "age_0_to_14_count"):
        if key in f:
            return _make([key], "暮らしの参考になる子どもの人数", f[key]["text"],
                         "通園・通学の候補がある場合は、その施設の対象年齢と募集枠を確認します。",
                         "この地域で家賃を同じ条件で比較できる値は不足しています。")
    return None


def _land(a):
    f = a.facts
    if "rental_starts" in f and "population" in f and "households" in f and _same_calendar(a):
        ids = ["rental_starts"]
        row = f["rental_starts"]
        year = row["period"][-4:]
        v = row["values"]
        body = (f"{a.name}で{year}年に着工した貸家の共同住宅は{v['after']:,}戸で、"
                f"前年と比べて{_change(v['delta'], '戸')}でした。")
        if "rental_starts_up_population_down" in a.signals:
            ids.append("population")
            title = "人口が減る一方、貸家の着工は増加"
            body += f"同じ年に住民基本台帳の人口は{abs(f['population']['values']['delta']):,}人減りました。"
        else:
            title = "民営の借家に住む世帯と、新たな貸家の着工"
        if "renter_share" in f and f["renter_share"]["period"].startswith(year + "-"):
            ids.append("renter_share")
            census = f["renter_share"]
            share = census["values"]
            month = int(census["period"][5:7])
            body += (f"同年{month}月の国勢調査（不詳補完値）では、住宅に住む一般世帯のうち"
                     f"{share['privateRenters']:,}世帯（{share['percent']:.1f}%）が民営の借家に住んでいました。")
            caution = "着工の「貸家」は民営に限りません。入居済みの世帯数と着工戸数から、空室率や入居希望者数は分かりません。"
        else:
            ids.append("households")
            if "population" not in ids:
                title = "世帯数と貸家の着工を同じ年で見る"
            body += f"同じ年の世帯数は{_change(f['households']['values']['delta'], '世帯')}でした。"
            caution = "世帯数には持ち家世帯も含まれます。着工戸数との引き算で賃貸の過不足は求められません。"
        return _make(ids, title, body,
                     "近隣の募集物件を間取り別に分け、競合する広さと賃料帯を絞り込みます。", caution)
    if "renter_share" in f:
        return _make(["renter_share"], "民営の借家にはどれだけの世帯が住んでいるか", f["renter_share"]["text"],
                     "検討中の間取りについて、周辺の募集戸数と支払家賃を比較します。",
                     "すでに入居している世帯の割合から、今後の賃貸需要は予測できません。")
    if "vacancy_change" in f:
        return _make(["vacancy_change"], "住宅全体で見た空き家の割合", f["vacancy_change"]["text"],
                     "新築と既存建物の活用を比べるには、用途別の空き家数と改修費の見積もりが手掛かりです。",
                     "空き家率から賃貸物件の空室率は求められません。")
    return None


def _same_calendar(a):
    year = int(a.facts["rental_starts"]["period"][-4:])
    return a.facts["population"]["period"] == f"{year}-01-01/{year + 1}-01-01"


def _joint_signals(a):
    f = a.facts
    if "land_sites" in f and "land_price" in f and "land_sites_small_sample" not in a.signals:
        if f["land_sites"]["values"]["percent"] * f["land_price"]["values"]["delta"] < 0:
            a.mark("land_trends_opposite")
        if "rent_change" in f and f["rent_change"]["areaCode"] == a.code:
            endpoints = "/".join(d[:7] for d in f["land_sites"]["period"].split("/"))
            if (endpoints == f["rent_change"]["period"] and f["land_sites"]["values"]["percent"] > 0
                    and f["rent_change"]["values"]["delta"] == 0):
                a.mark("land_sites_up_rent_flat")
    if "rental_starts" in f and "population" in f and _same_calendar(a):
        starts = f["rental_starts"]["values"]
        if (starts["before"] > 0 and starts["delta"] >= 10 and starts["delta"] * 20 >= starts["before"]
                and f["population"]["values"]["delta"] < 0):
            a.mark("rental_starts_up_population_down")


def render(a: Analysis):
    _joint_signals(a)
    readings = {key: writer(a) for key, writer in zip(PURPOSES, (_common, _sell, _buy, _move, _land), strict=True)}
    return {
        "schemaVersion": 1, "areaCode": a.code, "areaName": a.name, "prefectureName": a.city["prefectureName"],
        "method": "template", "evidence": list(a.facts.values()), "signals": a.signals,
        "readings": readings, "limitations": a.limitations,
    }
