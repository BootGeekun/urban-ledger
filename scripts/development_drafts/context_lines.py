"""Short reader-facing context, with the same source keys as the full evidence."""

import re


MAX_LINE = 130


def _delta(n, unit):
    return f"{abs(n):,}{unit}{'増' if n > 0 else '減'}" if n else "増減なし"


def _flow(name, n):
    return f"{name}{'増' if n > 0 else '減'}{abs(n):,}人" if n else f"{name}増減は0人"


def _registry(data):
    dates = re.fullmatch(r"([0-9]{4})-01-01/([0-9]{4})-01-01", data.get("period") or "")
    if not dates or int(dates[2]) != int(dates[1]) + 1:
        return
    people, homes = ((data.get(k) or {}).get("delta") for k in ("population", "households"))
    if type(people) is not int or type(homes) is not int:
        return
    line = (
        f"{data['area']}全体の住民基本台帳では、{dates[1]}年1月1日から{dates[2]}年1月1日にかけて、"
        f"人口は{_delta(people, '人')}、世帯数は{_delta(homes, '世帯')}でした。"
    )
    move = data.get("movement")
    if move and move.get("year") == int(dates[1]):
        natural, social = move.get("naturalChange"), move.get("socialChange")
        if type(natural) is int and type(social) is int and natural + social == people:
            detail = f"{dates[1]}年の人口動態は{_flow('自然', natural)}、{_flow('社会', social)}です。"
            if len(line + detail) <= MAX_LINE:
                line += detail
    return line


def _compare(a, b):
    return "を上回りました" if a > b else "を下回りました" if a < b else "と同じでした"


def _station(row, years):
    # Only compare consecutive final years. The separate 2019 reference may be unavailable.
    if len(years) < 2 or int(years[-1]) != int(years[-2]) + 1:
        return
    before, latest = row["values"][-2:]
    if any(type(n) is not int or n <= 0 for n in (before, latest)):
        return
    counts = f"{years[-2]}年度に{before:,}人、{years[-1]}年度に{latest:,}人"
    trend = "増えました" if latest > before else "減りました" if latest < before else "同じでした"
    base = row["values"][years.index("2019")] if "2019" in years[:-2] else None
    if type(base) is not int or base <= 0:
        base = None
    if base is not None:
        counts = f"2019年度に{base:,}人、" + counts
        if (latest - before) * (latest - base) < 0:
            trend += "が、"
        else:
            trend = "増え、" if latest > before else "減り、" if latest < before else "同じで、"
        trend += "2019年度" + _compare(latest, base)
    prefix = "前年度より" if latest != before else "前年度と"
    line = f"{row['label']}の1日平均乗降（延べ）は{counts}。"
    result = f"{line}{prefix}{trend}（国土数値情報）。"
    if len(result) > MAX_LINE and base is not None:
        # Keep the complete station, operator and line even for long names.
        change = ["増加" if latest > n else "減少" if latest < n else "同数" for n in (before, base)]
        result = f"{line}前年度比{change[0]}、2019年度比{change[1]}（国土数値情報）。"
    return result


def _migration(n):
    return f"{abs(n):,}人の{'転入' if n > 0 else '転出'}超過" if n else "差し引き0人"


def _signal(table):
    years, rows = table.get("periods"), table.get("series")
    if (not years or not rows or not all(isinstance(y, str) and re.fullmatch("[0-9]{4}", y) for y in years)
            or any(a >= b for a, b in zip(years, years[1:]))
            or any(len(row["values"]) != len(years) for row in rows)):
        return
    units = table.get("periodKind"), table.get("unit")
    if table["kind"] == "station_passengers":
        if units == ("fiscal_year", "人/日") and len(rows) == 1:
            return _station(rows[0], years)
        return
    if units != ("year", "人") or len(rows) != 2:
        return
    # Use the levels themselves, never the year-over-year changes in table["change"].
    values = {row["label"].split("（")[0]: row["values"][-1] for row in rows}
    if not all(type(n) is int for n in values.values()):
        return
    area, year = table["area"], years[-1]
    if table["kind"] == "domestic_migration" and values.keys() == {"全年齢", "20代"}:
        return (
            f"{year}年の{area}全体の国内移動は、全年齢で{_migration(values['全年齢'])}、"
            f"20代で{_migration(values['20代'])}でした。"
            "国外との移動も含む社会増減とは集計範囲が異なります（総務省「住民基本台帳人口移動報告」）。"
        )
    if table["kind"] == "daytime" and values.keys() == {"昼間人口", "常住人口"} and min(values.values()) >= 0:
        day, residents = values["昼間人口"], values["常住人口"]
        return (
            f"国勢調査によると、{year}年の{area}全体の昼間人口は{day:,}人で、常住人口の{residents:,}人{_compare(day, residents)}。"
            "昼間人口は通勤・通学による出入りを反映し、買い物や観光による移動は含みません。"
        )


