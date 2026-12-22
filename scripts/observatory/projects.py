"""Discover documents on approved indexes. A signal is not an accepted project or a date of opening."""

from datetime import date
from hashlib import sha256
import json
import re
from urllib.parse import urljoin

from .announcements import hints
from .inputs import Page, allowed, compact, digest, japanese_date, require


SIGNS = {
    "delay": r"延期|見直し|遅延|工期延長|延伸時期",
    "withdrawal": r"中止|断念|撤回|白紙|取(り)?やめ",
    "start": r"着工|起工|整備に着手|工事開始",
    "authorization": r"計画決定|都市計画|事業認可|再開発組合|準備組合",
    "completion": r"竣工|開業|供用開始|開通|完成",
    "planning": r"再開発|建替え|まちづくり|開発計画|拠点整備|複合施設|新駅|駅前広場|延伸計画",
}
SITE = re.compile(
    r"再開発|地区|計画|駅|路線|延伸|複合|建設|商業|歩行者|住宅|オフィス|物流施設|マンション|街区|街づくり|建替|まちづくり|工事|公園|ビル"
)
FOREIGN = re.compile(
    r"海外|ベトナム|タイ王国|米国|アメリカ|ロンドン|シドニー|オーストラリア|フィリピン|インドネシア|英国|シンガポール|ニューヨーク|バンコク|インドで|台湾|マレーシア"
)


def signals(items, read):
    found, dates = {}, set()
    for day, url, title in items:
        dates.add(date.fromisoformat(day).isoformat())
        clean = compact(title)
        tags = sorted(name for name, pattern in SIGNS.items() if re.search(pattern, clean))
        if not tags or FOREIGN.search(clean) or not SITE.search(clean) or not allowed(url, read.roots):
            continue
        key = sha256(url.encode()).hexdigest()
        row = {
            "key": key,
            "area": "publisher",
            "period": day,
            "url": url,
            "titleHash": digest(clean),
            "review": hints(clean, day),
            "signals": tags,
            "status": "candidate",
        }
        require(key not in found or found[key] == row, "One announcement has conflicting dates or text")
        found[key] = row
    require(dates, "Missing release dates on the approved news index")
    through = max(dates)
    # Do not infer withdrawal when old releases roll off an index.
    return through, [r for r in found.values() if int(r["period"][:4]) >= int(through[:4]) - 1]


def tokyu(read, index):
    releases = json.loads(read(index))["items"]
    return signals(
        (
            (japanese_date(r["date_display"]), urljoin(index, r["url"]), r["title"])
            for r in releases
            if r.get("url") and r.get("date_display")
        ),
        read,
    )


def mitsubishi(read, index):
    releases = json.loads(read(index))
    return signals(
        (
            (date.fromisoformat(r["published"]).isoformat(), urljoin(index, r["link"]), r["title"])
            for r in releases
            if r.get("lang") == "jp" and r.get("link")
        ),
        read,
    )


def archives(read, index, host_pattern):
    # A January release page can be empty. Retain the preceding year while the new one fills.
    year, url = max(
        (int(m[1]), url)
        for url, _ in read.page(index).links
        if allowed(url, read.roots) and (m := host_pattern.fullmatch(url))
    )
    current = read.page(url)
    older = {
        u
        for u, _ in current.links
        if allowed(u, read.roots) and (m := host_pattern.fullmatch(u)) and int(m[1]) == year - 1
    }
    require(len(older) == 1, "Review the archive rollover or missing prior calendar year")
    return [(year, current), (year - 1, read.page(older.pop()))]


def mitsui(read, index):
    items = []
    for year, page in archives(
        read, index, re.compile(r"https://www[.]mitsuifudosan[.]co[.]jp/corporate/news/(20[0-9]{2})/")
    ):
        for url, title in page.links:
            m = re.search(r"/corporate/news/" + str(year) + r"/(\d{2})(\d{2})(?:_\w+)?/", url)
            if m and title:
                items.append((f"{year}-{m[1]}-{m[2]}", url, title))
    return signals(items, read)


