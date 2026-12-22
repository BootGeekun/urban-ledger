"""Follow four named projects without crawling their partners or republishing notices."""

from datetime import date
from hashlib import sha256
import re
import unicodedata
from urllib.parse import quote, urljoin

from discovery_notice_scope import (
    ARTICLE, CONSTRUCTION, HAKOZAKI, KAIZUKA, NAKANO, NAKANOSHIMA, PLAN, SOURCES, START_PAGES,
    document_id, pdf_allowed, require, title,
)


def text(element):
    return " ".join(unicodedata.normalize("NFKC", element.text_content()).split())


def digest(*parts):
    return sha256("\n".join(parts).encode("utf-8")).hexdigest()


def one(nodes):
    require(len(nodes) == 1)
    return nodes[0]


def page(body):
    from lxml import html

    require(0 < len(body) <= 2 * 1024 * 1024)
    return html.fromstring(body.decode("utf-8-sig"))


def url(base, anchor):
    href = anchor.get("href", "")
    require(href and href.strip() == href and not any(c.isspace() for c in href))
    # Preserve encoded separators, including encoded dots, so scope checks reject them.
    return quote(urljoin(base, href), safe="/:%?()")


def documents(source, base, anchors):
    results = []
    for anchor in anchors:
        link = url(base, anchor)
        require(pdf_allowed(source, link))
        results.append({"url": link})
    return sorted(results, key=lambda item: item["url"])


def reiwa(label):
    match = re.search(r"令和(元|[0-9]{1,2})年([0-9]{1,2})月([0-9]{1,2})日", label)
    require(match)
    year, month, day = match.groups()
    when = date(2018 + (1 if year == "元" else int(year)), int(month), int(day))
    require(when >= date(2019, 5, 1))
    return when.isoformat()


def announced_opening(label, line, announcement):
    # A correction can mention both the old and new day, or explicitly withdraw
    # it. Leave the release for a reviewer rather than selecting the first date.
    if re.search(r"延期|中止|未定|再検討|変更|見直し|撤回|訂正|開業しました", label + line):
        return None
    if "開業日" not in label + line:
        return None
    dates = re.findall(r"(?:令和(?:元|[0-9]{1,2})|20[0-9]{2})年[0-9]{1,2}月[0-9]{1,2}日", line)
    day = one(dates)
    require(re.search(r"開業日\s*(?:[(:]|は)?\s*" + re.escape(day), line))
    value = reiwa(day) if day.startswith("令和") else date(*map(int, re.findall("[0-9]+", day))).isoformat()
    require(value >= announcement)
    return value


def meetings(tree, base):
    heading = "中野駅新北口駅前エリア拠点施設整備に係る有識者会議"
    require(text(one(tree.xpath("//h1"))) == heading)
    section = one(tree.xpath('//div[@class="wysiwyg_wp"]'))
    found = []
    for node in section.xpath(".//h2"):
        name = text(node)
        if name == "構成":
            continue
        label = re.fullmatch(r"第([1-9][0-9]{0,2})回\s*" + heading, name)
        require(label)
        number = int(label[1])
        body = one(node.xpath('ancestor::div[@class="h2bg"][1]/following-sibling::*[1][self::p]'))
        when = text(body)
        require(when.startswith("日時"))
        docs = documents(NAKANO, base, body.xpath(".//a[@href]"))
        found.extend(docs)
        yield {"id": f"meeting-{number}", "meeting": number, "meetingOn": reiwa(when),
               "documents": docs, "recordSha256": digest(when)}
    # A new section or CMS split must not silently drop handouts.
    require(len(found) == len(section.xpath('.//a[contains(@href,".pdf")]')))


def railway_announcements(tree):
    section = one(tree.xpath('//div[@class="wb-contents"][h1]'))
    require(text(one(section.xpath("./h1"))) == "JR貝塚駅について")
    require(not section.xpath("./*[not(self::h1 or self::p or self::h2)]"))
    require(len(section.xpath("./h2")) == len(re.findall(r"<令和", text(section))))
    for head in section.xpath("./h2"):
        label = text(head)
        require(label.startswith("<令和") and ("貝塚" in label or "千早駅" in label))
        day = reiwa(label)
        kind = "opening" if "開業" in label else "naming" if "名称" in label else "other"
        lines = []
        for node in head.itersiblings():
            if node.tag == "h2":
                break
            if node.tag == "p":
                lines.append(text(node))
                # Only register a change; do not follow or distribute the operator's URL.
                lines.extend(node.xpath(".//a/@href"))
        require(lines and lines[0])
        item = {"id": f"{kind}-{day}", "kind": kind, "announcedOn": day,
                "recordSha256": digest(label, *lines)}
        if kind == "opening" and (planned := announced_opening(label, lines[0], day)):
            item["plannedOpeningOn"] = planned
        yield item


