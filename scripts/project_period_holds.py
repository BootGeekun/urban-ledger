"""Quarantine a detail page as a unit, including dates inferred from its text."""

from datetime import date
from hashlib import sha256
import json
import re
import unicodedata

from project_periods import DETAIL_SOURCES, RULE, ReversedPeriod, detail_periods


def field_id(source, key):
    # Identify the procedure without putting publisher text in diagnostics.
    return sha256(json.dumps([source, *key], ensure_ascii=False).encode()).hexdigest()


def printed_date(value):
    day = date.fromisoformat(value)
    names = [str(day.year)]
    for era, offset in (("令和", 2018), ("平成", 1988), ("昭和", 1925)):
        if day.year > offset:
            year = day.year - offset
            names.append(era + (r"(?:元|0?1)" if year == 1 else f"0?{year}"))
    return rf"(?:{'|'.join(names)})年0?{day.month}月0?{day.day}日"


def visible_text(body):
    """Collect possible literal ranges once, only on a page with a contradiction."""
    from lxml import html
    from lxml.etree import ParserError

    try:
        tree = html.fromstring(body, parser=html.HTMLParser(encoding="utf-8"))
    except (ValueError, ParserError):
        return ""
    nodes = tree.xpath("//text()[not(ancestor::script or ancestor::style or ancestor::template)]")
    return "\n".join("".join(unicodedata.normalize("NFKC", node).split()) for node in nodes)


def explicit_range(text, label, start, end):
    """Positive evidence only. Both years must literally occur in the same labeled range."""
    names = r"(?:閲覧期間|縦覧期間|縦覧等期間)" if label == "viewingPeriod" else re.escape(label)
    pattern = re.compile(rf"{names}:?{printed_date(start)}(?:から|~|〜){printed_date(end)}")
    return pattern.search(text) is not None


def detail_hold(source, row, facts, body):
    """A skipped/missing field is not evidence of recovery. Never copy its inferred dates."""
    anchors = set()
    conflicts = {}
    text = None
    for key, start, end in detail_periods(source, row["id"], facts):
        field = field_id(source, key)
        anchors.update(((field, "start", start), (field, "end", end)))
        if start > end:
            if text is None:
                text = visible_text(body)
            evidence = "explicit" if explicit_range(text, key[-1], start, end) else "unconfirmed"
            conflicts[field, start, end] = dict(field=field, start=start, end=end, evidence=evidence)
    for item in row.get("periodHold", {}).get("ranges", []):
        # A procedure may have several viewings. A different one cannot clear this hold.
        if not any((item["field"], side, item[side]) in anchors for side in ("start", "end")):
            conflicts[item["field"], item["start"], item["end"]] = item
    if conflicts:
        return {"rule": RULE, "ranges": [conflicts[k] for k in sorted(conflicts)]}
    return None


def check_hold(source, row, previous, observed):
    """Quarantine metadata cannot legitimize a change to the last checked facts."""
    if "periodHold" not in row:
        if "periodHold" in previous:
            detail = row.get("detail", {})
            if (detail.get("factsObservedAt") != observed or
                    detail_hold(source, previous, detail.get("facts", {}), b"")):
                raise ValueError("Missing inspection period recovery evidence")
        return
    hold = row["periodHold"]
    if (source not in DETAIL_SOURCES or not isinstance(hold, dict) or set(hold) != {"rule", "ranges"}
            or hold["rule"] != RULE or not isinstance(hold["ranges"], list) or not hold["ranges"]
            or row.get("detail") != previous.get("detail")):
        raise ValueError("Invalid inspection period hold or changed detail")
    seen = set()
    for item in hold["ranges"]:
        if (not isinstance(item, dict) or set(item) != {"field", "start", "end", "evidence"}
                or not isinstance(item["field"], str) or not re.fullmatch("[0-9a-f]{64}", item["field"])
                or item["evidence"] not in ("explicit", "unconfirmed")):
            raise ValueError("Invalid inspection period evidence")
        period = ReversedPeriod(item["start"], item["end"])
        key = item["field"], period
        if key in seen:
            raise ValueError("Duplicate inspection period evidence")
        seen.add(key)
