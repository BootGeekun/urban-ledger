"""Discovery from Osaka City and Prefecture's official public registers."""

from datetime import date
from hashlib import sha256
import re
import subprocess
import unicodedata
from urllib.parse import urljoin, urlsplit

from lxml import html

from discovery_validation import DiscoveryReason as Reason, DiscoveryValidationError


CITY_EIA = "osaka-city-eia"
PREF_EIA = "osaka-pref-eia"
PLANNING = "osaka-city-planning-inspections"
SOURCES = {
    CITY_EIA: {
        "url": "https://www.city.osaka.lg.jp/kankyo/page/0000011055.html",
        "project": "環境影響評価手続き実施事業一覧", "publisher": "大阪市", "areaCodes": ["27100"],
    },
    PREF_EIA: {
        "url": "https://www.pref.osaka.lg.jp/o120070/kankyohozen/assess/jigyou.html",
        "project": "環境アセスメント対象事業一覧", "publisher": "大阪府", "areaCodes": ["27000"],
    },
    PLANNING: {
        "url": "https://www.city.osaka.lg.jp/toshikeikaku/page/0000444122.html",
        "project": "地区計画等原案及び都市計画案の縦覧", "publisher": "大阪市", "areaCodes": ["27100"],
    },
}
PREF_TABLES = {
    "法律対象事業の表": ("law", ("配慮書受理", "方法書受理", "準備書受理", "評価書受理")),
    "条例対象事業の表": ("ordinance", ("方法書受理", "準備書受理", "評価書受理")),
    "要綱対象事業(本則)の表": ("guideline", ("評価書受理",)),
    "要綱対象事業(都市計画)の表": ("guideline-planning", ("大阪府都市計画地方審議会",)),
}
CITY_DOCUMENTS = {
    "配慮書": "計画段階環境配慮書",
    "方法書": "環境影響評価方法書",
    "準備書": "環境影響評価準備書",
    "評価書": "環境影響評価書",
}
PLANNING_TYPES = {
    "draft": ("地区計画等原案縦覧のお知らせ", "過去の地区計画等原案の縦覧"),
    "proposal": ("都市計画案縦覧のお知らせ", "過去の都市計画案の縦覧"),
}
PLANNING_PRESS_PATH = r"/hodoshiryo/toshikeikaku/[0-9]{10}\.html"
ZERO_INSPECTIONS = "現在、縦覧を行っている案件はありません。"
ZERO_ROWS = {"対象事業はありません。", "該当する事業はありません。", "該当なし"}
ERA_DATE = r"(?:令和|平成|昭和)(?:元|[0-9]{1,2})年?\s*[0-9]{1,2}月(?:\s*[0-9]{1,2}日)?"
FULL_DATE = rf"(?:{ERA_DATE}|[0-9]{{4}}年\s*[0-9]{{1,2}}月\s*[0-9]{{1,2}}日)"


def norm(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))


def text(element):
    return " ".join(element.text_content().split())


def unique(items, field):
    if len(items) != 1:
        raise ValueError(f"{field}を一意に確認できません")
    return items[0]


def date_value(value):
    cleaned = norm(value)
    match = re.fullmatch(r"(?:(令和|平成|昭和)(元|[0-9]{1,2})年?|([0-9]{4})年)([0-9]{1,2})月(?:([0-9]{1,2})日)?", cleaned)
    if not match:
        raise ValueError(f"日付を確認できません: {value}")
    era, era_year, year, month, day = match.groups()
    if era:
        year = {"令和": 2018, "平成": 1988, "昭和": 1925}[era] + (1 if era_year == "元" else int(era_year))
    result = date(int(year), int(month), int(day or 1)).isoformat()
    return result if day else result[:7]


def page(body):
    body.decode("utf-8-sig")
    return html.fromstring(body, parser=html.HTMLParser(encoding="utf-8"))


def content(source, root):
    selector = "tmp_contents" if source == PREF_EIA else "mol_contents"
    return unique(root.xpath(f'//*[@id="{selector}"]'), "公式ページの本文")


def source_url(base, href, path_pattern):
    # Keep fetch candidates on the expected publisher and content path.
    href = href.strip()
    url = urljoin(base, href)
    parts = urlsplit(url)
    if parts.netloc == "www.city.osaka.lg.jp":
        parts = parts._replace(path=parts.path.replace("/page/cmsfiles/", "/cmsfiles/", 1))
    if (parts.scheme != "https" or parts.netloc != urlsplit(base).netloc or parts.query
            or not re.fullmatch(path_pattern, parts.path)):
        return None
    return parts._replace(fragment="").geturl()


