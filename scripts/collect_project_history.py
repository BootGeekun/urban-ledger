"""Record changes in selected facts published on official development project pages."""

import argparse
from datetime import date, datetime, timezone
import fcntl
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import tempfile
import unicodedata
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, build_opener

import osaka_city_retail
import osaka_retail_notices
from project_observation_report import observation_heading, report_observation, safe_observation_error
from source_update_errors import declared_length, record_retry_hint, verify_received_size


SOURCES = {
    osaka_city_retail.SOURCE_ID: osaka_city_retail.IDENTITY,
    osaka_retail_notices.SOURCE_ID: {
        "project": "大阪府の大規模小売店舗の新設届出（令和8年度）", "areaCodes": ["27000"],
        "publisher": "大阪府", "url": osaka_retail_notices.SOURCE_URL,
    },
    "osaka-naniwasuji": {
        "project": "なにわ筋線", "areaCodes": ["27100"], "publisher": "大阪府",
        "url": "https://www.pref.osaka.lg.jp/o130080/toshikotsu/naniwasuzisen/index.html",
    },
    "tokyo-yurakucho": {
        "project": "有楽町線延伸（豊洲～住吉）", "areaCodes": ["13108"], "publisher": "江東区",
        "url": "https://www.city.koto.lg.jp/397101/kurashi/kotsu/kokyo/53247.html",
    },
    "tokyo-yurakucho-progress": {
        "project": "有楽町線延伸（豊洲～住吉）", "areaCodes": ["13108"], "publisher": "東京メトロ",
        "url": "https://www.tokyometro-newline.jp/yurakucho/progress.html",
    },
}
HISTORY = Path(__file__).resolve().parents[1] / "data/published/project-history"
DATE_TEXT = (
    r"(?:[0-9]{4}|令和(?:元|[0-9]{1,2}))"
    r"(?:年代(?:初頭|前半|半ば|後半|末)?|年度(?:上半期|下半期|前半|後半|内|末)?"
    r"|年(?:[0-9]{1,2}月(?:[0-9]{1,2}日)?|春|夏|秋|冬|末|内)?)"
    r"(?:頃|ごろ)?"
)
MAX_BYTES = 512 * 1024


class ProjectPage(HTMLParser):
    """Keep headings, paragraphs and links, including text nested inside them."""

    tags = {"h1", "h2", "p", "a"}

    def __init__(self, html):
        super().__init__()
        self.blocks = []
        self.open_blocks = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag in self.tags:
            self.open_blocks.append((tag, dict(attrs), []))
        elif tag == "br":
            self.handle_data(" ")

    def handle_data(self, text):
        for _, _, parts in self.open_blocks:
            parts.append(text)

    def handle_endtag(self, tag):
        for i in range(len(self.open_blocks) - 1, -1, -1):
            if self.open_blocks[i][0] == tag:
                _, attrs, parts = self.open_blocks.pop(i)
                self.blocks.append((tag, attrs, " ".join("".join(parts).split())))
                break


def one(values, field):
    if len(values) != 1:
        raise ValueError(f"{field} が一意に確認できません")
    return values[0]


def opening_facts(source, blocks):
    title = one([text for tag, _, text in blocks if tag == "h1"], "事業名")
    if source == "osaka-naniwasuji":
        if title != "なにわ筋線":
            raise ValueError("なにわ筋線の事業ページが必要です")
        heading = "なにわ筋線の概要"
    else:
        if not all(part in title for part in ("有楽町線", "延伸", "豊洲", "住吉")):
            raise ValueError("豊洲～住吉の延伸事業ページが必要です")
        heading = "整備概要"
    active = False
    targets = []
    for tag, _, text in blocks:
        if tag == "h2":
            active = text == heading
        if tag != "p" or not active or "開業" not in text:
            continue
        if source == "osaka-naniwasuji":
            if "開業目標" not in text:
                continue
            target = one(re.findall(r"開業目標\s*[:：]\s*([^：:]+)$", text), "開業目標")
            if not re.fullmatch(rf"(?:{DATE_TEXT}(?:\s*\({DATE_TEXT}\))?|未定)", unicodedata.normalize("NFKC", target)):
                raise ValueError("大阪府の開業目標の表現が変わりました")
        else:
            text = unicodedata.normalize("NFKC", text)
            target = one(re.findall(rf"(?:^|[、。 ])({DATE_TEXT})の開業を目指(?:し|す)", text), "開業目標")
        targets.append(target)
    target = one(targets, "開業目標")
    stamp = one([text for tag, attrs, text in blocks if tag == "p" and attrs.get("id") == "tmp_update"], "ページ更新日")
    found = re.fullmatch(r"更新日\s*[:：]\s*([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日", stamp)
    if not found:
        raise ValueError("自治体のページ更新日が読み取れません")
    updated = date(*map(int, found.groups())).isoformat()
    return {"openingTarget": target}, updated


