#!/usr/bin/env python3
"""Shortlist regional draft candidates from the accepted public release, offline."""
import argparse
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
import re
import sqlite3
import subprocess
import sys

import draft_regional_insight as draft
from insight_comparisons import release as comparisons
from insights import budget


# A signal counts only when the current purpose cites every required same-area fact.
FOCUS_FACTS = {
    "population_down_households_up": {"population", "households"},
    "natural_social_opposite": {"movement"},
    "net_migration_social_opposite": {"movement"},
    "age_65_plus_count_share_opposite": {"age_65_plus"},
    "land_trends_opposite": {"land_price", "land_sites"},
    "land_sites_up_rent_flat": {"land_sites", "rent_change"},
    "rental_starts_up_population_down": {"rental_starts", "population"},
    **{
        f"{kind}_{signal}": {f"{kind}_contract"}
        for kind in ("condo", "land")
        for signal in (
            "unit_price_total_price_opposite", "unit_price_up_count_down", "unit_price_up_count_down_two_months",
        )
    },
}
BASE_PATH = f"data/published/{draft.DATASET}"
MAX_SHORTLIST = 50


def focus(document, selected):
    available = {fact["id"] for fact in selected["evidence"]}
    return sorted({signal for signal in document["signals"]
                   if signal in FOCUS_FACTS and FOCUS_FACTS[signal] <= available})


def git_read(root, *args):
    # Explicit environment keeps Git local even in a partial clone.
    result = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(root), *args],
        capture_output=True, timeout=30, check=False,
        env={"GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "", "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1",
             "GIT_CONFIG_GLOBAL": "/dev/null"},
    )
    if result.returncode != 0:
        raise draft.DraftError("Baseline commit or required public data is unavailable locally")
    return result.stdout


class Baseline:
    def __init__(self, root, revision):
        self.root = root
        self.revision = revision
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision):
            raise draft.DraftError("Baseline must be a full local Git commit SHA")
        if git_read(root, "cat-file", "-t", revision) != b"commit\n":
            raise draft.DraftError("Baseline SHA must name a commit")
        path = f"{BASE_PATH}/current.json"
        entry = git_read(root, "ls-tree", revision, "--", path)
        if entry and not entry.startswith(b"100644 blob "):
            raise draft.DraftError("Baseline public manifest is not a regular file")
        self.manifest = draft.validate_manifest(json.loads(self.blob("current.json"))) if entry else None
        self.checksums = self.manifest["sha256"] if self.manifest else {}

    def blob(self, relative):
        return git_read(self.root, "cat-file", "blob", f"{self.revision}:{BASE_PATH}/{relative}")

    def area(self, code, document, checksum):
        if code not in self.checksums:
            return None
        expected = self.checksums[code]
        if checksum == expected:
            return document
        data = self.blob(f"areas/{code}.json")
        if sha256(data).hexdigest() != expected:
            raise draft.DraftError("Baseline area checksum mismatch")
        return json.loads(data)


def change(baseline, previous, code, purpose, selected, signals):
    if baseline is None:
        return "uncompared"
    if previous is None:
        return "new"
    try:
        earlier = draft.select_document(baseline.manifest, previous, code, purpose)
    except draft.NoSelection:
        return "new"
    if draft.evidence_key(earlier) != draft.evidence_key(selected) or focus(previous, earlier) != signals:
        return "changed"
    return "unchanged"