def rows_of(table):
    return table.xpath("./tr|./thead/tr|./tbody/tr")


def data_rows(table, count, report_kind=None):
    rows = rows_of(table)[1:]
    if len(rows) == 1 and len(rows[0]) == 1:
        cell = rows[0][0]
        if cell.get("colspan") == str(count) and norm(text(cell)) in ZERO_ROWS:
            return []
    if not rows:
        raise ValueError("対象事業の行も該当なしの記載もありません")
    for row in rows:
        transfer = (report_kind == "ordinance" and len(row) == count - 3 and row[-1].get("colspan") == "4"
                    and "堺市アセス条例に引き継がれました" in text(row[-1]))
        if (not transfer and len(row) != count) or any(cell.get("rowspan", "1") != "1" for cell in row):
            raise ValueError("環境影響評価一覧の列構成が変わりました")
        yield row, transfer


def comparison_scale(kind, header, row):
    """Keep only a single stated length or daily capacity. Preserve the original unit."""
    if kind == "city":
        value = text(row[4])
        if text(row[3]) == "道路":
            pattern = r"長さ[0-9]+(?:\.[0-9]+)?キロメートル"
        elif text(row[3]).startswith("廃棄物処理施設"):
            pattern = r"処理能力(?:一|1)日あたり[0-9]+トン"
        else:
            return None
    elif (kind in {"guideline", "guideline-planning"} and header.count("事業概要") == 1
          and header.index("事業概要") < len(row)):
        value = text(row[header.index("事業概要")])
        pattern = (r"道路の建設(?:[0-9]+車線、)?延長[0-9]+(?:\.[0-9]+)?キロメートル"
                   r"|廃棄物処理施設の建設処理能力(?:一|1)日あたり[0-9]+トン")
    else:
        return None
    return value if re.fullmatch(pattern, norm(value)) else None


def eia_records(source, root):
    body = content(source, root)
    base = SOURCES[source]["url"]
    tables = body.xpath(".//table")
    if source == CITY_EIA:
        headers = ["番号", "事業名称", "事業計画地", "種類", "規模"]
        selected = [(unique([t for t in tables if rows_of(t)
                             and [norm(text(c)) for c in rows_of(t)[0]] == headers], "大阪市の事業一覧"), "city", ())]
        detail_pattern = r"/kankyo/page/[0-9]+\.html"
    else:
        selected = []
        for caption, (kind, stages) in PREF_TABLES.items():
            table = unique([t for t in tables if t.xpath("./caption") and norm(text(t.xpath("./caption")[0])) == caption], caption)
            selected.append((table, kind, stages))
        detail_pattern = r"/o120070/kankyohozen/assess/[^/]+\.html"

    results = []
    for table, kind, stages in selected:
        header = [norm(text(cell)) for cell in rows_of(table)[0]]
        if source == PREF_EIA and (header[:2] != ["番号", "事業名"] or header.count("番号") != 1
                                   or any(header.count(stage) != 1 for stage in stages)):
            raise ValueError("大阪府のアセス一覧の列名が変わりました")
        for row, transfer in data_rows(table, len(header), kind):
            number, title = norm(text(row[0])), text(row[1])
            if not re.fullmatch(r"[0-9]+", number) or not title:
                raise ValueError("事業番号または事業名が確認できません")
            item = {"id": f"{kind}-{number}", "title": title}
            if scale := comparison_scale(kind, header, row):
                item["scaleNote"] = scale
            urls = {source_url(base, href, detail_pattern) for href in row[1].xpath(".//a/@href")} - {None, base}
            if urls:
                url = unique(list(urls), "案件詳細リンク")
                item.update(url=url, trackUrl=url)
            if source == CITY_EIA:
                item.update(location=text(row[2]), projectType=text(row[3]))
            else:
                item["assessmentCategory"] = kind
                stage_dates = {}
                for stage in stages:
                    index = header.index(stage)
                    if transfer and index >= len(row) - 1:
                        continue
                    raw = text(row[index])
                    if norm(raw) not in {"", "-", "―", "－"}:
                        stage_dates[stage] = date_value(raw)
                if stage_dates:
                    item["stageDates"] = stage_dates
                if "事業の種類" in header:
                    item["projectType"] = text(row[header.index("事業の種類")])
            results.append(item)
    return results


def planning_item(kind, title, start, end, url=None):
    start, end = date_value(start), date_value(end)
    if len(start) != 10 or len(end) != 10 or end < start or not title:
        raise ValueError("縦覧の件名または開始・終了日が不正です")
    identity = sha256(norm(title).encode()).hexdigest()[:24]
    item = {"id": f"{kind}-{start}-{identity}", "title": title,
            "inspectionType": kind, "startsOn": start, "endsOn": end}
    if url:
        item["url"] = url
    return item


