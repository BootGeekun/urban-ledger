"""Extract only month-, ward- and age-class level aggregates from the city's official ward guides."""

from datetime import date
from html.parser import HTMLParser
from time import sleep
from urllib.parse import urljoin
import re

from .cities import OSAKA_WARDS, osaka_directory
from .inputs import Page, Workbook, compact, columns, digest, local_base, require, text

SHEETS = {"27114": ".xls", "27117": ".pdf", "27124": ".xls", "27127": ".xlsx"}
AGE = [str(i) + "歳" for i in range(6)]
NAMES = {"名称", "施設名", "保育施設名", "施設・事業名"}
OMITTED = {"", "×", "-", "ー", "―", "−", "無し", "※2"}
PREFIX = "https://www.city.osaka.lg.jp/"


class Grid(HTMLParser):
    """Expand spans before assigning cells. A merged numeric count is ambiguous across ages."""

    def __init__(self, body):
        super().__init__()
        self.tables = []
        self.table = self.row = self.cell = None
        self.context = []
        self.heading = []
        self.in_heading = False
        self.skip = None
        self.feed(text(body))
        self.close()
        require(self.table is None, "Unclosed municipal table")

    def handle_starttag(self, tag, attrs):
        if self.skip:
            return
        if self.table is None:
            # A link to a previous month's PDF must never date the HTML rows.
            if tag in ("head", "script", "style", "noscript", "a"):
                self.skip = tag
                return
            if re.fullmatch("h[1-6]", tag):
                self.heading = []
                self.in_heading = True
        if tag == "table":
            require(self.table is None, "Unexpected nested table")
            self.table = []
            self.caption = []
        elif tag == "tr" and self.table is not None:
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            spans = [int(dict(attrs).get(k, "1")) for k in ("rowspan", "colspan")]
            require(1 <= spans[0] <= 200 and 1 <= spans[1] <= 32, "Check cell span")
            self.cell = (*spans, [])

    def handle_data(self, data):
        if self.skip:
            return
        if self.cell is not None:
            self.cell[2].append(data)
        elif self.table is None:
            self.context.append(data)
            if self.in_heading:
                self.heading.append(data)
        elif not self.table:
            self.caption.append(data)

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip:
                self.skip = None
            return
        if re.fullmatch("h[1-6]", tag):
            self.in_heading = False
        if tag in ("td", "th") and self.cell is not None:
            self.row.append(self.cell)
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            self.tables.append(
                (
                    len(self.context),
                    compact("".join(self.heading)),
                    compact("".join(self.caption)),
                    self.table,
                )
            )
            self.table = None


def expand(table):
    require(len(table) < 450, "Unusually large facility table")
    queued = {}
    for i, row in enumerate(table):
        pointer = 0
        current = queued.setdefault(i, {})
        for height, width, parts in row:
            while pointer in current:
                pointer += 1
            value = compact("".join(parts))
            require(
                pointer + width <= 40 and (not (height > 1 or width > 1) or not value.isdigit()),
                "Ambiguous merged number in a class table",
            )
            for y in range(i, i + height):
                placed = queued.setdefault(y, {})
                for x in range(pointer, pointer + width):
                    require(x not in placed, "Overlapping cells")
                    placed[x] = value
            pointer += width
        yield [current.get(j, "") for j in range(max(current, default=-1) + 1)]


def age_columns(row, ages=AGE):
    normal = [re.sub(r"^(?:人数\()?([0-5]歳)(?:児|\))?$", r"\1", compact(v)) for v in row]
    if not set(ages) <= set(normal):
        return None
    matches = [i for i, v in enumerate(normal) if v in NAMES]
    require(matches, "Missing nursery name column")
    require(not set(AGE[len(ages) :]).intersection(normal), "Unexpected additional class")
    return matches[-1], columns(normal, ages)


