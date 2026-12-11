"""Read development notices published by Tokyo and Yokohama."""

from datetime import date
import re
import unicodedata
from urllib.parse import urljoin, urlsplit

from lxml import etree, html

TOKYO_EIA = "tokyo-eia"
TOKYO_COUNCIL = "tokyo-planning-council"
YOKOHAMA_EIA = "yokohama-eia"

TOKYO_EIA_PATH = "/archive/assessment/information/projects_list/"
COUNCIL_PATH = "/basic/singikai/aramashi/toshikei"
YOKOHAMA_EIA_PATH = "/kurashi/machizukuri-kankyo/kankyohozen/hozentorikumi/assessment/shinaijigyou/"
COUNCIL_RECENT_MEETINGS = 4

SOURCES = {
    TOKYO_EIA: {
        "url": "https://www.kankyo1.metro.tokyo.lg.jp" + TOKYO_EIA_PATH + "ja_list.html",
        "project": "東京都環境影響評価の事業案件一覧",
        "publisher": "東京都環境局",
        "areaCodes": ["13000"],
    },
    TOKYO_COUNCIL: {
        "url": "https://www.toshiseibi.metro.tokyo.lg.jp/basic/singikai/aramashi",
        "project": "東京都都市計画審議会の議案一覧",
        "publisher": "東京都都市整備局",
        "areaCodes": ["13000"],
    },
    YOKOHAMA_EIA: {
        "url": "https://www.city.yokohama.lg.jp" + YOKOHAMA_EIA_PATH + "index.html",
        "project": "横浜市環境影響評価の市内事業一覧",
        "publisher": "横浜市",
        "areaCodes": ["14100"],
    },
}


def text(element):
    return " ".join(element.text_content().split())


def normalized(value):
    return unicodedata.normalize("NFKC", value)


def page(body):
    # All three publishers serve these indexes as UTF-8.
    body.decode("utf-8-sig")
    try:
        return html.fromstring(body, parser=html.HTMLParser(encoding="UTF-8"))
    except etree.ParserError as error:
        raise ValueError("公式HTMLの構造を確認できません") from error


def official_url(base, href, hosts):
    if not href:
        raise ValueError("公式資料のリンクがありません")
    url = urljoin(base, href)
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc not in hosts or parts.query or parts.fragment:
        raise ValueError("公式資料として想定していないリンクです")
    return url


def indexed(records, context):
    by_id = {}
    for record in records:
        key = record["id"]
        if key in by_id and record != by_id[key]:
            raise ValueError(f"{context}で識別番号{key}が重複しています")
        by_id[key] = record
    if not by_id:
        raise ValueError(f"{context}の案件が見つかりません")
    return list(by_id.values())


def tokyo_eia_rows(body):
    base = SOURCES[TOKYO_EIA]["url"]
    tables = [
        table for table in page(body).xpath("//table")
        if any(
            [text(cell).replace(" ", "") for cell in row.xpath("./th|./td")]
            == ["受付番号", "事業機関", "事業名称", "事業地住所", "対象事業", "実施状況", "詳細"]
            for row in table.xpath("./tr|./tbody/tr|./thead/tr")
        )
    ]
    if len(tables) != 1:
        raise ValueError("東京都環境影響評価の受付番号順一覧表を確認できません")
    records = []
    for row in tables[0].xpath("./tr|./tbody/tr|./thead/tr"):
        cells = row.xpath("./th|./td")
        number, organization, title, address, kind, stage, _ = (text(cell) for cell in cells)
        if number.replace(" ", "") == "受付番号":
            continue
        if not re.fullmatch(r"[0-9]+", number) or not title or not stage:
            raise ValueError("東京都環境影響評価の一覧表に不明な案件行があります")
        links = cells[-1].xpath(".//a/@href")
        if len(links) != 1:
            raise ValueError(f"東京都環境影響評価 {number} の詳細リンクを確認できません")
        url = official_url(base, links[0], {"www.kankyo1.metro.tokyo.lg.jp"})
        if urlsplit(url).path != f"{TOKYO_EIA_PATH}{number}dtl.html":
            raise ValueError(f"東京都環境影響評価 {number} の詳細リンクが受付番号と一致しません")
        record = {"id": number, "title": title, "url": url, "projectType": kind, "status": stage}
        if address:
            record["location"] = address
        if organization and organization != "---":
            record["organizationType"] = organization
        if stage != "手続完了":
            record["trackUrl"] = url
        records.append(record)
    return indexed(records, "東京都環境影響評価の一覧")


def meeting_date(value):
    found = re.search(r"令和(元|[0-9]+)年\s*([0-9]+)月\s*([0-9]+)日(?:\s*開催)", normalized(value))
    if found is None:
        raise ValueError("東京都都市計画審議会の開催日を確認できません")
    year = 1 if found[1] == "元" else int(found[1])
    return date(2018 + year, int(found[2]), int(found[3])).isoformat()