def pdf_text(body):
    if not body.startswith(b"%PDF-"):
        raise ValueError("過去の縦覧資料はPDFではありません")
    proc = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", "-", "-"],
                          input=body, capture_output=True, timeout=30, check=False)
    if proc.returncode:
        raise ValueError("過去の縦覧PDFから文字を抽出できません")
    return proc.stdout.decode("utf-8")


def past_inspections(kind, label, body):
    document = pdf_text(body)
    if norm(label) not in norm(document) or "縦覧期間" not in norm(document):
        raise ValueError("過去の縦覧PDFの見出しが確認できません")
    result = []
    parts = []
    start = end = None
    ended = False
    for raw_line in document.splitlines():
        line = unicodedata.normalize("NFKC", raw_line).strip()
        if not line or norm(line) in {norm(label), "件名縦覧期間"}:
            continue
        match = re.fullmatch(rf"(.*?)\s*({FULL_DATE})\s*(から|まで)?", line)
        if match and match[3] == "から":
            if start:
                if not ended:
                    raise ValueError("縦覧PDFで開始日に対応する終了日がありません")
                result.append(planning_item(kind, "".join(parts), start, end))
            parts = [match[1]]
            start, end, ended = match[2], None, False
        elif match:
            if not start or end:
                raise ValueError("縦覧PDFの終了日が重複しました")
            parts.append(match[1])
            end, ended = match[2], match[3] == "まで"
        elif line == "まで" and end and not ended:
            ended = True
        elif start:
            parts.append(line)
        else:
            raise ValueError("縦覧PDFの表に読み取れない行があります")
    if not start or not ended:
        raise ValueError("過去の縦覧PDFから完結したデータを取得できません")
    result.append(planning_item(kind, "".join(parts), start, end))
    return result


def press_section(body, heading):
    """Use a single numbered heading, stopping at the next heading."""
    elements = list(body)
    pattern = rf"(?:[0-9]+\.)?{re.escape(heading)}"
    indexes = [i for i, node in enumerate(elements)
               if any(re.fullmatch(pattern, norm(text(h))) for h in node.xpath("self::h4|./h4"))]
    if len(indexes) != 1:
        raise DiscoveryValidationError(Reason.OSAKA_NOTICE_LAYOUT)
    index = indexes[0]
    result = []
    for node in elements[index + 1:]:
        if node.xpath("self::h2|self::h3|self::h4|self::h5|./h2|./h3|./h4|./h5"):
            break
        if node.tag != "a":
            result.append(node)
    return result


def proposal_press_fields(body):
    try:
        root = page(body)
        title = norm(text(unique(root.xpath("//h1"), "報道発表の見出し")))
    except ValueError as error:
        raise DiscoveryValidationError(Reason.OSAKA_NOTICE_LAYOUT) from error
    if not re.fullmatch(r"報道発表資料大阪(?:市)?都市計画案の公衆縦覧及び意見書の受付を実施します。?", title):
        raise DiscoveryValidationError(Reason.OSAKA_NOTICE_LAYOUT)
    try:
        main = content(PLANNING, root)
    except ValueError as error:
        raise DiscoveryValidationError(Reason.OSAKA_NOTICE_LAYOUT) from error
    names = press_section(main, "都市計画案の名称")
    titles = [text(p) for node in names for p in node.xpath("self::p|.//p") if text(p)]
    if len(titles) != 1:
        raise DiscoveryValidationError(Reason.OSAKA_NAME)
    title = titles[0]
    periods = press_section(main, "縦覧期間及び縦覧場所")
    lines = [norm(text(p)) for node in periods for p in node.xpath("self::p|self::li|.//p|.//li")]
    ranges = [line for line in lines if line.startswith("縦覧期間:")]
    if len(ranges) != 1:
        raise DiscoveryValidationError(Reason.OSAKA_PERIOD)
    raw = ranges[0]
    weekday = r"(?:\([月火水木金土日](?:曜日)?\))?"
    match = re.fullmatch(rf"縦覧期間:({FULL_DATE}){weekday}から({FULL_DATE}){weekday}まで", raw)
    if not match:
        raise DiscoveryValidationError(Reason.OSAKA_PERIOD)
    return root, title, *match.groups()


