"""Discovery sources published by the City of Nagoya."""

import hashlib
import re
import unicodedata
from datetime import date
from urllib.parse import urljoin, urlsplit

from lxml import html
from lxml.etree import ParserError


_CITY = "https://www.city.nagoya.jp"
_EIA_BASE = f"{_CITY}/shisei/keikaku/1008387/1008424/1008434"
_EIA_CURRENT = f"{_EIA_BASE}/1008528/index.html"
_EIA_FINISHED = f"{_EIA_BASE}/1008443/index.html"
_PLANNING = f"{_CITY}/jigyou/toshikeikaku/1034629/1025953/index.html"
_EIA = "nagoya-eia"
_NOTICES = "nagoya-planning-notices"

SOURCES = {
    _EIA: {
        "url": _EIA_CURRENT,
        "project": "環境アセスメント実施事業一覧",
        "publisher": "名古屋市",
        "areaCodes": ["23100"],
    },
    _NOTICES: {
        "url": _PLANNING,
        "project": "都市計画関係 縦覧等のお知らせ",
        "publisher": "名古屋市",
        "areaCodes": ["23100"],
    },
}

_ERA_OFFSETS = {"令和": 2018, "平成": 1988, "昭和": 1925}
_DATE = re.compile(r"(?:(令和|平成|昭和)(元|\d+)年|(\d{4})年)?(\d{1,2})月(\d{1,2})日")
_NUMBERED_PROJECT = re.compile(r"^(\d+)[.．]\s*(.+)$")
_EIA_OUTCOME = re.compile(r"(提出|作成|公告|送付|受理|公表|開催|縦覧|閲覧|着工|完了|供用|工事)")
_CAPTION = "contains(concat(' ',normalize-space(@class),' '),' captionlink ')"
_CAPTION_TITLE = "contains(concat(' ',normalize-space(@class),' '),' captionlinktitle ')"


def _text(element):
    return " ".join(element.text_content().split())


def _normalize(value):
    return " ".join(unicodedata.normalize("NFKC", value).split())


def _official_link(base, anchor):
    href = anchor.get("href", "")
    target = urlsplit(urljoin(base, href))
    if not href or target.scheme != "https" or target.netloc != urlsplit(_CITY).netloc:
        raise ValueError(f"Unexpected Nagoya link on {base}: {href}")
    return target.geturl()


def _body(body):
    root = html.fromstring(body, parser=html.HTMLParser(encoding="utf-8"))
    content = root.xpath("//*[@id='content']//*[@id='voice']")
    if len(content) != 1 or len(content[0].xpath("./h1")) != 1:
        raise ValueError("Expected a Nagoya page body")
    return content[0]


def _heading(content, text):
    for heading in content.xpath("./h2 | ./h3"):
        if re.sub(r"^\d+\s*", "", _text(heading)) == text:
            return heading
    raise ValueError(f"Expected Nagoya heading {text}")


def _section(heading):
    for node in heading.itersiblings():
        if node.tag in {"h2", "h3", "h4"} and node.tag <= heading.tag:
            break
        yield node


def _dates(value):
    year = None
    for match in _DATE.finditer(_normalize(value)):
        era, era_year, western, month, day = match.groups()
        if era:
            year = _ERA_OFFSETS[era] + (1 if era_year == "元" else int(era_year))
        elif western:
            year = int(western)
        if year:
            yield date(year, int(month), int(day)).isoformat()


def _eia_index(url, contents, finished):
    content = _body(contents)
    heading = _heading(content, "手続を終了した事業一覧" if finished else "手続中の事業一覧")
    rows = heading.xpath(f"following-sibling::*[1][self::ul and {_CAPTION}]/li")
    if not rows:
        raise ValueError(f"Expected Nagoya EIA index rows on {url}")
    results = []
    for row in rows:
        titles = row.xpath(f"./span[{_CAPTION_TITLE}]/a")
        if len(titles) != 1:
            raise ValueError(f"Expected Nagoya EIA index title on {url}")
        label = _text(titles[0])
        if label.startswith("環境アセスメント実施事業の実施位置"):
            continue
        if finished:
            anchors = row.xpath("./ul/li/a")
            if not label.endswith("に手続を終了した事業一覧") or not anchors:
                raise ValueError(f"Unexpected Nagoya EIA archive row on {url}: {label}")
        else:
            anchors = titles
        for anchor in anchors:
            match = _NUMBERED_PROJECT.fullmatch(_text(anchor))
            if not match:
                raise ValueError(f"Expected Nagoya EIA project number on {url}: {_text(anchor)}")
            number, title = match.groups()
            detail = _official_link(url, anchor)
            result = {
                "id": str(int(number)),
                "title": title,
                "url": detail,
                "status": "手続終了" if finished else "手続中",
            }
            if not finished:
                status_pages = row.xpath("./ul/li/a[contains(., '手続') and contains(., '状況')]")
                if len(status_pages) > 1:
                    raise ValueError(f"Ambiguous Nagoya EIA status link on {detail}")
                if status_pages:
                    result["trackUrl"] = _official_link(url, status_pages[0])
                else:
                    result["trackUrl"] = detail
            results.append(result)
    if not results:
        raise ValueError(f"Empty Nagoya EIA index on {url}")
    return results


