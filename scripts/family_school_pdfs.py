"""Read full municipal tables and the separate, partial annual club report."""

from collections import Counter, defaultdict
import re
import subprocess
from unicodedata import normalize

from family_school_sources import normalized


ALIASES = {
    ("青森県", "鯵ケ沢町"): "鰺ケ沢町",
    ("福島県", "飯館村"): "飯舘村",
    ("福岡県", "須恵町"): "須惠町",
    ("高知県", "梼原町"): "檮原町",
}
CLUB_FIELDS = ("registered", "waiting", "needsSupport")
CLUB_DASH = "表記の市町村は、放課後児童健全育成事業を実施していない市町村である。"
CLUB_STAR = "子どもの居場所事業を実施し人数は把握しているが、待機児童がその事業を利用していない市町村である。"
REPORT_STAR = "対象児童の範囲が「小学校6年生まで」以外の自治体です。"
MEDICAL_TITLE = "こども医療費に対する助成の実施状況調査"
MEDICAL_HEADER = "対象年齢所得制限一部自己負担都道府県名市区町村名" + "通院入院" * 3


def pdf_text(body):
    if not body.startswith(b"%PDF-") or len(body) > 16 * 1024**2:
        raise ValueError("Expected a municipal survey PDF")
    try:
        result = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", "-", "-"], input=body,
                                capture_output=True, check=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("Could not read municipal survey PDF with pdftotext (Poppler)") from error
    return result.stdout.decode("utf-8")


def _key(prefecture, name):
    town = normalized(name).replace("ヶ", "ケ")
    return prefecture, ALIASES.get((prefecture, town), town)


def _municipal_index(municipalities):
    index = {_key(*k): v for k, v in municipalities.items()}
    if len(index) != len(municipalities) or len(set(index.values())) != len(index):
        raise ValueError("Ambiguous municipal name or code in the register")
    return index


def _medical_condition(age, income, copay):
    if (not re.fullmatch(r"就学前|[1-9][0-9]?歳年度末", age) or income not in ("有", "無")
            or copay not in ("有", "無")):
        raise ValueError("Unrecognized medical aid eligibility, means test or copayment")
    return {"ageLimit": age, "incomeLimit": income == "有", "copayment": copay == "有"}


def parse_medical(text, year, municipalities):
    """Retain the six reported fields separately from the student-only footnote."""
    title = f"別紙3{MEDICAL_TITLE}(市区町村用)(令和{year - 2018}年4月1日時点)"
    if not normalized(text).startswith(title + MEDICAL_HEADER):
        raise ValueError(f"Expected municipal medical aid appendix 3 for {year}")
    index = _municipal_index(municipalities)
    expected = Counter(pref for pref, _ in index)
    observed = Counter()
    entries = defaultdict(list)
    notes = []
    for number, page in enumerate(text.split("\f"), 1):
        if not page.strip():
            continue
        # Poppler can split or combine header lines as spacing changes.
        # Consume the exact header in order, then require every row to parse.
        heading = (title if number == 1 else "") + MEDICAL_HEADER
        for line in page.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if heading:
                part = normalized(stripped)
                if not heading.startswith(part):
                    raise ValueError(f"Unrecognized medical aid headings on page {number}")
                heading = heading[len(part):]
                continue
            if stripped.startswith("※"):
                notes.append(stripped.removeprefix("※").strip())
                continue
            parts = re.sub(r"\s+※", "※", normalize("NFKC", line)).split()
            if len(parts) != 9 or not parts[1].isdecimal():
                raise ValueError(f"Invalid medical aid row on page {number}: {stripped}")
            pref, serial, town, out_age, in_age, out_income, in_income, out_pay, in_pay = parts
            code = index.get(_key(pref, town.removesuffix("※")))
            if not code or not 1 <= int(serial) <= expected[pref]:
                raise ValueError(f"Unknown medical aid municipality: {pref}{town}")
            observed[pref] += 1
            entries[code].append({
                "outpatient": _medical_condition(out_age, out_income, out_pay),
                "inpatient": _medical_condition(in_age, in_income, in_pay),
                "note": town.endswith("※"),
            })
        if heading:
            raise ValueError(f"Incomplete medical aid headings on page {number}")
    if expected != observed:
        raise ValueError(f"Incomplete or excessive medical aid rows for {year}")
    marked = any(entry["note"] for rows in entries.values() for entry in rows)
    if len(notes) != int(marked) or (marked and not notes[0]):
        raise ValueError("Missing or ambiguous student eligibility footnote")
    rows = {}
    for code in sorted(index.values()):
        matches = entries[code]
        if len(matches) != 1:
            # The 2025 document repeats 安堵町 and omits 吉野町. Never
            # infer an omitted municipality from the printed order.
            rows[code] = {"status": "duplicate" if matches else "missing", "outpatient": None,
                          "inpatient": None, "note": None}
        else:
            entry = matches[0]
            rows[code] = {"status": "reported", **entry, "note": notes[0] if entry["note"] else None}
    return rows