def council_rows(body, url, meeting, held_on):
    tree = page(body)
    title = tree.xpath("string(//h1)")
    if f"第{meeting}回東京都都市計画審議会議案一覧" not in normalized(title) or meeting_date(title) != held_on:
        raise ValueError(f"第{meeting}回の議案一覧が開催情報と一致しません")
    tables = [
        table for table in tree.xpath("//table")
        if "議題番号" in text(table) and "議事日程" in text(table)
    ]
    if len(tables) != 1:
        raise ValueError(f"第{meeting}回の議案表を確認できません")
    records = []
    shared_document = None
    document_rows = 0
    for row in tables[0].xpath("./tr|./tbody/tr|./thead/tr"):
        cells = row.xpath("./th|./td")
        values = [text(cell) for cell in cells]
        if any(value in ("議事日程", "議題番号") for value in values):
            continue
        if values and normalized(values[0]).startswith("日程第"):
            cells, values = cells[1:], values[1:]
        if not values or not (number := re.fullmatch(r"議第\s*([0-9]+)\s*号", normalized(values[0]))):
            raise ValueError(f"第{meeting}回の議案表に不明な議題番号があります")
        record = {
            "id": f"{meeting}-{number[1]}", "url": url,
            "meetingDate": held_on, "status": "都市計画審議会議案",
        }
        if document_rows:
            document_rows -= 1
        else:
            links = cells[-1].xpath(".//a/@href")
            if len(links) > 1:
                raise ValueError(f"議第{number[1]}号の資料リンクを一意に確認できません")
            shared_document = None
            if links:
                shared_document = official_url(url, links[0], {"www.toshiseibi.metro.tokyo.lg.jp"})
                document_rows = int(cells[-1].get("rowspan", "1")) - 1
                values = values[:-1]
            elif len(values) in (3, 5) and values[-1] in ("", "－", "―"):
                values = values[:-1]
        if len(values) == 4:
            record["projectType"], record["action"], record["title"] = values[1:]
        elif len(values) == 2:
            record["title"] = values[1]
        else:
            raise ValueError(f"議第{number[1]}号の内容または名称を確認できません")
        if not record["title"]:
            raise ValueError(f"議第{number[1]}号の名称が空欄です")
        if shared_document:
            record["documentUrl"] = shared_document
        records.append(record)
    if document_rows:
        raise ValueError("議案資料の共有範囲が表の行数を超えています")
    return indexed(records, f"第{meeting}回の議案一覧")


def tokyo_council(get):
    base = SOURCES[TOKYO_COUNCIL]["url"]
    host = {"www.toshiseibi.metro.tokyo.lg.jp"}
    meetings = {}
    for link in page(get(base)).xpath("//a[@href]"):
        label = normalized(text(link))
        number = re.match(r"第([0-9]+)回東京都都市計画審議会", label)
        if number is None:
            continue
        url = official_url(base, link.get("href"), host)
        if urlsplit(url).path != COUNCIL_PATH + number[1]:
            raise ValueError("都市計画審議会の開催回とリンクが一致しません")
        meetings.setdefault(int(number[1]), []).append((url, label))
    records = []
    for meeting in sorted(meetings, reverse=True)[:COUNCIL_RECENT_MEETINGS]:
        info = {(url, meeting_date(label)) for url, label in meetings[meeting]}
        if len(info) != 1:
            raise ValueError("同じ都市計画審議会の開催回に異なる情報があります")
        meeting_url, held_on = info.pop()
        links = [
            link.get("href") for link in page(get(meeting_url)).xpath("//a[@href]")
            if f"第{meeting}回東京都都市計画審議会議案一覧" in normalized(text(link))
        ]
        if len(set(links)) != 1:
            raise ValueError(f"第{meeting}回の議案一覧リンクを確認できません")
        agenda = official_url(meeting_url, links[0], host)
        if urlsplit(agenda).path != f"{COUNCIL_PATH}{meeting}/a":
            raise ValueError(f"第{meeting}回の議案一覧リンクが開催回と一致しません")
        records.extend(council_rows(get(agenda), agenda, meeting, held_on))
    return indexed(records, "東京都都市計画審議会の開催一覧")