def ur(read, index):
    items = []
    for year, page in archives(
        read, index, re.compile(r"https://www[.]ur-net[.]go[.]jp/produce/news/(20[0-9]{2})[.]html")
    ):
        for url, title in page.links:
            m = re.search(r"ur" + str(year) + r"_press_(\d{2})(\d{2})", url)
            if m and title:
                items.append((f"{year}-{m[1]}-{m[2]}", url, title))
    return signals(items, read)


def metro(read, index):
    rows = []
    for line in ("namboku", "yurakucho"):
        files = []
        url = index + line + "/progress.html"
        for link, title in read.page(url).links:
            if not (m := re.search(r"工事進捗のお知らせ\((20\d\d)年(\d{1,2})月時点\)", compact(title))):
                continue
            month = date(int(m[1]), int(m[2]), 1).isoformat()[:7]
            require(
                link == index + line + "/pdf/progress/" + month.replace("-", "/") + ".pdf",
                "Metro PDF date changed",
            )
            files.append((month, link))
        require(files and len(set(files)) == len(files), "Missing or duplicate engineering reports")
        for month, link in sorted(files, reverse=True)[:2]:
            data = read(link)
            require(data.startswith(b"%PDF-") and b"%%EOF" in data[-1024:], "Invalid transit PDF")
            rows.append(
                {
                    "area": "corridor",
                    "key": line,
                    "period": month,
                    "url": link,
                    "documentSha256": sha256(data).hexdigest(),
                    "status": "progress-document",
                }
            )
    return max(r["period"] for r in rows), rows


class FilingPage(Page):
    """Match the fiscal year and statute on the destination, even on a blank table."""

    def __init__(self, body, url, heading):
        self.headings, self.paragraphs = [], []
        self.block, self.fragments = None, []
        super().__init__(body, url)
        require(self.headings == [heading], "Check filing year and statute on the annual page")

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        if tag in ("h1", "p"):
            self.block, self.fragments = tag, []
        if tag in ("script", "style", "template") or "hidden" in dict(attrs):
            self.block = None

    def handle_data(self, data):
        super().handle_data(data)
        if self.block:
            self.fragments.append(data)

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if tag == self.block:
            dest = self.headings if tag == "h1" else self.paragraphs
            dest.append(compact("".join(self.fragments)))
            self.block = None


def filing_rows(lines, url, year, kind):
    # A single year's page can switch from split to combined columns halfway down.
    from .inputs import columns

    indices = None
    for row in lines:
        labels = [compact(field) for field in row]
        if not any(labels):
            continue
        if "届出日" in labels:
            split = "店舗の名称" in labels
            headings = (["店舗の名称", "店舗の所在地"] if split else ["店舗の名称・所在地"]) + ["届出日"]
            if kind == "below-threshold":
                headings.append("基準面積以下となる日")
            indices = columns(row, headings)
            continue
        require(indices is not None and max(indices) < len(row), "Store filing header changed")
        fields = [row[i] for i in indices]
        if split:
            name, location = (compact(c) for c in fields[:2])
        else:
            name, location = [compact(x) for x in fields[0].splitlines() if compact(x)]
        stamp = japanese_date(fields[2 if split else 1])
        city = re.match(r"^(.+?[市町村])", location)
        require(
            city and name and date(year, 4, 1) <= date.fromisoformat(stamp) < date(year + 1, 4, 1),
            "Unclear Osaka filing period or municipality",
        )
        yield {
            "key": digest([kind, stamp, name, location]),
            "area": "27000",
            "period": stamp,
            "jurisdiction": city[1],
            "filing": kind,
            "url": url,
            "effectiveDate": japanese_date(fields[-1]) if kind == "below-threshold" else None,
        }
    require(indices is not None, "Missing official filing table")


def filing_years(links):
    # Read the announced fiscal years independently of the link format. A new URL
    # layout must not roll the two-year window back to the still readable archive.
    return {
        2018 + int(match[1])
        for _, label in links
        if (match := re.match(r"令和([1-9][0-9]?)年度(?:新設|変更|廃止|$)", compact(label)))
    }