def observations(rows, district, *, sheet=False, ages=AGE, seen=None):
    """Never retain a facility name. It is read only for header and duplicate checks."""
    header = None
    if seen is None:
        seen = set()
    before = len(seen)
    for row in rows:
        values = [compact(v) for v in row]
        if not any(values):
            continue
        if columns_found := age_columns(values, ages):
            if not header:
                header = columns_found
            require(header == columns_found, "Age header changed within a ward table")
            continue
        if not header:
            continue
        position, indices = header
        name = values[position] if len(values) > position else ""
        group = [values[i] if i < len(values) else "" for i in indices]
        if not name and not any(group):
            continue
        if (not name or name in NAMES) and all(re.search("生|R[0-9]", v) for v in group):
            continue
        if name.startswith(("※", "・", "この空き情報", "児童の入退所")) and not any(group):
            continue
        if len(set(values)) == 1 and district == "27126" and name.endswith(("園)", "施設", "園", "事業")):
            continue
        if district == "27103" and name.startswith("児童の入退所"):
            continue
        require(
            name and name not in ("計", "合計", "総計", "小計") and name not in seen,
            "Check the facility list",
        )
        seen.add(name)
        require(
            sheet
            or len(values) > max(indices)
            or (district == "27103" and len(values) == min(indices) + 3),
            "Short municipal row",
        )
        result = []
        for item in group:
            if item in OMITTED:
                result.append(None)
                continue
            match = re.fullmatch(r"([0-9]{1,2})(?:[.]0|\(※[123]\))?", item)
            require(match, "Check the unit or footnote in a vacancy cell")
            result.append(int(match[1]))
        yield result + [None] * (len(AGE) - len(ages))
    require(header and len(seen) > before, "Expected age classes and facility rows")


YEAR = r"(?:(?:令和|R)(\d{1,2})年\)?|(20\d{2})年)"
REFERENCE = re.compile(YEAR + r"(\d\d?)月(\d\d?)日(?:現在|時点(?!で?の?満年齢|で\d+ヶ?月)|の空き)")
APPLICATION = re.compile(
    YEAR
    + r"(\d\d?)月(?:\d\d?日)?(?:(?:から|以降|~)?の?(?:途中)?(?:保育施設)?(?:入所|利用|受入)|以降空き)"
)


def check_measure(title):
    require(
        not re.search("定員|待機|申込者数|入所児童数", title)
        and (re.search("空き|利用可能|受入可能", title) or REFERENCE.fullmatch(title)),
        "Check the nursery vacancy heading",
    )


def check_dates(context, entry):
    """Check both the observation date and any explicit application month."""
    reference = date.fromisoformat(entry["referenceMonth"] + "-01")
    target = date(reference.year + (reference.month == 12), reference.month % 12 + 1, 1)

    def year(era, western):
        return int(era) + 2018 if era else int(western)

    dates = {date(year(e, w), int(m), int(d)) for e, w, m, d in REFERENCE.findall(context)}
    applications = {date(year(e, w), int(m), 1) for e, w, m in APPLICATION.findall(context)}
    # Some wards explicitly define the page's publication day as the reference day.
    if "ホームページ公表日時点" in context and applications:
        dates.update(
            date(int(y), int(m), int(d))
            for y, m, d in re.findall(r"(20\d\d)年(\d\d?)月(\d\d?)日", context)
        )
    require(
        dates == {reference} and applications <= {target},
        "Check the ward reference date and application month",
    )
    return target


def class_header(row):
    labels = "".join(row)
    return all(a in labels for a in AGE) or (NAMES.intersection(row) and any(a in labels for a in AGE))


def html_counts(body, entry):
    grid = Grid(body)
    collected, seen = [], set()
    for end, heading, caption, table in grid.tables:
        rows = list(expand(table))
        header = next((i for i, row in enumerate(rows) if class_header(row)), None)
        if header is None:
            continue
        intro = compact("".join(grid.context[:end]))
        title = heading + caption + "".join("".join(r) for r in rows[:header])
        check_measure(title or intro)
        check_dates(intro + title, entry)
        # A separately labelled infant nursery can publish only its three applicable classes.
        infant = "小規模保育" in caption and not all(a in "".join(rows[header]) for a in AGE)
        ages = AGE[:3] if infant else AGE
        collected.extend(observations(rows, entry["area"], ages=ages, seen=seen))
    require(collected, "No dated nursery tables")
    return collected


def attachment(read, entry, body):
    area = entry["area"]
    url = entry["url"]
    base = local_base(body, url, url.split("/page/")[0] + "/")
    matches = [
        u
        for u, t in Page(body, base).links
        if "空き" in t
        and u.endswith(SHEETS[area])
        and u.startswith(base + "cmsfiles/contents/")
        and str(int(url.rsplit("/", 1)[-1].split(".")[0])) == u.split("/")[-2]
    ]
    require(len(matches) == 1, "Review the monthly ward attachment")
    return read(matches[0], 2 * 1024**2)


