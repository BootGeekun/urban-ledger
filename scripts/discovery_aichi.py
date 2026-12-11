"""Discover projects in Aichi Prefecture's environmental assessment register."""

from datetime import date
from hashlib import sha256
import re
import unicodedata
from urllib.parse import urljoin, urlsplit

from lxml import etree, html

AICHI_EIA = "aichi-eia"
INDEX_URL = "https://www.pref.aichi.jp/site/assessment/jigyo-list.html"
SOURCES = {
    AICHI_EIA: {
        "url": INDEX_URL,
        "project": "愛知県環境影響評価の事業一覧",
        "publisher": "愛知県",
        "areaCodes": ["23000"],
    }
}

_TABLE_CAPTIONS = (
    "計画段階環境配慮書",
    "環境影響評価方法書",
    "環境影響評価準備書",
    "環境影響評価を実施した事業",
    "環境影響評価の手続中に廃止した事業",
)
_ERA_OFFSET = {"令和": 2018, "平成": 1988, "昭和": 1925}
_FULL_DATE = re.compile(r"(?:(令和|平成|昭和)(元|[0-9０-９]+)年|([0-9０-９]{4})年)\s*([0-9０-９]{1,2})月\s*([0-9０-９]{1,2})日")
_RELATIVE_DATE = re.compile(r"([0-9０-９]{1,2})月\s*([0-9０-９]{1,2})日")
_ZERO_WIDTH = str.maketrans("", "", "\u200b\u200c\u200d\ufeff")
_EVENT_PATTERNS = (
    ("縦覧期間", re.compile(r"縦覧期間")),
    ("公表期間", re.compile(r"公表期間")),
    ("住民意見提出期限", re.compile(r"住民意見(?:の)?提出期限|住民意見提出期限")),
    ("知事意見通知日", re.compile(r"知事意見通知日")),
    ("環境大臣意見通知日", re.compile(r"環境大臣意見通知日")),
    ("経済産業大臣意見通知日", re.compile(r"経済産業大臣意見通知日")),
    ("経済産業大臣勧告通知日", re.compile(r"経済産業大臣勧告通知日")),
    ("公聴会", re.compile(r"公聴会(?:の状況)?")),
    ("環境影響評価審査会", re.compile(r"環境影響評価審査会")),
)


def _norm(value):
    return " ".join(unicodedata.normalize("NFKC", value).translate(_ZERO_WIDTH).split())


def _text(element):
    return _norm(" ".join(element.itertext()))


def _date(match):
    era, era_year, western, month, day = match.groups()
    year = int(western) if western else _ERA_OFFSET[era] + (1 if era_year == "元" else int(era_year))
    return date(year, int(unicodedata.normalize("NFKC", month)),
                int(unicodedata.normalize("NFKC", day))).isoformat()


def _dates(value):
    value = unicodedata.normalize("NFKC", value)
    found = []
    spans = []
    last_year = None
    for match in _FULL_DATE.finditer(value):
        iso = _date(match)
        found.append(iso)
        spans.append(match.span())
        last_year = int(iso[:4])
    if last_year is not None:
        for match in _RELATIVE_DATE.finditer(value):
            if any(start <= match.start() < end for start, end in spans):
                continue
            try:
                iso = date(last_year, int(match.group(1)), int(match.group(2))).isoformat()
            except ValueError:
                raise ValueError(f"事業日付を確認できません: {value}")
            found.append(iso)
    return list(dict.fromkeys(found))


def _date_items(value):
    """Date spans with an inherited year for the abbreviated end of Japanese date ranges."""
    value = unicodedata.normalize("NFKC", value)
    full = []
    for match in _FULL_DATE.finditer(value):
        iso = _date(match)
        full.append((match.start(), match.end(), iso))
    items = list(full)
    year = int(full[0][2][:4]) if full else None
    if year is not None:
        for match in _RELATIVE_DATE.finditer(value):
            if any(start <= match.start() < end for start, end, _ in full):
                continue
            try:
                iso = date(year, int(match.group(1)), int(match.group(2))).isoformat()
            except ValueError:
                continue
            items.append((match.start(), match.end(), iso))
    return sorted(items)