def linked_proposal(section, base, get):
    """Support the verified single-proposal listing layout; never guess a date."""
    paragraphs = [p for node in section for p in node.xpath("self::p|.//p") if text(p)]
    labels = [i for i, p in enumerate(paragraphs) if norm(text(p)) == "都市計画案の名称"]
    if len(labels) != 1 or labels[0] != len(paragraphs) - 2:
        raise DiscoveryValidationError(Reason.OSAKA_NAME)
    label = labels[0]
    title = text(paragraphs[label + 1])
    notice_label = r"大阪(?:市)?都市計画案の公衆縦覧及び意見書の受付を実施します。?"
    links = []
    for node in section:
        for anchor in node.xpath("self::a[@href]|.//a[@href]"):
            # A second official planning press URL is ambiguous evidence, even
            # if the CMS changes its label or uses a list instead of paragraphs.
            # This identifies candidates only; source_url still validates fetches.
            if re.fullmatch(notice_label, norm(text(anchor))):
                links.append(anchor)
                continue
            try:
                parts = urlsplit(urljoin(base, anchor.get("href").strip()))
            except ValueError:
                continue
            if parts.netloc == urlsplit(base).netloc and re.fullmatch(PLANNING_PRESS_PATH, parts.path):
                links.append(anchor)
    if len(links) != 1 or not re.fullmatch(notice_label, norm(text(links[0]))):
        raise DiscoveryValidationError(Reason.OSAKA_NOTICE_LINK)
    url = source_url(base, links[0].get("href"), PLANNING_PRESS_PATH)
    if not url:
        raise DiscoveryValidationError(Reason.OSAKA_NOTICE_LINK)
    _, confirmed_title, start, end = proposal_press_fields(get(url))
    if norm(title) != norm(confirmed_title):
        raise DiscoveryValidationError(Reason.OSAKA_IDENTITY)
    try:
        return planning_item("proposal", title, start, end, url)
    except ValueError as error:
        raise DiscoveryValidationError(Reason.OSAKA_PERIOD) from error


def active_inspections(kind, section, base, get):
    content_text = norm(" ".join(text(block) for block in section))
    if content_text == ZERO_INSPECTIONS:
        return []
    if ZERO_INSPECTIONS in content_text:
        raise DiscoveryValidationError(Reason.OSAKA_ACTIVE_LAYOUT)
    items = []
    for block in section:
        for row in block.xpath("self::table//tr[td]|.//table//tr[td]"):
            cells = row.xpath("./td")
            values = [text(c) for c in cells]
            dates = re.findall(FULL_DATE, unicodedata.normalize("NFKC", " ".join(values[1:])))
            if not values or len(dates) != 2:
                raise ValueError("現行縦覧の行から期間を確認できません")
            hrefs = cells[0].xpath(".//a/@href")
            url = source_url(base, hrefs[0], rf"(?:/toshikeikaku/page/[0-9]+\.html|{PLANNING_PRESS_PATH})") if len(hrefs) == 1 else None
            items.append(planning_item(kind, values[0], *dates, url))
    if items:
        if any(norm(text(p)) == "都市計画案の名称" for block in section for p in block.xpath("self::p|.//p")):
            raise DiscoveryValidationError(Reason.OSAKA_ACTIVE_LAYOUT)
        return items
    if kind == "proposal":
        return [linked_proposal(section, base, get)]
    raise DiscoveryValidationError(Reason.OSAKA_ACTIVE_LAYOUT)


def planning_records(root, get):
    elements = list(content(PLANNING, root))
    base = SOURCES[PLANNING]["url"]
    candidates = []
    for kind, (active_label, archive_label) in PLANNING_TYPES.items():
        index = unique([i for i, node in enumerate(elements) if node.xpath("./h2[normalize-space()=$label]", label=active_label)], active_label)
        section = []
        for node in elements[index + 1:]:
            if node.xpath("./h2|./h3"):
                break
            if node.tag != "a":
                section.append(node)
        active = active_inspections(kind, section, base, get)
        links = root.xpath('//*[@id="mol_contents"]//a[contains(normalize-space(.), $label)]/@href', label=archive_label)
        archive = source_url(base, unique(links, archive_label), r"/toshikeikaku/cmsfiles/contents/0000444/444122/[^/]+\.pdf")
        if not archive:
            raise ValueError("過去の縦覧PDFの公式リンクを確認できません")
        archived = {
            item["id"]: {**item, "archiveIndexUrl": archive}
            for item in checked(past_inspections(kind, archive_label, get(archive)))
        }
        for item in checked(active):
            archived[item["id"]] = {**archived.get(item["id"], {}), **item}
        candidates.extend(archived.values())
    return candidates


def checked(items):
    seen = set()
    for item in items:
        if item["id"] in seen:
            raise ValueError(f"重複した案件識別子: {item['id']}")
        seen.add(item["id"])
    return sorted(items, key=lambda item: item["id"])