def progress_facts(blocks):
    reports = {}
    for tag, attrs, text in blocks:
        href = attrs.get("href", "")
        if tag != "a" or ("工事進捗のお知らせ" not in text and "/yurakucho/pdf/progress/" not in href):
            continue
        match = re.fullmatch(r"工事進捗のお知らせ\(([0-9]{4})年([0-9]{1,2})月時点\)", unicodedata.normalize("NFKC", text))
        if not match:
            raise ValueError("進捗資料の対象月が読み取れません")
        year, month = map(int, match.groups())
        period = date(year, month, 1).isoformat()[:7]
        url = urljoin(SOURCES["tokyo-yurakucho-progress"]["url"], href)
        parts = urlsplit(url)
        if (parts.scheme != "https" or parts.netloc != "www.tokyometro-newline.jp" or parts.query or parts.fragment
                or not re.fullmatch(rf"/yurakucho/pdf/progress/{year}/{month:02}(?:[_-][A-Za-z0-9_-]+)?\.pdf", parts.path)):
            raise ValueError("進捗資料の対象路線・年月・リンク形式を確認してください")
        if period in reports and reports[period] != url:
            raise ValueError("同じ対象月に異なる進捗資料が見つかりました")
        reports[period] = url
    if not reports:
        raise ValueError("有楽町線の進捗資料を確認できません")
    return {"listedReports": [{"asOfMonth": month, "url": reports[month]} for month in sorted(reports)]}, None


def fetch_page(url):
    if url == osaka_city_retail.SOURCE_URL:
        return osaka_city_retail.fetch(url)
    request = Request(url, headers={"User-Agent": "urban-ledger/1.0 (+https://github.com/BootGeekun/urban-ledger)",
                                    "Accept": "text/html", "Accept-Encoding": "identity"})
    with build_opener(osaka_city_retail.NoRedirect()).open(request, timeout=25) as response:
        if (response.status != 200 or response.geturl() != url or response.headers.get_content_type() != "text/html"
                or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
            raise ValueError("公式HTMLの応答を確認してください")
        declared = declared_length(response.headers, MAX_BYTES)
        body = response.read(MAX_BYTES + 1)
        verify_received_size(len(body), declared, MAX_BYTES)
        return body


def append_observation(source, history, body, observed):
    evidence = {}
    if source == osaka_city_retail.SOURCE_ID:
        url = osaka_city_retail.workbook_url(body)
        workbook = osaka_city_retail.fetch(url)
        facts, updated = osaka_city_retail.extract(body, workbook)
        if osaka_city_retail.url_date(url) > observed.astimezone(osaka_city_retail.JAPAN).date():
            raise ValueError("Osaka City retail list is dated after the observation")
        # The workbook also contains personal information. Retain only a reference and digest.
        evidence["workbook"] = {"url": url, "bytes": len(workbook), "sha256": hashlib.sha256(workbook).hexdigest()}
    elif source == osaka_retail_notices.SOURCE_ID:
        facts, updated = osaka_retail_notices.extract(body)
    else:
        blocks = ProjectPage(body.decode("utf-8-sig")).blocks
        if source == "tokyo-yurakucho-progress":
            facts, updated = progress_facts(blocks)
        else:
            facts, updated = opening_facts(source, blocks)
    observed = observed.astimezone(timezone.utc).replace(microsecond=0)
    stamp = observed.strftime("%Y-%m-%dT%H:%M:%SZ")
    directory = history / source
    directory.mkdir(parents=True, exist_ok=True)
    lock = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        files = sorted(directory.glob("*.json"))
        if files:
            last = json.loads(files[-1].read_bytes())
            if last["source"] != source or files[-1].stem != last["observedAt"].replace(":", "-"):
                raise ValueError("前回観測の出典・日時が不正です")
            if source == osaka_city_retail.SOURCE_ID and updated < last["sourceUpdatedOn"]:
                raise ValueError("Osaka City retail list predates the previous source")
            # An edition confirms which notices are still open on that date.
            # Retain a later edition even if the same stores are listed, so an
            # older cached workbook cannot displace a more recent confirmation.
            newer_edition = source == osaka_city_retail.SOURCE_ID and updated > last["sourceUpdatedOn"]
            if last["facts"] == facts and not newer_edition:
                return None
            if stamp <= last["observedAt"]:
                raise ValueError("前回より古い観測で履歴を変更できません")
        record = {"source": source, **SOURCES[source], "observedAt": stamp, "sourceUpdatedOn": updated,
                  "pageSha256": hashlib.sha256(body).hexdigest(), **evidence, "facts": facts}
        if source == osaka_city_retail.SOURCE_ID:
            osaka_city_retail.validate_record(record)
        dest = directory / (stamp.replace(":", "-") + ".json")
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as temp:
            pending = Path(temp.name)
            try:
                json.dump(record, temp, ensure_ascii=False, indent=2, allow_nan=False)
                temp.write("\n")
                temp.flush()
                os.link(pending, dest)
            finally:
                pending.unlink(missing_ok=True)
        return dest
    finally:
        os.close(lock)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, choices=SOURCES)
    parser.add_argument("--history-dir", type=Path, default=HISTORY)
    args = parser.parse_args()
    heading = observation_heading(args.source) + "\n\n"
    try:
        body = fetch_page(SOURCES[args.source]["url"])
        added = append_observation(args.source, args.history_dir, body, datetime.now(timezone.utc))
    except Exception as error:
        record_retry_hint(error)
        report_observation(f"{heading}Result **failed**. Required source check failed **1**.")
        parser.exit(1, f"{args.source}: {safe_observation_error(error)}\n")
    observation = "project facts changed" if added else "unchanged"
    report_observation(f"{heading}Result **successful**. Required source check succeeded **1**. "
                       f"Observation **{observation}**.")
    print(added if added else f"{args.source}: 前回と同じ公表内容です")


if __name__ == "__main__":
    main()