def _integer(raw):
    if not re.fullmatch(r"(?:0|[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+)", raw):
        raise ValueError(f"Invalid after-school club count: {raw!r}")
    return int(raw.replace(",", ""))


def _club_values(registered, waiting, needs_support):
    starred = needs_support.endswith("*")
    raw = (registered, waiting, needs_support.removesuffix("*"))
    if not starred and all(s in ("-", "−", "―", "ー") for s in raw):
        return {"status": "notImplemented", **dict.fromkeys(CLUB_FIELDS), "note": None}
    counts = list(map(_integer, raw))
    if counts[2] > counts[1] or (starred and counts[1] != counts[2]):
        raise ValueError("Inconsistent waiting and support counts in after-school club bulletin")
    return {"status": "implemented", **dict(zip(CLUB_FIELDS, counts)), "note": CLUB_STAR if starred else None}


def _check_prefectures(text, sums):
    totals = {}
    for line in text.splitlines():
        cells = line.split()
        if len(cells) == 7 and cells[0].isdecimal() and cells[1] in sums:
            if cells[1] in totals:
                raise ValueError("Repeated after-school club prefecture total")
            totals[cells[1]] = list(map(_integer, cells[2::2]))
    if sums != totals:
        raise ValueError("After-school club prefecture totals do not agree")


def parse_clubs(text, year, municipalities):
    """Read both columns of the complete municipal table, excluding ranking and comparison pages."""
    pages = normalize("NFKC", text).split("\f")
    front = normalized(pages[0])
    target = re.search(r"対象:放課後児童クラブを実施している自治体([0-9,]+)市区町村", front)
    if (not target or f"令和{year - 2018}年度放課後児童クラブの実施状況(速報値)" not in front
            or f"調査時点:令和{year - 2018}年5月1日" not in front):
        raise ValueError(f"Wrong after-school club bulletin for {year}")
    headings = [idx for idx, page in enumerate(pages) if page.strip().startswith("各市町村の状況")]
    if len(headings) != 1:
        raise ValueError("Missing or repeated municipal after-school club section")
    start = headings[0]
    intro = normalized("".join(pages[:start]))
    if (not re.search(r"「[-−―ー]」" + CLUB_DASH, intro)
            or "「*」表記の市町村は、" + CLUB_STAR not in intro):
        raise ValueError("After-school club dash or star footnote changed")
    index = _municipal_index(municipalities)
    sums = {p: [0, 0, 0] for p, _ in index}
    prefectures = "|".join(map(re.escape, sorted(sums)))
    pattern = re.compile(rf"(?<!\S)({prefectures})\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)")
    labels = ("各市町村の状況", "居場所確保", "都道府県名市町村名登録児童数待機児童数", "要支援児童数")
    rows, national = {}, None
    for page in pages[start:]:
        heading = normalized(page)
        if any(label not in heading for label in labels[1:]):
            raise ValueError("Unexpected after-school club table headings")
        for line in page.splitlines():
            line = re.sub(r"(?<=[0-9])\s+\*", "*", line)
            for match in pattern.finditer(line):
                pref, town, *counts = match.groups()
                code = index.get(_key(pref, town))
                if not code or code in rows:
                    raise ValueError(f"Unknown or repeated after-school club municipality: {pref}{town}")
                result = _club_values(*counts)
                rows[code] = result
                if result["status"] == "implemented":
                    for i, key in enumerate(CLUB_FIELDS):
                        sums[pref][i] += result[key]
            residue = pattern.sub("", line).strip()
            if not residue or normalized(residue) in labels or re.fullmatch(r"-\s*[0-9]+\s*-", residue):
                continue
            if residue.startswith("総計") and national is None:
                national = list(map(_integer, residue.split()[1:]))
            else:
                raise ValueError(f"Unexpected after-school municipal row: {residue}")
        if national is not None:
            break
    if (set(rows) != set(index.values())
            or sum(row["status"] == "implemented" for row in rows.values()) != _integer(target[1])):
        raise ValueError("After-school club coverage differs from the survey")
    if national != [sum(column) for column in zip(*sums.values())]:
        raise ValueError("After-school club national total does not agree")
    _check_prefectures("\n".join(pages[1:start]), sums)
    return rows