def sheet_counts(raw, entry):
    area = entry["area"]
    if area == "27117":
        from family_school_pdfs import pdf_text

        lines = pdf_text(raw).splitlines()
        headings = [i for i, line in enumerate(lines) if compact(line) == "".join(AGE)]
        require(len(headings) == 1, "Check the class order in the vacancy PDF")
        title = compact("".join(lines[: headings[0]]))
        check_measure(title)
        check_dates(title, entry)
        rows = [["施設名", *AGE]]
        for line in lines[headings[0] + 1 :]:
            if not line.strip() or line.lstrip().startswith(("・", "※")):
                continue
            if len(rows) == 1 and re.fullmatch(r"(?:\(?R\d+[.]\d+[.]\d+生?[~)]\)?)+", compact(line)):
                continue
            values = line.split()
            require(
                len(values) > 6
                and not re.fullmatch(r"\d+|-", values[-7])
                and all(re.fullmatch(r"[0-9]{1,2}|-", s) for s in values[-6:]),
                "Unrecognised nursery PDF row",
            )
            rows.append(["".join(values[:-6]), *values[-6:]])
    elif area == "27127":
        book = Workbook(raw)
        rows = list(book.rows().values())
    else:
        import xlrd
        from publish_resident_registry import XLRD_VERSION

        require(xlrd.__version__ == XLRD_VERSION, "Check the pinned XLS reader")
        with xlrd.open_workbook(file_contents=raw) as book:
            (sheet,) = book.sheets()
            require(sheet.nrows < 240 and sheet.ncols < 40, "Unexpected XLS dimensions")
            rows = [sheet.row_values(i) for i in range(sheet.nrows)]
    if area != "27117":
        title = "".join(compact(x) for r in rows[:2] for x in r)
        check_measure(title)
        target = check_dates(title, entry)
        require(
            all(int(m) == target.month for m in re.findall(r"(\d\d?)月(?:途中)?入所", title)),
            "Check attachment measure and month",
        )
    return list(observations(rows, area, sheet=True))


def aggregate(entry, series):
    require(8 <= len(series) <= 160, "Check facility coverage")
    levels = []
    for cells in zip(*series, strict=True):
        numeric = [v for v in cells if v is not None]
        levels.append(
            [
                len(numeric),
                sum(v > 0 for v in numeric) if numeric else None,
                sum(numeric) if numeric else None,
            ]
        )
    return {**entry, "key": "classes", "classes": levels, "facilities": len(series)}


def collect(read, index):
    through, wards = osaka_directory(read, index)
    sheets = read.feed_code == "osaka-nursery-attachments"
    observations = []
    documents = []
    for entry in wards:
        if (entry["area"] in SHEETS) != sheets:
            continue
        if getattr(read, "pace", False):
            sleep(0.55)
        body = read(entry["url"], 2 * 1024**2)
        if sheets:
            if getattr(read, "pace", False):
                sleep(0.55)
            documents.append((entry, attachment(read, entry, body)))
        else:
            observations.append(aggregate(entry, html_counts(body, entry)))
    if sheets:
        from hashlib import sha256

        read.listing = digest([(entry, sha256(body).hexdigest()) for entry, body in documents])
        if read.planning or read.previous_listing == read.listing:
            return through, None
        observations = [aggregate(entry, sheet_counts(raw, entry)) for entry, raw in documents]
    return through, observations


def validate_record(row):
    require(OSAKA_WARDS[row["name"]] == row["area"] and row["key"] == "classes", "Mismatched ward")
    require(
        type(row["facilities"]) is int and 8 <= row["facilities"] <= 160 and len(row["classes"]) == 6,
        "Check nursery coverage and ages",
    )
    for n, available, places in row["classes"]:
        require(
            type(n) is int
            and 0 <= n <= row["facilities"]
            and (
                (n == 0 and available is None and places is None)
                or (
                    n > 0
                    and type(available) is int
                    and type(places) is int
                    and 0 <= available <= n
                    and available <= places <= 99 * available
                )
            ),
            "Missing and explicit vacancies differ",
        )
    require(sum(c[0] for c in row["classes"]) > 0, "No measured values")


def coverage(code, entries):
    uploaded = code == "osaka-nursery-attachments"
    expected = {v for v in OSAKA_WARDS.values() if (v in SHEETS) == uploaded}
    require(
        {r["area"] for r in entries} == expected
        and len(entries) == len(expected)
        and len({r["referenceMonth"] for r in entries}) == 1,
        "Incomplete or mixed release months",
    )