def format_lines(population, signal, daytime) -> dict[str, str]:
    """Summarize the inspected inputs in source order, without mixing places or filling gaps."""
    area = population or signal or daytime
    lines = {}
    for key, item in (("registry", population), ("activity", signal), ("daytime", daytime)):
        if not item or any(item.get(k) != area.get(k) for k in ("areaCode", "area")):
            continue
        if key == "daytime" and (item.get("kind") != "daytime" or (signal or {}).get("kind") == "daytime"):
            continue
        line = _registry(item) if key == "registry" else _signal(item)
        if line and len(line) <= MAX_LINE:
            lines[key] = line
    return lines


def _rate(before, after):
    """Percentage change for positive counts. Round half up to one decimal."""
    if before == after:
        return "増減なし"
    # Tenths of a percent, using only integers to keep rounding reproducible.
    tenths = (abs(after - before) * 2000 + before) // (2 * before)
    direction = "増" if after > before else "減"
    if not tenths:
        return "0.1%未満の" + direction
    return f"{tenths // 10}.{tenths % 10}%{direction}"


def _history(table):
    years, rows = table["periods"], table["series"]
    kind = table["kind"]
    count, gap = (2, 5) if kind == "daytime" else (3, 1)
    recent = years[-count:]
    if len(recent) < count or any(int(b) - int(a) != gap for a, b in zip(recent, recent[1:])):
        return
    values = {r["label"].split("（")[0]: r["values"][-count:] for r in rows}
    if any(type(n) is not int for window in values.values() for n in window):
        return
    if kind == "station_passengers":
        first, before, last = rows[0]["values"][-3:]
        if min(first, before, last) <= 0:
            return
        trend = (f"1日平均乗降の前年度比は、{recent[1]}年度は{_rate(first, before)}、"
                 f"{recent[2]}年度は{_rate(before, last)}でした。")
        if "2019" in years[:-2]:
            base = rows[0]["values"][years.index("2019")]
            if type(base) is int and base > 0:
                trend += f"{recent[2]}年度は2019年度比で{_rate(base, last)}です。"
        return trend
    if kind == "domestic_migration":
        counts = "、".join(f"{y}年は{_migration(n)}" for y, n in zip(recent, values["20代"], strict=True))
        return f"{table['area']}全体で、20代の国内移動は{counts}でした。"
    if kind == "daytime" and min(min(nums) for nums in values.values()) >= 0:
        day0, day = values["昼間人口"]
        night0, night = values["常住人口"]
        comparison = (f"昼間人口が常住人口を{abs(day - night):,}人{'上回' if day > night else '下回'}りました"
                      if day != night else "昼間人口と常住人口の差は0人です")
        return (f"国勢調査の{recent[0]}年から{recent[1]}年にかけて、昼間人口は{_delta(day - day0, '人')}、"
                f"常住人口は{_delta(night - night0, '人')}でした。{recent[1]}年は{comparison}。")


def format_trends(signal, daytime=None):
    """Optional comparisons accompany a validated, dated note for that exact source."""
    checked = format_lines(None, signal, daytime)
    notes = {}
    for key, table in (("activity", signal), ("daytime", daytime)):
        if key in checked:
            note = _history(table)
            if note and len(note) <= MAX_LINE:
                notes[key] = note
    return notes