def unregistered(target):
    # Surface a relevant notice but never publish or request an unreviewed URL.
    return {"id": "reference-" + digest(target)[:24], "linkNeedsReview": True}


def works(tree, base):
    section = one(tree.xpath('//*[@id="top_contens"]'))
    require(text(one(section.xpath("./h3"))) == "中之島駅部")
    anchors = section.xpath('.//li[@class="icon"]//a[@href]')
    require(len(anchors) == len(section.xpath('.//a[contains(@href, ".pdf")]')))
    for anchor in anchors:
        body = one(anchor.xpath("ancestor::p[1]"))
        day = date.fromisoformat((body.text or "").strip().replace("/", "-"))
        require("中之島駅部" in text(anchor))
        link = url(base, anchor)
        reference = ({"id": document_id(link), "documents": [{"url": link}]}
                     if pdf_allowed(NAKANOSHIMA, link) else unregistered(link))
        yield {**reference, "announcedOn": day.isoformat(), "recordSha256": digest(text(body))}


def topic(category, heading):
    # These are reading cues. They do not certify that the event occurred.
    if category == "工事情報":
        return "construction"
    if category not in {"お知らせ", "プレスリリース"}:
        return None
    for pattern, kind in ((r"延期|中止|見直し|変更", "schedule"), (r"認定", "certification"),
                          (r"実証実験", "trial"), (r"祈願祭|式典", "ceremony"),
                          (r"事業者", "operator"), (r"プロジェクト名", "name"),
                          (r"工事|着工|竣工", "construction"), (r"住宅|入居|分譲|賃貸", "housing"),
                          (r"商業施設|テナント|入店|出店|店舗", "retail"), (r"開業|供用|開店", "schedule")):
        if re.search(pattern, heading):
            return kind
    return "release" if category == "プレスリリース" else None


def publication_day(element):
    time = one(element.xpath(".//time"))
    day = date.fromisoformat(time.get("datetime") or "")
    require(day.isoformat() == text(time).replace(".", "-"))
    return day.isoformat()


def bulletins(tree, base):
    headline = text(one(tree.xpath("//main//h1")))
    require(headline == ("工事情報" if base == CONSTRUCTION else "NEWS"))
    if base != CONSTRUCTION:
        plan = one(tree.xpath('//a[starts-with(@href,"/assets/business-plan.pdf")]'))
        plan_url = url(base, plan)
        require(PLAN.fullmatch(plan_url))
        yield {"id": "business-plan", "kind": "plan", "documents": [{"url": plan_url}],
               "recordSha256": digest(plan_url)}
    links = tree.xpath('//main//li[@class="p-information__item"]/a[@class="p-information__item-link"]')
    require(links and len(links) == len(tree.xpath("//main//time")))
    for link in links:
        day = publication_day(link)
        category = text(one(link.xpath('.//span[contains(@class,"p-information__tag")]')))
        heading = text(one(link.xpath('.//p[@class="p-information__txt"]')))
        require(heading and (base != CONSTRUCTION or category == "工事情報"))
        kind = topic(category, heading)
        if not kind:
            continue
        target = url(base, link)
        facts = {"kind": kind, "announcedOn": day, "recordSha256": digest(category, heading)}
        if match := ARTICLE.fullmatch(target):
            yield {"id": "news-" + match[1], "trackUrl": target, **facts}
        elif pdf_allowed(HAKOZAKI, target) and not PLAN.fullmatch(target):
            yield {"id": document_id(target), "documents": [{"url": target}], **facts}
        else:
            yield {**unregistered(target), **facts}


def collect(source, get):
    require(source in SOURCES)
    rows = {}
    for base in START_PAGES[source]:
        tree = page(get(base))
        if source == NAKANO:
            items = meetings(tree, base)
        elif source == KAIZUKA:
            items = railway_announcements(tree)
        elif source == NAKANOSHIMA:
            items = works(tree, base)
        else:
            items = bulletins(tree, base)
        seen = set()
        for item in items:
            key = item["id"]
            item["title"] = title(source, item)
            require(key not in seen and (key not in rows or rows[key] == item))
            seen.add(key)
            rows[key] = item
        require(seen)
    return list(rows.values())


def extract_detail(source, target, body):
    require(source == HAKOZAKI and ARTICLE.fullmatch(target))
    article = one(page(body).xpath('//main/article'))
    day = publication_day(article)
    heading = text(one(article.xpath('./h2[@class="news-detail-page-title"]')))
    require(heading)
    # Ignore global navigation, recommendation widgets and the template footer.
    content = one(article.xpath('./div[@class="article-body"]'))
    links = [a for a in content.xpath('.//a[@href]') if pdf_allowed(source, url(target, a))]
    docs = documents(source, target, links)
    return {"textSha256": digest(text(article)), "publishedOn": day, "documents": docs}
