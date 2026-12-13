"""Check official links and reuse clauses for municipal sale offers."""

from html.parser import HTMLParser
import unicodedata
from urllib.parse import quote, urljoin


FETCH_LIMIT = 1024 * 1024


def normalized(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


class _Evidence(HTMLParser):
    def __init__(self, url):
        super().__init__()
        self.url = url
        self.blocks = set()
        self.links = set()
        self.block = None
        self.anchor = None

    def handle_starttag(self, tag, attrs):
        if tag in {"h1", "h2", "h3", "h4", "h5", "li", "p"} and self.block is None:
            self.block = tag, []
        if tag == "a":
            self.anchor = dict(attrs).get("href"), []

    def handle_data(self, data):
        if self.block is not None:
            self.block[1].append(data)
        if self.anchor is not None:
            self.anchor[1].append(data)

    def handle_endtag(self, tag):
        if self.block is not None and tag == self.block[0]:
            self.blocks.add(normalized("".join(self.block[1])))
            self.block = None
        if tag == "a" and self.anchor is not None:
            href, label = self.anchor
            if href:
                target = quote(urljoin(self.url, href), safe="/:?&=#%")
                self.links.add((target, normalized("".join(label))))
            self.anchor = None


def check_page(fetch, url, label, *, links=(), clauses=()):
    evidence = _Evidence(url)
    try:
        evidence.feed(fetch(url, FETCH_LIMIT).decode("utf-8-sig"))
        evidence.close()
    except (UnicodeError, AssertionError) as error:
        raise ValueError(f"{label}を読み取れません。") from error

    for label_text in {normalized(text) for _, text in links}:
        expected = {target for target, text in links if normalized(text) == label_text}
        matches = {target for target, text in evidence.links if text == label_text}
        if matches != expected:
            raise ValueError(f"{label}の出典または利用条件のリンクが変わりました。")
    if not all(normalized(clause) in evidence.blocks for clause in clauses):
        raise ValueError(f"{label}の利用条件の記載を確認できません。")