def _documents(url, elements):
    documents = {}
    for element in elements:
        for anchor in element.xpath(".//a[@href]"):
            resolved = urlsplit(urljoin(url, anchor.get("href")))
            if resolved.netloc != urlsplit(_CITY).netloc:
                continue
            title = _text(anchor)
            if title and (resolved.path.lower().endswith(".pdf") or "ダウンロード" in title):
                target = _official_link(url, anchor)
                documents[target] = {"url": target, "title": re.sub(r"\s*[（(]PDF\s[^）)]*[）)]$", "", title)}
    return list(documents.values())


def _event_lines(element):
    # The CMS separates some facts with explicit line breaks and others with list items.
    text = html.tostring(element, encoding="unicode", with_tail=False)
    separated = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    return html.fromstring(separated).text_content().splitlines()


def _eia_detail(url, content, clauses=None):
    overview = next(
        (node for node in content.xpath("./h2") if re.sub(r"^\d+\s*", "", _text(node)) == "事業概要"),
        None,
    )
    if overview is None:
        # A project landing page may consist only of a list of available documents.
        if not url.endswith("/index.html"):
            raise ValueError(f"Expected Nagoya EIA project overview on {url}")
        documents = _documents(url, [content])
        if not documents:
            raise ValueError(f"Expected Nagoya EIA project documents on {url}")
        return {"documents": documents}

    facts = {}
    for node in _section(overview):
        if node.tag != "h3":
            continue
        label = _text(node)
        key = {"事業者": "developer", "事業の種類": "projectType", "事業規模": "scale"}.get(label)
        if label.startswith("事業実施"):
            key = "location"
        if key:
            values = [_text(item) for item in _section(node) if item.tag in {"p", "ul", "ol", "table"}]
            if values:
                facts[key] = " ".join(values)
    status = _heading(content, "手続の状況")
    stages = []
    events = []
    stage, document = "", ""
    for node in _section(status):
        if node.tag == "h3":
            stage, document = _text(node), ""
            stages.append(stage)
        elif node.tag == "h4":
            document = _text(node)
        elif node.tag in {"ul", "ol", "p", "table"} and stage:
            lines = node.xpath(".//li | .//td") or [node]
            for part in (line for element in lines for line in _event_lines(element)):
                label, separator, value = _normalize(part).partition(":")
                if separator and _EIA_OUTCOME.search(label):
                    dates = list(_dates(value))
                    if dates:
                        if clauses is not None:
                            clauses.append(((stage, document or None, label), part))
                        entry = {"stage": stage, "event": label, "date": dates[0]}
                        if document:
                            entry["document"] = document
                        if len(dates) > 1:
                            entry["endDate"] = dates[-1]
                        if entry not in events:
                            events.append(entry)
    if not stages:
        raise ValueError(f"Expected Nagoya EIA procedure stages on {url}")
    facts["stages"] = stages
    if events:
        facts["events"] = events
    documents = _documents(url, list(_section(status)))
    if documents:
        facts["documents"] = documents
    return facts


def _planning_record(title, start=None, end=None, detail=None):
    normalized = _normalize(title).removesuffix("(注)").rstrip()
    kind, _, subject = normalized.partition("(")
    subject = subject.rstrip(")")
    project = subject.rsplit("/", 1)[-1].strip()
    identifier = f"{normalized}|{start}" if start else (detail or normalized)
    record = {
        "id": hashlib.sha256(identifier.encode()).hexdigest()[:20],
        "title": title,
    }
    if project:
        record["planName"] = project
        record["noticeType"] = kind
    if start:
        record["startDate"] = start
    if end:
        record["endDate"] = end
    if detail:
        record["url"] = detail
        record["trackUrl"] = detail
    return record


def _planning_table(table):
    headers = [_text(th) for th in table.xpath(".//thead/tr/th | ./tr/th")]
    if headers != ["縦覧等内容", "縦覧等期間・期日"]:
        raise ValueError("Expected Nagoya planning notice table headers")
    rows = []
    for row in table.xpath(".//tbody/tr | ./tr[td]"):
        cells = row.xpath("./td")
        if len(cells) != 2:
            raise ValueError("Expected two Nagoya planning notice table cells")
        title = _text(cells[0])
        dates = list(_dates(_text(cells[1])))
        if not title or not dates:
            raise ValueError(f"Expected dated Nagoya planning notice: {title}")
        links = cells[0].xpath(".//a[@href]")
        if len(links) > 1:
            raise ValueError(f"Ambiguous Nagoya planning notice link: {title}")
        detail = _official_link(_PLANNING, links[0]) if links else None
        rows.append(_planning_record(title, dates[0], dates[1] if len(dates) > 1 else None, detail))
    return rows


