"""Local pre-admission checks for Tokyo nursery selection index CSVs. Never estimate odds."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re

from observatory.inputs import csv_rows, columns, compact, require

FIELDS = (
    "全国地方公共団体コード",
    "ID",
    "地方公共団体名",
    "子育て施設ID",
    "子育て施設名称",
    "年齢",
    "年齢区分",
    "最低入所指数",
)
NOTES = {
    "非公開": "withheld",
    "新規受入れなし": "noIntake",
    "欠員あり": "vacancy",
    "1次選考での希望者はすべて入園": "allFirstRound",
    "先行利用調整による地域型卒園児の入所者なし": "noPriorityEntrants",
    "": "blank",
    "-": "dash",
}


def kind(content):
    value = compact(content)
    if value in NOTES:
        return NOTES[value]
    if re.fullmatch(r"[0-9]+([.][0-9]+)?", value):
        return "numeric"
    if re.fullmatch(r"[0-9]+(以上[0-9]+未満|以上|未満|以下)", value):
        return "bound"
    return "unresolved"


def inspect(body):
    require(len(body) <= 4 * 1024**2, "Oversized selection table")
    header, *rows = csv_rows(body)
    base = {"state": "review", "rows": len(rows), "eligibilityRate": None}
    try:
        order = columns(header, FIELDS)
    except ValueError:
        return {**base, "reasons": ["review-heading"]}
    if len(order) != len(header):
        return {**base, "reasons": ["review-schema"]}
    labels = defaultdict(set)
    ids = set()
    classes = defaultdict(Counter)
    observations = set()
    municipalities = set()
    for row in rows:
        require(len(row) == len(header), "Truncated admission record")
        code, id_, municipality, facility, name, age, segment, score = (compact(row[i]) for i in order)
        require(
            re.fullmatch("[0-9]{6}", code)
            and id_
            and name
            and municipality
            and facility.startswith(code)
            and age in ("0", "1", "2", "3", "4", "5")
            and segment,
            "Missing facility, city or age",
        )
        municipalities.add((code, municipality))
        ids.add(id_)
        labels[(facility, age)].add(segment)
        classes[(age, segment)][kind(score)] += 1
        observations.add((facility, age, segment))
    require(len(municipalities) == 1, "Mixed municipalities")
    # CKAN update dates do not identify the admissions year. Repeated groups are never averaged.
    reasons = ["intake-year-unconfirmed"]
    split = sum(len(group) > 1 for group in labels.values())
    if split:
        reasons.append("multiple-rounds-or-classes")
    if len(observations) < len(rows) or len(ids) < len(rows):
        reasons.append("repeated-group-or-id")
    if any(c["unresolved"] for c in classes.values()):
        reasons.append("unknown-marker")
    return {
        **base,
        "reasons": reasons,
        "municipality": next(iter(municipalities))[0],
        "columnOrderChanged": order != list(range(len(order))),
        "facilityAgePairs": len(labels),
        "splitPairs": split,
        "idReuse": len(rows) - len(ids),
        "classes": [
            {"age": a, "classification": s, "observations": sum(c.values()), "status": dict(c)}
            for (a, s), c in sorted(classes.items())
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    require(
        args.file.is_file() and args.file.stat().st_size <= 4 * 1024**2, "Expected a small local file"
    )
    print(json.dumps(inspect(args.file.read_bytes()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