def _report_cities(lines, year, index, national):
    """The left column switches from prefectures to designated cities. The right lists core cities."""
    columns = [f"令和{year - 2018}年", f"令和{year - 2019}年", "増減"]
    if len(lines) < 2 or lines[0].split() != ["No", "都道府県名", *columns, "No", "中核市名", *columns]:
        raise ValueError("Unexpected club report city year columns")
    # Serial numbers run down the left column before continuing in the right column.
    first = re.sub(r"△\s+", "△", lines[1]).split()
    if len(first) != 10 or first[0] != "1":
        raise ValueError("Unexpected club report city column layout")
    core_start = _integer(first[5])
    labels = ("都道府県合計", "指定都市合計", "中核市合計", "総合計")
    groups = {name: [] for name in labels}
    totals, rows = {}, {}
    city_header = False
    for line in lines[1:]:
        cells = re.sub(r"△\s+", "△", line).split()
        if cells[:5] == ["No", "指定都市名", *columns] and not city_header:
            city_header = True
            cells = cells[5:]
        while cells:
            if cells[0] in labels:
                key = cells.pop(0)
                if key in totals:
                    raise ValueError("Repeated club report subtotal")
            else:
                if len(cells) < 5:
                    raise ValueError("Incomplete club report city row")
                key, town = _integer(cells.pop(0)), cells.pop(0)
                if key in rows:
                    raise ValueError("Repeated club report city row")
            if len(cells) < 3:
                raise ValueError("Incomplete club report year comparison")
            current, prior = map(_integer, cells[:2])
            delta = cells[2]
            cells = cells[3:]
            if current - prior != _integer(delta.removeprefix("△")) * (-1 if delta.startswith("△") else 1):
                raise ValueError("Inconsistent club report year comparison")
            if key in labels:
                totals[key] = current, prior
            else:
                rows[key] = town, current, prior

    prefectures = {pref for pref, _ in index}
    if (not city_header or sorted(rows) != list(range(1, len(rows) + 1))
            or {rows[i][0] for i in rows if i <= len(prefectures)} != prefectures):
        raise ValueError("Missing club report city or prefecture row")
    names = defaultdict(list)
    for (_, town), code in index.items():
        if town.endswith("市"):
            names[town].append(code)
    result = {}
    for i, (town, count, prior) in rows.items():
        group = 0 if i <= len(prefectures) else 1 if i < core_start else 2
        for label in (labels[group], labels[3]):
            groups[label].append((count, prior))
        if group:
            if len(names[town]) != 1 or names[town][0] in result:
                raise ValueError(f"Unknown, ambiguous or repeated city in club report: {town}")
            result[names[town][0]] = count
    if (any(not values or totals.get(key) != tuple(map(sum, zip(*values))) for key, values in groups.items())
            or totals["総合計"][0] != national):
        raise ValueError("Club report subtotals or national total disagree")
    return result