def _events(text, document_links=()):
    """Return only labeled dated milestones from an official procedural line."""
    value = _norm(text)
    labels = []
    for label, pattern in _EVENT_PATTERNS:
        labels.extend((match.start(), match.end(), label) for match in pattern.finditer(value))
    # Sector-specific review panels commonly have names ending in 部会.
    labels.extend((match.start(), match.end(), "部会") for match in re.finditer(r"[^\s、。]+部会", value))
    labels.sort()
    date_items = _date_items(value)
    if not labels or not date_items:
        return []
    events = []
    used = set()
    for i, (start, end, label) in enumerate(labels):
        next_label = labels[i + 1][0] if i + 1 < len(labels) else len(value) + 1
        after = [item for item in date_items if end <= item[0] < next_label]
        if label in {"縦覧期間", "公表期間"} and after:
            chosen = after[:2]
        elif after:
            chosen = after[:1]
        else:
            before = [item for item in date_items if item[1] <= start]
            chosen = before[-1:] if before else []
        if not chosen:
            continue
        identity = (label, tuple(item[2] for item in chosen))
        if identity in used:
            continue
        used.add(identity)
        event = {"event": label, "dates": [item[2] for item in chosen]}
        events.append(event)
    if not events and labels and date_items:
        events.append({"event": labels[0][2], "dates": [date_items[0][2]]})
    return events


def _page(body):
    body.decode("utf-8-sig")
    try:
        return html.fromstring(body, parser=html.HTMLParser(encoding="utf-8"))
    except (etree.ParserError, ValueError) as error:
        raise ValueError("愛知県の環境影響評価HTMLを読み取れません") from error


def _official_page(href):
    target = urlsplit(urljoin(INDEX_URL, href))
    if (target.scheme != "https" or target.netloc != "www.pref.aichi.jp" or target.query or target.fragment
            or not re.fullmatch(r"/site/assessment/[A-Za-z0-9_-]+\.html", target.path)):
        raise ValueError(f"愛知県環境影響評価の事業ページではありません: {href}")
    return target.geturl()


def _item_id(title, detail_url):
    if detail_url:
        match = re.fullmatch(r"/site/assessment/([A-Za-z0-9_-]+)\.html", urlsplit(detail_url).path)
        if match:
            return match.group(1).lower()
    digest = sha256(_norm(title).encode("utf-8")).hexdigest()[:20]
    return "legacy-" + digest


def index_rows(body):
    tree = _page(body)
    if len([h for h in tree.xpath("//h1") if _text(h) == "事業一覧"]) != 1:
        raise ValueError("愛知県の環境影響評価「事業一覧」を確認できません")
    tables = {}
    for table in tree.xpath("//table"):
        captions = [_text(caption) for caption in table.xpath("./caption")]
        if not captions or captions[0] not in _TABLE_CAPTIONS:
            continue
        caption = captions[0]
        if caption in tables:
            raise ValueError(f"一覧の表題が重複しています: {caption}")
        tables[caption] = table
    if set(tables) != set(_TABLE_CAPTIONS):
        raise ValueError("愛知県環境影響評価一覧の表構成が変わりました")

    records = []
    seen = set()
    for caption in _TABLE_CAPTIONS:
        for row in tables[caption].xpath("./tbody/tr|./tr"):
            cells = row.xpath("./th|./td")
            if len(cells) != 3 or cells[0].tag not in {"th", "td"}:
                raise ValueError(f"愛知県の事業一覧行の列構成が変わりました: {caption}")
            title = _text(cells[0])
            project_type = _text(cells[1])
            status = _text(cells[2])
            if not title or project_type not in {"法対象", "条例対象"} or not status:
                raise ValueError(f"愛知県の事業一覧に不明な案件行があります: {caption}")
            links = cells[0].xpath(".//a[@href]")
            if len(links) > 1:
                raise ValueError(f"愛知県の事業一覧で事業リンクを一意に確認できません: {title}")
            detail_url = _official_page(links[0].get("href")) if links else None
            identifier = _item_id(title, detail_url)
            if identifier in seen:
                raise ValueError(f"愛知県の事業IDが重複しています: {identifier}")
            seen.add(identifier)
            record = {
                "id": identifier,
                "title": title,
                "projectType": project_type,
                "status": status,
                "statusGroup": caption,
                "url": INDEX_URL,
            }
            status_dates = _dates(status)
            if status_dates:
                record["statusDates"] = status_dates
            if detail_url:
                record["sourceLinks"] = [detail_url]
                if caption in {"計画段階環境配慮書", "環境影響評価方法書", "環境影響評価準備書"}:
                    record["trackUrl"] = detail_url
            records.append(record)
    if not records:
        raise ValueError("愛知県の一覧に案件がありません")
    return records


def _official_pdf(url, href):
    target = urlsplit(urljoin(url, href))
    if (target.scheme != "https" or target.netloc != "www.pref.aichi.jp" or target.query or target.fragment
            or not re.fullmatch(r"/uploaded/attachment/[0-9]+\.pdf", target.path, re.I)):
        return None
    return target.geturl()


