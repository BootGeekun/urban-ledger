"""Read private receipts and an optional observed total. Never initiates a request."""
import argparse
from datetime import timedelta
from pathlib import Path
import sys

from . import costs, desk, journal, monthly, provider


def _observation(previous, snapshot, now):
    source = "snapshot"
    if snapshot is None:
        if previous is None:
            return None
        source = "ledger"
        snapshot = {"as_of": previous["as_of"], "project_usd": costs.dollars(previous["project"])}
    if not isinstance(snapshot, dict) or not {"as_of", "project_usd"} <= snapshot.keys():
        raise costs.DraftError("Use a UTC timestamp and the displayed monthly project spend")
    at = journal.stamp(snapshot["as_of"])
    if at > now:
        raise costs.DraftError("Future project spend snapshot")
    if (at.year, at.month) != (now.year, now.month):
        return None
    total = costs.amount(snapshot["project_usd"])
    decreased = False
    if previous:
        saved = journal.stamp(previous["as_of"])
        if saved > at or (saved == at and previous["project"] != total):
            raise costs.DraftError("Stale or conflicting project snapshot")
        decreased = (saved.year, saved.month) == (at.year, at.month) and total < previous["project"]
    return {"source": source, "asOf": at.isoformat(), "fresh": now - at <= timedelta(hours=24),
            "needsReview": decreased,
            "displayedUsd": costs.dollars(total), "overTarget": total > costs.TARGET,
            "gapToTargetUsd": None if decreased else costs.dollars(max(0, costs.TARGET - total))}


def summary(state, now, snapshot=None):
    """Paid is grouped by ledger UTC settlement month. Holds span months.

    The dashboard may already include some or all of these calls. Never add
    the two amounts or turn a gap to the target into a spending permission.
    """
    now = journal.utc(now)
    if state.get("last") and journal.stamp(state["last"]) > now:
        raise costs.DraftError("Clock moved backwards")
    result = journal.snapshot(state, now)
    groups = {}
    unused = unsettled = count = 0
    # Some orders leave a step ready until the runner's receipt arrives.
    # Once handed off, we cannot assume that the paid call has not happened.
    handed_off = {(key, step) for key, step, _ in state.get("handoff", {}).get("requests", [])}
    for key, job in state["jobs"].items():
        for step, part in job["parts"].items():
            if "debit" not in part:
                costs.nonnegative(part["reserve"])
                if part["state"] == "ready" and (key, step) not in handed_off:
                    unused += part["reserve"]
                else:
                    unsettled += part["reserve"]
                continue
            billed = journal.stamp(part["billed"])
            if billed > now:
                raise costs.DraftError("Future settlement")
            if (billed.strftime("%Y-%m") != result["month"]
                    or (part["state"] == "unused" and not part["debit"])):
                continue
            name = part.get("transport")
            if name not in {"batch", "8h", "decisions", "standard"}:
                name = "unclassified"
            row = groups.setdefault(name, {"usageRows": 0, "inputTokens": 0, "cachedInputTokens": 0,
                                           "outputTokens": 0, "total": 0})
            costs.nonnegative(part["debit"])
            row["total"] += part["debit"]
            if "usage" not in part:
                continue
            usage = part["usage"]
            if usage.get("estimated") != part["debit"]:
                raise costs.DraftError("Inconsistent local usage and debit")
            costs.nonnegative(usage["input"], usage["read"], usage["output"])
            if usage["read"] > usage["input"]:
                raise costs.DraftError("Check local token counts")
            row["inputTokens"] += usage["input"]
            row["cachedInputTokens"] += usage["read"]
            row["outputTokens"] += usage["output"]
            row["usageRows"] += 1
            count += 1
    if (costs.dollars(sum(row["total"] for row in groups.values())) != result["estimatedUsd"]
            or costs.dollars(unused + unsettled) != result["heldUsd"]):
        raise costs.DraftError("Check ledger totals")
    for row in groups.values():
        row["estimatedUsd"] = costs.dollars(row.pop("total"))
    result.update(asOf=now.isoformat(), byTransport=groups, countedUsageRows=count,
                  unsentUsd=costs.dollars(unused), unsettledUsd=costs.dollars(unsettled),
                  needsReconciliation=monthly.blocked(state), targetUsd=costs.dollars(costs.TARGET),
                  project=_observation(state.get("statement"), snapshot, now))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, help="Private file containing as_of and project_usd")
    args = parser.parse_args()
    snapshot = None
    if args.snapshot:
        journal.private_location(args.snapshot, journal.ROOT)
        snapshot = provider.parse_json(args.snapshot.read_bytes())
    with journal.open_book(journal.private_dir()) as (state, _):
        print(provider.packed(summary(state, desk.clock(), snapshot)))


if __name__ == "__main__":
    try:
        main()
    except costs.DraftError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except Exception:
        print("Check the local book and spend snapshot", file=sys.stderr)
        sys.exit(1)