def _planning_index(contents):
    content = _body(contents)
    heading = _heading(content, "縦覧等のお知らせについて")
    past = _heading(content, "過去の縦覧等について")
    tables = past.xpath("following-sibling::*[1][self::table]")
    if len(tables) != 1:
        raise ValueError("Expected Nagoya's past planning notices table")
    records = _planning_table(tables[0])
    notes = [_text(node) for node in _section(past) if node.tag == "p"]
    for record in records:
        name = record.get("planName")
        if name and any(name in note and "取り下げ" in note for note in notes):
            record["status"] = "取下げ"
    current = []
    for node in heading.itersiblings():
        if node is past:
            break
        current.append(node)
    if not current:
        raise ValueError("Missing Nagoya's current planning notices")
    if not any("縦覧中の都市計画案等はありません" in _text(node) for node in current):
        active = []
        for node in current:
            if node.tag == "table":
                active.extend(_planning_table(node))
            else:
                for anchor in node.xpath(".//a[@href]"):
                    if "縦覧" in _text(anchor) or "閲覧" in _text(anchor):
                        active.append(_planning_record(_text(anchor), detail=_official_link(_PLANNING, anchor)))
        if not active:
            raise ValueError("Unrecognized Nagoya current planning notice layout")
        records.extend(active)
    related = _heading(content, "関連リンク")
    for node in _section(related):
        for anchor in node.xpath(".//a[@href]"):
            title = _text(anchor)
            if "素案の閲覧" in title:
                records.append(_planning_record(title, detail=_official_link(_PLANNING, anchor)))
    return records


def _planning_detail(url, content, clauses=None):
    facts = {}
    labels = {
        "計画提案が行われた日": "proposalDate",
        "計画提案の対象となった土地の区域": "location",
        "都市計画の素案の内容": "proposal",
        "閲覧期間": "viewingPeriod",
        "縦覧期間": "viewingPeriod",
        "縦覧等期間": "viewingPeriod",
    }
    for heading in content.xpath("./h2 | ./h3 | ./h4"):
        key = labels.get(_text(heading))
        if key:
            values = [_text(node) for node in _section(heading) if node.tag in {"p", "table", "ul"}]
            if values:
                facts[key] = " ".join(values)
                if key == "viewingPeriod" and clauses is not None:
                    clauses.append((("detail", key), _text(heading) + " " + facts[key]))
    proposal_dates = list(_dates(facts.get("proposalDate", "")))
    if proposal_dates:
        facts["proposalDate"] = proposal_dates[0]
    viewing_dates = list(_dates(facts.get("viewingPeriod", "")))
    if viewing_dates:
        facts["startDate"] = viewing_dates[0]
    if len(viewing_dates) > 1:
        facts["endDate"] = viewing_dates[-1]
    documents = _documents(url, list(content))
    if documents:
        facts["documents"] = documents
    if not facts:
        raise ValueError(f"Expected Nagoya planning notice details on {url}")
    return facts


def matches_project(source, body, project, title):
    """Match the detail h1 to the listing, including a numbered EIA heading when present."""
    try:
        content = _body(body)
    except (ValueError, ParserError):
        return False
    heading = _normalize(_text(content.xpath("./h1")[0]))
    title = _normalize(title)
    if source == _EIA:
        numbered = _NUMBERED_PROJECT.fullmatch(heading)
        if numbered:
            if numbered[1].lstrip("0") != project:
                return False
            heading = numbered[2]
        return heading in (title, title + "の手続の状況")
    return heading == title


def period_context(source, url, body):
    """Read the same heading, stage and document as the detail parser."""
    clauses = []
    parser = {_EIA: _eia_detail, _NOTICES: _planning_detail}[source]
    parser(url, _body(body), clauses)
    return clauses


def collect(source, get):
    """Read both EIA indexes under one identity namespace, or read planning notices."""
    if source == _EIA:
        records = _eia_index(_EIA_CURRENT, get(_EIA_CURRENT), finished=False)
        records.extend(_eia_index(_EIA_FINISHED, get(_EIA_FINISHED), finished=True))
    elif source == _NOTICES:
        records = _planning_index(get(_PLANNING))
    else:
        raise KeyError(source)

    ids = [record["id"] for record in records]
    if len(ids) != len(set(ids)):
        raise ValueError(f"Duplicate Nagoya discovery IDs in {source}")
    return records


def extract_detail(source, url, body):
    content = _body(body)
    if source == _EIA:
        return _eia_detail(url, content)
    if source == _NOTICES:
        return _planning_detail(url, content)
    raise KeyError(source)