def shortlist(published, *, baseline=None, mode="monthly", changed_only=False,
              purposes=draft.PURPOSES, limit=10, recorded=()):
    manifest = draft.read_manifest(published)
    reasons = Counter()
    changes = Counter()
    candidates = []
    for code, checksum in sorted(manifest["sha256"].items()):
        document = draft.area_document(published, manifest, code)
        previous = baseline.area(code, document, checksum) if baseline else None
        for purpose in purposes:
            try:
                selected = draft.select_document(manifest, document, code, purpose)
            except draft.NoSelection as exc:
                reasons[str(exc)] += 1
                continue
            signals = focus(document, selected)
            difference = change(baseline, previous, code, purpose, selected, signals)
            changes[difference] += 1
            changed = difference in {"new", "changed"}
            if (changed_only and not changed) or (mode == "monthly" and not (signals or changed)):
                continue
            assessment = draft.estimate(draft.payload_for(selected), selected)
            if assessment["fingerprint"] in recorded:
                reasons["Draft request already recorded"] += 1
                continue
            candidates.append({
                **assessment, "areaName": selected["baseAreaName"], "change": difference,
                "signals": signals, "evidence": [fact["id"] for fact in selected["evidence"]],
            })

    def order(candidate):
        signals = candidate["signals"]
        sustained = any(signal.endswith("_two_months") for signal in signals)
        return (-sustained, -len(signals), candidate["change"] != "new", candidate["change"] == "unchanged",
                candidate["areaCode"], draft.PURPOSES.index(candidate["purpose"]))

    # Keep the shortlist geographically broad. The detailed eligibility counts still cover each purpose.
    best_by_area = {}
    for candidate in sorted(candidates, key=order):
        best_by_area.setdefault(candidate["areaCode"], candidate)
    selected = list(best_by_area.values())[:limit]
    return {
        "mode": mode, "baseline": baseline.revision if baseline else None,
        "changedOnly": changed_only, "releaseVersion": manifest["version"],
        "areasScanned": len(manifest["sha256"]), "purposesScanned": list(purposes),
        "readingsScanned": len(manifest["sha256"]) * len(purposes),
        "baseAreasNoLongerPublished": len(baseline.checksums.keys() - manifest["sha256"].keys()) if baseline else 0,
        "readingChanges": dict(sorted(changes.items())), "skipped": dict(sorted(reasons.items())),
        "candidateReadings": len(candidates), "candidateAreas": len(best_by_area), "limit": limit,
        "candidates": selected,
    }


def review_summary(result):
    """Public Actions summary. No text, credentials or private draft history."""
    mode = "四半期の全件点検" if result["mode"] == "quarterly" else "月次の差分点検"
    changes = result["readingChanges"]
    checks = result["readingsScanned"]
    candidates = result["candidates"]
    total = sum((Decimal(item["reservedUsd"]) for item in candidates), Decimal(0))
    codes = "、".join(f"{item['areaCode']}（{item['purpose']}）" for item in candidates)
    lines = [f"### 追加分析の候補　{mode}", "",
             f"{checks:,}件中、新規 {changes.get('new', 0):,}件、変更 {changes.get('changed', 0):,}件、"
             f"根拠不足等で保留 {sum(result['skipped'].values()):,}件。",
             f"このうち、地元の根拠が再開発調査表の記載差だけで保留したのは"
             f"{result['skipped'].get(draft.SURVEY_ONLY, 0):,}件です。",
             f"候補は{result['candidateAreas']:,}地域の計{result['candidateReadings']:,}件です。"]
    if candidates:
        lines.extend(["", f"地域ごとに1件選んだ上位{len(candidates)}件の予約額の試算は {total:.6f} USD です。",
                      "", codes])
    return "\n".join([*lines, "", "候補の選定だけを行いました。API利用・予算予約ともに0件です。", ""])


