"""Identify new official tables separately from the last adopted figures."""

from datetime import date
from urllib.parse import urlsplit, parse_qs
import re

from .inputs import Page, allowed, compact, japanese_date, require, text, digest

CENSUS = {
    "人口等基本集計": "population",
    "就業状態等基本集計": "employment",
    "抽出詳細集計": "sample",
    "従業地・通学地による人口・就業状態等集計": "daytime",
    "移動人口の男女・年齢等集計": "residence",
    "移動人口の就業状態等集計": "movers-employment",
    "人口等基本集計に関する集計": "small-population",
    "就業状態等基本集計に関する集計": "small-employment",
    "従業地・通学地による人口・就業状態等集計に関する集計": "small-daytime",
    "移動人口の男女・年齢等集計に関する集計": "small-residence",
    "人口速報集計": "preliminary",
}
HOUSING = {
    "住宅及び世帯に関する基本集計": "homes",
    "住宅の構造等に関する集計": "structure",
    "土地集計": "land",
}
CONFIG = {
    "population-table-calendar": ("2025", CENSUS, "00200521"),
    "housing-table-calendar": ("2023", HOUSING, "00200522"),
    "business-table-calendar": ("2026", {}, "00200553"),
}


def permitted_table(url, survey):
    parsed = urlsplit(url)
    if parsed.netloc != "www.e-stat.go.jp" or parsed.path != "/stat-search/files":
        return False
    params = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True)
    return bool(
        set(params)
        <= {
            "page",
            "layout",
            "lid",
            "toukei",
            "tstat",
            "year",
            "stat_infid",
            *(f"tclass{i}" for i in range(1, 7)),
        }
        and all(len(v) == 1 and re.fullmatch("datalist|[0-9]{1,16}", v[0]) for v in params.values())
        and params.get("toukei", [survey]) == [survey]
        and any(k in params and params[k][0].isdigit() for k in ("lid", "tstat", "stat_infid"))
    )


def release_window(label):
    if re.fullmatch("令和[0-9]+年[0-9]+月[0-9]+日", label):
        return japanese_date(label)
    if m := re.fullmatch("令和([0-9]+)年([0-9]+)月まで", label):
        return date(2018 + int(m[1]), int(m[2]), 1).isoformat()[:7]
    require(label in {"-", "−", "各集計区分の公表後、順次公表"}, "Unexpected publication window")
    return None


def collect(read, index):
    year, topics, survey = CONFIG[read.feed_code]
    body = read(index)
    item = Page(body, index)
    if not topics:
        # Do not infer a first result from a press release or a link to the previous survey.
        require("令和8年経済センサス" in compact(text(body)), "Economic census edition changed")
        tables = {u for u, _ in item.links if permitted_table(u, survey) and allowed(u, read.roots)}
        if not tables:
            require("順次更新いたします" in text(body), "Review the new economic census catalogue")
            return year, [
                dict(
                    area="00000", period=year, key="announced", url=index, status="planned", schedule=None
                )
            ]
        return year, [
            dict(area="00000", period=year, key=digest(u), url=u, status="candidate", schedule=None)
            for u in tables
        ]
    rows = []
    for cells, links in zip(item.rows, item.row_links, strict=True):
        if not cells or compact(cells[0]) not in topics:
            continue
        key = topics[compact(cells[0])]
        tables = {u for u, _ in links if permitted_table(u, survey) and allowed(u, read.roots)}
        schedule = release_window(compact(cells[-1]))
        require(len(tables) <= 1, "New release split across tables")
        require(
            tables or not any("www.e-stat.go.jp" in u for u, _ in links), "Check unexpected table URL"
        )
        rows.append(
            dict(
                area="00000",
                period=year,
                key=key,
                url=next(iter(tables), index),
                status="candidate" if tables else "planned",
                schedule=schedule,
            )
        )
    validate_coverage(read.feed_code, rows)
    return year, rows


def validate_coverage(code, rows):
    year, topics, survey = CONFIG[code]
    keys = {r["key"] for r in rows}
    if topics:
        require(
            keys == set(topics.values()) and len(keys) == len(rows),
            "Missing or duplicated official calendar row",
        )
    else:
        require(len(rows) >= 1 and ("announced" not in keys or len(rows) == 1), "Mixed economic editions")


def validate_entry(code, row):
    from .catalog import FEEDS

    year, topics, survey = CONFIG[code]
    linked = row["status"] == "candidate"
    require(
        row["period"] == year
        and row["area"] == "00000"
        and row["status"] in ("candidate", "planned")
        and (permitted_table(row["url"], survey) if linked else row["url"] == FEEDS[code].index),
        "Publication plan confused with downloadable data",
    )
    if not topics:
        require(
            row["key"] == (digest(row["url"]) if linked else "announced") and row["schedule"] is None,
            "Unexpected economic series",
        )
    if row["schedule"] is not None:
        label = row["schedule"]
        require(
            re.fullmatch("20[0-9]{2}-[0-9]{2}(-[0-9]{2})?", label)
            and date.fromisoformat((label + "-01")[:10]).year >= int(year),
            "Bad planned date",
        )


def compare(previous, current):
    def linked(rows):
        return {r["key"] for r in rows if r["status"] == "candidate"}

    require(linked(previous) <= linked(current), "Published table link disappeared. Check the index")