def _report_threshold(lines, index):
    header = "都道府県名市区町村名待機児童数" * 2
    if not lines or normalized(lines[0]) != header:
        raise ValueError("Unexpected club report threshold columns")
    entries, empty, rows = {}, set(), {}
    for line in lines[1:]:
        if line.startswith("(※)"):
            break
        cells = re.sub(r"\s+\*", "*", line).split()
        while cells:
            serial = _integer(cells.pop(0))
            if serial in entries or serial in empty:
                raise ValueError("Repeated club report threshold row")
            if not cells:
                # The form prints unused row numbers after the last municipality.
                empty.add(serial)
                continue
            if len(cells) < 3:
                raise ValueError("Incomplete club report threshold row")
            pref, town, raw = cells[:3]
            cells = cells[3:]
            code = index.get(_key(pref, town.removesuffix("*")))
            waiting = _integer(raw)
            if not code or code in rows or waiting < 50:
                raise ValueError(f"Invalid club report threshold entry: {pref}{town}")
            rows[code] = {"waiting": waiting, "note": REPORT_STAR if town.endswith("*") else None}
            entries[serial] = waiting
    else:
        raise ValueError("Missing club report threshold notes")
    if (not entries or sorted(entries) != list(range(1, len(entries) + 1))
            or [entries[i] for i in sorted(entries)] != sorted(entries.values(), reverse=True)):
        raise ValueError("Missing or out-of-order club report threshold rows")
    return rows


def parse_club_report(text, year, municipalities):
    """Return only explicitly named May observations. Never backfill missing towns from a total."""
    pages = normalize("NFKC", text).split("\f")
    stamp = f"令和{year - 2018}年5月1日"
    front = normalized(pages[0])
    title = f"令和{year - 2018}年放課後児童健全育成事業(放課後児童クラブ)の実施状況({stamp}現在)"
    total = re.search(r"利用できなかった児童数\(待機児童数\)全体:([0-9,]+)人", front)
    if not front.startswith(title) or not total:
        raise ValueError(f"Wrong annual club report for {year}")

    def table(heading):
        matches = [(i, page) for i, page in enumerate(pages, 1) if normalized(page).startswith(heading)]
        if len(matches) != 1:
            raise ValueError(f"Missing or repeated club report table: {heading}")
        number, page = matches[0]
        if not normalized(page).startswith(heading + "(単位:人)") or stamp + "こども家庭庁調査" not in normalized(page):
            raise ValueError("Wrong club report table period or unit")
        lines = [line.strip() for line in page.splitlines() if line.strip()
                 and normalized(line) not in (stamp + "こども家庭庁調査", f"-{number}-")]
        return number, lines[2:]

    index = _municipal_index(municipalities)
    city_page, city_lines = table("利用できなかった児童数(待機児童数)(都道府県・指定都市・中核市別対前年入り)")
    national = _integer(total[1])
    cities = _report_cities(city_lines, year, index, national)
    threshold_page, lines = table("利用できなかった児童(待機児童)が50人以上いる市町村")
    if "市区町村名右の*は、対象児童の範囲が「小学校6年生まで」以外" not in normalized("".join(lines)):
        raise ValueError("Club report age-range footnote changed")
    rows = _report_threshold(lines, index)
    for code, count in cities.items():
        if (code in rows) != (count >= 50) or (code in rows and rows[code]["waiting"] != count):
            raise ValueError(f"Conflicting club report tables for {code}")
        rows.setdefault(code, {"waiting": count, "note": None})
    if sum(row["waiting"] for row in rows.values()) > national:
        raise ValueError("Named municipalities exceed the national club waiting count")
    return rows, city_page, threshold_page