def yokohama_rows(body):
    base = SOURCES[YOKOHAMA_EIA]["url"]
    tree = page(body)
    if "横浜市内の事業" not in tree.xpath("string(//h1)"):
        raise ValueError("横浜市内の環境影響評価事業一覧を確認できません")
    records = []
    for link in tree.xpath("//main//a[@href]"):
        name = re.match(r"([0-9]+)[.．]\s*(.+)", text(link))
        if name is None:
            continue
        url = official_url(base, link.get("href"), {"www.city.yokohama.lg.jp"})
        identifier, title = name.groups()
        path = urlsplit(url).path
        modern = re.fullmatch(rf"{YOKOHAMA_EIA_PATH}{identifier}-mokk?uji/index\.html", path)
        older = re.fullmatch(rf"{YOKOHAMA_EIA_PATH}(?:shinaijigyou|shidaijigyou)-{identifier}\.html", path)
        if not (modern or older):
            raise ValueError(f"横浜市の事業{identifier}のリンクが案件番号と一致しません")
        title = re.sub(r"\s*環境影響評価(?:の)?手続\s*$", "", normalized(title))
        if not title:
            raise ValueError(f"横浜市の事業{identifier}の名称を確認できません")
        record = {"id": identifier, "title": title, "url": url}
        if modern:
            record["trackUrl"] = url
        records.append(record)
    return indexed(records, "横浜市環境影響評価の事業一覧")


def collect(source, get):
    if source == TOKYO_COUNCIL:
        return tokyo_council(get)
    parse = {TOKYO_EIA: tokyo_eia_rows, YOKOHAMA_EIA: yokohama_rows}[source]
    return parse(get(SOURCES[source]["url"]))


def tokyo_eia_detail(url, tree):
    if urlsplit(url).netloc != "www.kankyo1.metro.tokyo.lg.jp" or not (
        match := re.fullmatch(rf"{TOKYO_EIA_PATH}([0-9]+)dtl\.html", urlsplit(url).path)
    ):
        raise ValueError("東京都環境影響評価の案件詳細URLが不明です")
    if f"受付番号:{match[1]}" not in normalized(text(tree)).replace(" ", ""):
        raise ValueError("東京都環境影響評価の案件詳細の受付番号がURLと一致しません")
    facts = {}
    stages = []
    documents = []
    stage = None
    for row in tree.xpath("//tr"):
        cells = row.xpath("./th|./td")
        if not cells:
            continue
        label = text(cells[0])
        if label.startswith("■"):
            stage = label.removeprefix("■").strip()
            for link in row.xpath(".//a[@href]"):
                href = urljoin(url, link.get("href"))
                parts = urlsplit(href)
                path = "/" + parts.path.lstrip("/")
                if (parts.scheme == "https" and parts.netloc == "www.kankyo.metro.tokyo.lg.jp"
                        and not (parts.query or parts.fragment) and path.startswith("/assessment/reading_guide/")):
                    document = official_url("https://" + parts.netloc, path, {"www.kankyo.metro.tokyo.lg.jp"})
                    documents.append({"title": stage, "url": document})
            continue
        attributes = {"事業地住所": "location", "事業者": "proponent", "対象事業の種類": "projectType"}
        values = [text(cell) for cell in cells[1:]]
        if label in attributes and values and values[0]:
            facts[attributes[label]] = values[0]
        if stage and label in ("受付", "縦覧", "着工届", "工事完了届", "事後調査計画書", "工事の施行中報告書",
                               "工事の完了後報告書"):
            # An empty dated cell represents a placeholder for a future stage.
            dated = [value for value in values if re.search(r"(?:[RHS][0-9]+/|令和|平成|昭和|[0-9]{4}年)", value)]
            if dated:
                stages.append({"stage": stage, "event": label, "dates": dated})
    if not facts:
        raise ValueError("東京都環境影響評価の案件詳細に事業情報がありません")
    if stages:
        facts["procedures"] = stages
    if documents:
        facts["documents"] = documents
    return facts


def yokohama_detail(url, tree):
    parts = urlsplit(url)
    if parts.netloc != "www.city.yokohama.lg.jp" or not (
        match := re.fullmatch(rf"({YOKOHAMA_EIA_PATH}([0-9]+)-mokk?uji/)index\.html", parts.path)
    ):
        raise ValueError("横浜市環境影響評価の案件目次URLが不明です")
    prefix, number = match.groups()
    title = normalized(tree.xpath("string(//h1)").strip())
    if not re.match(rf"{number}\.\s*\S", title):
        raise ValueError("横浜市環境影響評価の案件目次の番号がURLと一致しません")
    documents = {}
    for link in tree.xpath("//main//a[@href]"):
        href = urljoin(url, link.get("href"))
        child = urlsplit(href)
        if (child.netloc != parts.netloc or child.path == parts.path or not child.path.startswith(prefix)
                or not child.path.endswith((".html", ".pdf"))):
            continue
        name = text(link)
        if name:
            documents[official_url(url, href, {parts.netloc})] = name
    return {
        "title": title,
        "documents": [{"title": name, "url": href} for href, name in sorted(documents.items())],
    }


def extract_detail(source, url, body):
    parse = {TOKYO_EIA: tokyo_eia_detail, YOKOHAMA_EIA: yokohama_detail}[source]
    return parse(url, page(body))
