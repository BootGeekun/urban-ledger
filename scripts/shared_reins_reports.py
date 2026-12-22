"""Compare retained source editions across independently updated REINS outputs."""

from collections import defaultdict
from itertools import chain
import re

import publish_regional_reins
import publish_reins_reports
from source_registry import REGIONAL_REINS, REINS_REPORTS


def reconcile(root):
    # Reuse each family's checks for allowed documents, URLs and edition order.
    def read(sources, load):
        for source in sources:
            for report in load(root, source):
                yield source, report

    return compare(chain(
        read(REGIONAL_REINS, publish_regional_reins.retained),
        read(REINS_REPORTS, publish_reins_reports.retained),
    ))


def compare(entries):
    # A correction supersedes the same report in that period. A rolling URL
    # may legitimately serve a different file every month. Preserve both.
    current = {}
    for source, report in entries:
        if source in REGIONAL_REINS:
            document, period = report["id"], report["through"]
        else:
            document, period = report["slot"], report["period"]
        current[source, document, period] = report

    groups = defaultdict(list)
    for (source, document, period), report in sorted(current.items()):
        groups[period, report["url"]].append(
            {"source": source, "document": document, "sha256": report["sha256"]}
        )

    rows = []
    for (period, url), copies in sorted(groups.items()):
        if len({copy["source"] for copy in copies}) < 2:
            continue
        matched = len({copy["sha256"] for copy in copies}) == 1
        rows.append({"period": period, "url": url, "copies": copies,
                     "state": "matches" if matched else "mismatch"})
    return rows


def summary(rows):
    if not rows:
        return "REINSの共通原本　照合対象なし。"
    conflicts = [row for row in rows if row["state"] != "matches"]
    lines = [f"REINSの共通原本　同じURL・対象期を持つ資料のうち {len(rows) - len(conflicts)}/{len(rows)}件が一致。"]
    if conflicts:
        lines.append("同じ原本を使う別の集計に訂正が届いているか、両方の更新差分を確認してください。")
    # The job summary must not interpolate archive URLs or untrusted text.
    for row in conflicts[:20]:
        period = row["period"] if re.fullmatch(r"[0-9]{4}(?:-[0-9]{2})?", row["period"]) else "対象期要確認"
        copies = []
        for copy in row["copies"]:
            source, document = copy["source"], copy["document"]
            if not re.fullmatch(r"[a-z0-9-]+", source) or not re.fullmatch(r"[A-Za-z0-9:_-]+", document):
                raise ValueError("Unexpected REINS identifier")
            copies.append(f"`{source}`（`{document}`）")
        lines.append(f"- 要確認　{period}　" + "、".join(copies))
    if len(conflicts) > 20:
        lines.append("残りは `python3 -B scripts/source_inventory.py --shared-reports` で確認できます。")
    return "\n".join(lines)