def _legacy_inspection_periods(main):
    """On older pages stage captions may be inline, outside the CMS heading structure."""
    contents = main.xpath(".//*[@id='main_body']")
    text = _text(contents[0] if contents else main).split("このページに関する", 1)[0]
    sections = re.split(r"((?:計画段階環境配慮書|環境影響評価(?:方法書|準備書|評価書))\s*手続(?:き)?)", text)
    year = r"(?:(?:平成|令和|昭和)(?:[0-9]+|元)|[0-9]{4})年"
    month_day = r"\s*[0-9]{1,2}月\s*[0-9]{1,2}日"
    period = re.compile(rf"(縦覧期間|公表期間)\s*[:：]?\s*({year}{month_day})\s*(?:〜|~|から|－|–)\s*((?:{year})?{month_day})")
    procedures = []
    for title, section in zip(sections[1::2], sections[2::2]):
        events = []
        for label, start, end in period.findall(section):
            dates = _dates(start + "～" + end)
            if len(dates) == 2 and dates[0] <= dates[1]:
                events.append({"event": label, "dates": dates})
        if events:
            procedures.append({"title": title, "events": events})
    return procedures


def extract_detail(source, url, body):
    if source != AICHI_EIA:
        raise ValueError(f"未登録の出典です: {source}")
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.netloc != "www.pref.aichi.jp" or parts.query or parts.fragment
            or not re.fullmatch(r"/site/assessment/[A-Za-z0-9_-]+\.html", parts.path)):
        raise ValueError("愛知県の環境影響評価事業ページURLを確認できません")
    tree = _page(body)
    mains = tree.xpath("//*[@id='main']")
    titles = [_text(h) for h in tree.xpath("//h1")]
    if len(mains) != 1 or len(titles) != 1 or not titles[0]:
        raise ValueError("愛知県環境影響評価の事業詳細ページを確認できません")
    main = mains[0]
    result = {"officialTitle": titles[0]}
    summary_tables = [table for table in main.xpath(".//table")
                      if len(table.xpath("./caption")) == 1 and _text(table.xpath("./caption")[0]) == "計画の概要"]
    if len(summary_tables) > 1:
        raise ValueError("愛知県の事業概要表が重複しています")
    if summary_tables:
        summary = {}
        for row in summary_tables[0].xpath("./tbody/tr|./tr"):
            cells = row.xpath("./th|./td")
            if len(cells) != 2:
                raise ValueError("愛知県の事業概要表の構造が変わりました")
            label, value = _text(cells[0]), _text(cells[1])
            if not label or not value or label in summary:
                raise ValueError("愛知県の事業概要に空欄または重複項目があります")
            summary[label] = value
        result["overview"] = summary

    stage_headings = [heading for heading in main.xpath(".//h2")
                      if "手続" in _text(heading) or _text(heading) == "事業の廃止"]
    if not stage_headings:
        procedures = _legacy_inspection_periods(main)
        if not procedures:
            raise ValueError("愛知県の環境影響評価手続の詳細がありません")
        return {**result, "procedures": procedures}
    procedures = []
    all_documents = {}
    for heading in stage_headings:
        stage_name = _text(heading)
        events = []
        documents = {}
        for sibling in heading.itersiblings():
            if sibling.tag == "h2":
                break
            paragraphs = sibling.xpath(".//p|self::p")
            if paragraphs:
                candidates = paragraphs
            elif sibling.tag in {"ul", "ol", "li", "div"}:
                candidates = [sibling]
            else:
                candidates = []
            for candidate in candidates:
                text = _text(candidate)
                if text:
                    events.extend(_events(text))
                for anchor in candidate.xpath(".//a[@href]"):
                    if not anchor.get("href", "").lower().split("?", 1)[0].endswith(".pdf"):
                        continue
                    document_url = _official_pdf(url, anchor.get("href"))
                    if document_url is None:
                        continue
                    document_title = re.sub(r"\s*(?:\[PDFファイル.*?\]|[（(]PDFファイル.*?[）)])\s*$", "", _text(anchor))
                    document_title = _FULL_DATE.sub("", unicodedata.normalize("NFKC", document_title)).strip(" ：:")
                    document_title = document_title or stage_name
                    documents[document_url] = {"title": document_title, "url": document_url}
                    all_documents[document_url] = documents[document_url]
        event_seen = set()
        unique_events = []
        for event in events:
            key = (event["event"], tuple(event["dates"]))
            if key not in event_seen:
                event_seen.add(key)
                unique_events.append(event)
        procedure = {"title": stage_name, "events": unique_events}
        if documents:
            procedure["documents"] = [documents[key] for key in sorted(documents)]
        procedures.append(procedure)
    result["procedures"] = procedures
    if all_documents:
        result["documents"] = [all_documents[key] for key in sorted(all_documents)]
    if not summary_tables and not any(procedure["events"] or procedure.get("documents") for procedure in procedures):
        raise ValueError("愛知県の事業固有の手続日程・資料を確認できません")
    return result


def collect(source, get):
    if source not in SOURCES:
        raise ValueError(f"未登録の出典です: {source}")
    return index_rows(get(SOURCES[source]["url"]))