def comparison_plan(published, state, now, *, purpose=None, limit=MAX_SHORTLIST):
    """Read-only review queue. Reuse checked work before considering new reservations."""
    month = now.astimezone(timezone.utc).strftime("%Y-%m")
    available, floor, blocked, records = budget.planning_snapshot(state, month)
    remaining = available
    ledger = comparisons.Comparisons(published)
    counts, rows, stale = Counter(), [], []
    # Start with the childcare comparison cohort. This order is not a ranking of places.
    for code in sorted(ledger.release["areas"], key=lambda k: (k.endswith("000"), k)):
        if code in ledger.withdrawn:
            continue
        try:
            template, public = ledger.checked_page(code)
        except comparisons.ChangedInputs:
            stale.append(code)
            continue
        for key, reading in template["readings"].items():
            if purpose and key != purpose:
                continue
            if comparisons.template_only(template):
                counts["template-only"] += 1
                continue
            selected = ledger.selection(code, key, template)
            request = draft.estimate(draft.payload_for(selected), selected)
            cost = max(floor, budget.reserve_cost(request["estimatedInputTokens"], request["maxOutputTokens"]))
            prior = records.get(request["fingerprint"])
            if public["readings"][key]["method"] == "ai-assisted":
                action = "published"
            elif prior == "saved":
                action = "reuse"
            elif prior and prior != "auth_rejected":
                action = "held"
            elif blocked or cost > remaining:
                action = "template"
            else:
                action = "retry-auth" if prior else "candidate"
                remaining -= cost
            counts[action] += 1
            rows.append({
                "areaCode": code, "areaName": template["areaName"], "purpose": key, "action": action,
                "inputDigest": reading["inputDigest"], "fingerprint": request["fingerprint"],
                "evidence": reading["evidence"], "estimatedReservationUsd": budget.dollars(cost),
            })
    return {
        "mode": "comparison", "monthUTC": month, "monthlyLimitUsd": budget.dollars(budget.MONTHLY_LIMIT),
        "availableUsd": budget.dollars(available), "plannedReservationUsd": budget.dollars(available - remaining),
        "remainingAfterPlanUsd": budget.dollars(remaining), "blockedByOverrun": blocked,
        "releaseVersion": ledger.release["version"], "changedInputs": stale, "withdrawn": ledger.withdrawn,
        "readingsScanned": sum(counts.values()), "actions": counts, "items": rows[:limit],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("monthly", "quarterly"))
    parser.add_argument("--comparison", action="store_true", help="Plan multi-source drafts against the private balance")
    parser.add_argument("--base", help="Compare with this full, locally available commit SHA")
    parser.add_argument("--changed", action="store_true", help="Only new or changed readings (requires --base)")
    parser.add_argument("--actions-summary", action="store_true",
                        help="Print public review counts without opening any local draft history")
    parser.add_argument("--purpose", choices=draft.PURPOSES, help="Limit the review to one purpose")
    parser.add_argument("--limit", type=int, default=10, help="Show at most this many areas (1 through 50)")
    args = parser.parse_args(argv)
    if args.comparison and (args.mode or args.base or args.changed or args.actions_summary):
        parser.error("--comparison is a separate local review and accepts only --purpose and --limit")
    if args.changed and not args.base:
        parser.error("--changed requires --base")
    if args.actions_summary and not args.base:
        parser.error("--actions-summary requires --base")
    if not 1 <= args.limit <= MAX_SHORTLIST:
        parser.error("--limit must be between 1 and 50")
    try:
        if args.comparison:
            result = comparison_plan(
                draft.ROOT / "data/published", draft.state_path(), datetime.now(timezone.utc),
                purpose=args.purpose, limit=args.limit,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        baseline = Baseline(draft.ROOT, args.base) if args.base else None
        result = shortlist(
            draft.ROOT / "data/published", baseline=baseline, mode=args.mode or "monthly", changed_only=args.changed,
            purposes=(args.purpose,) if args.purpose else draft.PURPOSES, limit=args.limit,
            recorded=() if args.actions_summary else budget.recorded_fingerprints(draft.state_path()),
        )
        print(review_summary(result) if args.actions_summary else json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (draft.DraftError, budget.BudgetError) as exc:
        print(f"Regional draft selection stopped. {exc}", file=sys.stderr)
    except (OSError, subprocess.SubprocessError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError):
        print("Regional draft selection stopped. Check the local baseline, public release or budget ledger", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
