"""Explain age composition and a plan residual, keeping dates and denominators separate."""


def change(n):
    return f"{abs(n):,}人" + ("増" if n > 0 else "減") if n else "横ばい"


def share_text(totals, ones):
    old, new = totals["waitingBefore"], totals["waitingAfter"]
    previous, current = ones["waitingBefore"], ones["waitingAfter"]
    if previous == current == 0:
        return ""
    # A single person can move a small share from 0% to 100%. Give the actual
    # counts regardless of whether the base supports a numerical comparison.
    text = f"1歳の待機は{previous:,}人から{current:,}人に"
    if previous < current and min(old, new) >= 5:
        a, b = previous / old * 100, current / new * 100
        if round(a, 1) > round(b, 1):
            return text + f"増えましたが、待機全体に占める割合は{a:.1f}％から{b:.1f}％に下がりました。"
        if a > 50 and b > 50:
            return text + f"増えました。待機全体の過半を前年から占めています（{a:.1f}％から{b:.1f}％）。"
    if previous == current:
        return f"1歳の待機は両年とも{current:,}人です。"
    return text + ("増えました。" if previous < current else "減りました。")


def allocation_text(now):
    all_gap = now["allApplicants"] - now["allCapacity"]
    band_gap = now["applicantsAfter"] - now["capacityAfter"]
    if band_gap > 0 and all_gap < 0:
        return (f"全年齢では定員が申込者を{-all_gap:,}人上回る一方、"
                f"1・2歳では申込者が定員を{band_gap:,}人上回っています。")
    if band_gap < 0 and now["waitingOne"]:
        return (f"1・2歳では定員が申込者を{-band_gap:,}人上回っても、1歳で待機が出ています。"
                "年齢をまとめた定員と、実際に通える園での受け入れに差が出る場面です。")
    if band_gap > 0:
        return f"1・2歳では申込者が定員を{band_gap:,}人上回っています。"
    if not band_gap:
        return "1・2歳を合計した申込者と定員は同数です。"
    return f"1・2歳の定員は同じ年齢の申込者より{-band_gap:,}人多く、1歳の待機は0人です。"


def reading(name, year, ages, totals, ones, plan, actual):
    flag = "（暫定）" if totals.get("provisional") else ""
    previous_date = "前年同日（暫定）" if totals.get("previousProvisional") else "前年同日"
    date = f"{year}年4月1日{flag}"
    prev, current = totals["waitingBefore"], totals["waitingAfter"]
    title = f"保育の待機は{prev:,}人から{current:,}人へ"
    if ones["waitingChange"] > 0 and ones["waitingChange"] * 2 >= totals["waitingChange"]:
        title = f"1歳の待機は{ones['waitingBefore']:,}人から{ones['waitingAfter']:,}人へ"
    summary = (
        f"{name}の{date}の保育申込者は{previous_date}より{totals['applicantsChange']:,}人増え、"
        f"待機児童は{prev:,}人から{current:,}人になりました。"
        f"同じ年の1月1日時点で0〜14歳人口は前年より{-ages['age0To14Change']:,}人減っています。"
    )
    body = share_text(totals, ones)
    if actual:
        # "applicants" is actual demand including continuing children. A forecast
        # miss is neither a count of rejected applications nor open positions.
        prior = actual["priorApplicants"]
        estimate = actual["applicantsBefore"]
        observed = actual["applicantsAfter"]
        forecast = (f"前年の{prior:,}人から{estimate:,}人に" + ("減る" if estimate < prior else "増える")
                    if estimate != prior else f"前年と同じ{prior:,}人の")
        outcome = "減りました" if observed < prior else "増えました" if observed > prior else "と前年並みでした"
        body += (
            f"{year}年4月の1・2歳の申込者は、{forecast}見込みでした。"
            f"実際は{observed:,}人{'' if observed == prior else 'に'}{outcome}（見込み比{actual['applicantsChange']:+,}人）。"
            f"利用定員は計画{actual['capacityBefore']:,}人、実績{actual['capacityAfter']:,}人です。"
        )
        follow = allocation_text(actual)
    else:
        body += (f"0〜4歳の人口は前年から{change(ages['age0To4Change'])}、"
                 f"1歳の保育申込者は{change(ones['applicantsChange'])}です。")
        other = totals["waitingChange"] - ones["waitingChange"]
        follow = f"1歳以外の待機は合わせて{change(other)}です。"
    if plan:
        follow += (f"{plan['target']}年4月の1・2歳については、{plan['fromEdition']}年度版から"
                   f"{plan['toEdition']}年度版への見直しで、申込見込みは{change(plan['bandApplicantsChange'])}、"
                   f"定員計画は{change(plan['bandCapacityChange'])}です。")
    caution = ("保育申込者には在園児を含みます。待機は4月1日時点の人数です。"
               "申込者と利用定員の差は空き枠や待機人数を表しません。")
    if not plan:
        caution += "将来の計画は同じ時点・年齢別に照合できるまで比較を保留しています。"
    return summary, caution, (title, body, follow)