def stores(read, index):
    by_year = {}
    links = read.page(index).links
    latest = max(filing_years(links))
    for u, label in links:
        if m := re.search(r"/(\d{2})-(5-1|6-2|6-5)\.html$", u):
            year = 2018 + int(m[1])
            require(f"令和{year - 2018}年度" in compact(label), "Check Osaka filing year")
            urls = by_year.setdefault(year, {})
            require(urls.setdefault(m[2], u) == u, "Duplicate index locations")
    rows = []
    for year in [latest, latest - 1]:
        require(len(by_year.get(year, {})) == 3, "Missing notice type on Osaka index")
        for law, kind, title in (
            ("5-1", "new-notice", "新設(5条1項関係)"),
            ("6-2", "change-notice", "変更(6条2項関係)"),
            ("6-5", "below-threshold", "廃止(6条5項関係)"),
        ):
            url = by_year[year][law]
            page = FilingPage(read(url), url, f"令和{year - 2018}年度{title}届出状況")
            # The prefecture can publish an empty placeholder row, but a header
            # alone does not establish that the table body was present.
            require(len(page.rows) > 1, "Missing annual Osaka filing table body")
            rows.extend(filing_rows(page.rows, url, year, kind))
    return max(r["period"] for r in rows), rows


SAKAI_WARDS = ("堺区", "中区", "東区", "西区", "南区", "北区", "美原区")
FILING_TAGS = {
    "rebuild": r"建て替え|建替",
    "resize": r"店舗面積|面積縮小",
    "demolish": r"取り壊し|取壊し|解体",
}


def sakai_stores(read, index):
    """Use the filing year for inclusion and the separately recorded date only as the declared date."""
    from .inputs import columns

    links = read.page(index).links
    root = urljoin(index, "./")
    annual = {}
    years = set()
    notices = {"shinsetsu": "新設の届出(法第5条第1項関係)", "haishi": "廃止の届出(法第6条第5項関係)"}
    for slug, law in notices.items():
        href = root + slug + "/index.html"
        require(any(h == href and law in compact(title) for h, title in links), "Check filing statute")
        filing_links = read.page(href).links
        years.update(filing_years(filing_links))
        for url, label in filing_links:
            if m := re.fullmatch(
                re.escape(root + slug + "/") + r"r([1-9][0-9]?)_" + slug + r"/index[.]html", url
            ):
                y = int(m[1])
                require(
                    f"令和{y}年度" in compact(label) and law in compact(label), "Check the filing date"
                )
                prior = annual.setdefault(2018 + y, {}).setdefault(slug, url)
                require(prior == url, "Duplicate store filing list")
    newest = max(years)
    result = []
    for year in (newest - 1, newest):
        require(annual.get(year, {}).keys() == notices.keys(), "Missing annual Sakai filing page")
        for slug, url in annual[year].items():
            new = slug == "shinsetsu"
            kind = "new-notice" if new else "cessation-notice"
            page = FilingPage(read(url), url, f"令和{year - 2018}年度{notices[slug]}について")
            empty = any(p.rstrip("。") == "今年度の届出はございません" for p in page.paragraphs)
            require(empty != bool(page.rows), "Missing or contradictory filing details")
            if empty:
                continue
            header, *entries = page.rows
            require(entries, "Filing details missing")
            names = ["店舗名称(所在地)", "届出日", "新設日" if new else "廃止日"] + (
                [] if new else ["備考"]
            )
            positions = columns(header, names)
            for row in entries:
                name, stamp, listed, *remarks = [compact(row[i]) for i in positions]
                district = re.findall(r"\((?:堺市)?(" + "|".join(SAKAI_WARDS) + ")", name)
                stamp = japanese_date(stamp)
                require(
                    len(district) == 1
                    and date(year, 4, 1) <= date.fromisoformat(stamp) < date(year + 1, 4, 1),
                    "Check filing year or ward",
                )
                evidence = sorted(
                    tag
                    for tag, pattern in FILING_TAGS.items()
                    if remarks and re.search(pattern, remarks[0])
                )
                result.append(
                    dict(
                        key=digest([kind, stamp, name]),
                        area="27140",
                        period=stamp,
                        ward=district[0],
                        filing=kind,
                        listedDate=japanese_date(listed),
                        url=url,
                        signals=evidence,
                    )
                )
    return max(r["period"] for r in result), result