def collect(source, get):
    """Read one official register and return stable source-local project identifiers."""
    root = page(get(SOURCES[source]["url"]))
    titles = root.xpath("//h1")
    if len(titles) != 1 or norm(text(titles[0])) != norm(SOURCES[source]["project"]):
        raise ValueError("対象一覧のページ見出しを確認できません")
    return checked(planning_records(root, get) if source == PLANNING else eia_records(source, root))


def city_submission_dates(section):
    """Keep the city's submissions and dispatches separate from prefectural receipts."""
    groups = {}
    active, blocks = False, None
    for node in section:
        if node.xpath("self::h2|./h2"):
            active, blocks = norm(text(node)) == "手続きの実施状況", None
        elif node.xpath("self::h3|./h3"):
            blocks = []
            if active:
                groups.setdefault(norm(text(node)), []).append(blocks)
        elif blocks is not None:
            # Some method sections have an empty in-page anchor before the text.
            if node.tag == "a" and node.get("class") == "mol_anchor_name" and not text(node):
                continue
            blocks.append(node)

    dates = {}
    for stage, document in CITY_DOCUMENTS.items():
        matches = groups.get(stage + "手続き", [])
        if len(matches) != 1 or not matches[0]:
            continue
        blocks = matches[0]
        first = blocks[0]
        if first.get("class") != "mol_textblock" or sum(
                len(re.findall(r"(?:提出|送付):", norm(text(block)))) for block in blocks) != 1:
            continue
        # Only the first list item identifies the document. The remaining lines
        # can contain notice, inspection and opinion dates for the same stage.
        # Inline markup may qualify a date (e.g. an emphasized 予定); only <br> ends a line.
        nodes = first.xpath("./*[1][self::ul]/li[1]//text()|./*[1][self::ul]/li[1]//br")
        parts = "".join(norm(s) if isinstance(s, str) else "\n" for s in nodes).splitlines()
        if len(parts) < 2 or parts[0] != document or not norm(text(first)).startswith(document):
            continue
        line = re.fullmatch(rf"(提出|大阪府へ提出|送付):({FULL_DATE})", parts[1])
        if not line or not line[2].endswith("日"):
            continue
        try:
            dates[stage + line[1].removeprefix("大阪府へ")] = date_value(line[2])
        except ValueError:
            continue  # Invalid optional dates must not discard the document links.
    return dates


def extract_detail(source, url, body):
    """Return the project heading, linked official PDFs and supported project facts."""
    root = page(body)
    section = content(source, root)
    title = text(unique(root.xpath("//h1"), "事業詳細の見出し"))
    if not title or norm(title) == norm(SOURCES[source]["project"]):
        raise ValueError("事業詳細のページ見出しを確認できません")
    if source == PREF_EIA:
        stamp = norm(text(unique(root.xpath('//*[@id="tmp_pageid"]'), "事業詳細のページID")))
        match = re.fullmatch(r"ページID:([0-9]+)", stamp)
        if not match:
            raise ValueError("大阪府の事業詳細のページIDが不明です")
        pattern = rf"/documents/{match[1]}/[^/]+\.pdf"
    else:
        page_match = re.fullmatch(r"/(kankyo|toshikeikaku)/page/([0-9]{10})\.html", urlsplit(url).path)
        if not page_match:
            raise ValueError("大阪市の事業詳細URLの形式が変わりました")
        division, page_number = page_match.groups()
        pattern = rf"/{division}/cmsfiles/contents/{page_number[:7]}/{int(page_number)}/[^/]+\.pdf"
    documents = {}
    for link in section.xpath(".//a[@href]"):
        document_url = source_url(url, link.get("href"), pattern)
        label = unicodedata.normalize("NFKC", text(link))
        label = re.sub(r"\(PDF(?:形式)?\s*[:,]?\s*[^)]*\)$", "", label, flags=re.I).strip()
        if document_url and label:
            documents.setdefault(document_url, {"url": document_url, "title": label})
    detail = {"title": title, "documents": [documents[key] for key in sorted(documents)]}
    if source == CITY_EIA and (submissions := city_submission_dates(section)):
        detail["submissionDates"] = submissions
    if source == PREF_EIA:
        places = []
        for paragraph in section.xpath("./p[br]"):
            parts = [normalized for part in paragraph.xpath("./text()") if (normalized := " ".join(part.split()))]
            if len(parts) == 2 and parts[0] == "事業の実施場所":
                places.append(parts[1])
        if len(places) == 1:
            detail["location"] = places[0]
    return detail
