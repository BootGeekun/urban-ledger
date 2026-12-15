"""Observe licensed municipal asking prices via the existing source-check and patch pipeline."""

import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from importlib import import_module
import json
import sys
from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory

from market_download import fetch_document
from prepare_housing_starts_update import REPO, make_patch, read_json
from publish_retail_rent import json_bytes
from publish_sale_offers import ADAPTERS, digest, metadata, release
from source_registry import sale_offer_application_through
from source_update_errors import (
    LocalUpdateError, ManualReview, RetrySource, TRANSPORT_ERRORS, fail, source_transport, validate_source,
)


def retained(repo, source):
    value = read_json(repo / "data/raw" / source / "manifest.json")
    if not value["editions"]:
        raise LocalUpdateError("Missing municipal observations")
    return value


def japanese_today():
    return datetime.now(timezone(timedelta(hours=9))).date().isoformat()


def ended_on(source, day):
    through = sale_offer_application_through(source)
    return through if through and day > through else None


def observe(source, existing, *, today=None, fetch=fetch_document):
    adapter = import_module(ADAPTERS[source])
    day = today or japanese_today()
    previous = existing["editions"][-1] if existing["editions"] else None
    if previous is not None:
        release(source, existing)
    if ended_on(source, day):
        if not previous:
            raise ManualReview("The municipal offer has expired")
        return None
    with source_transport(), validate_source():
        adapter.check_terms(fetch)
        body = fetch(adapter.URL, 1024 * 1024)
        rows = sorted(adapter.parse(body), key=lambda r: int(r["id"]))
        if source == "shinshiro-sale-offers":
            adapter.confirm(fetch(adapter.CONFIRM_URL, 1024 * 1024), rows)
        if previous and previous["rows"] == rows:
            return None
        if previous and day <= previous["observedOn"]:
            raise ManualReview("A second change on the same day requires review")
        edition = {"observedOn": day, "rows": rows, "rowsSha256": digest(rows),
                   "sourceSha256": sha256(body).hexdigest()}
        release(source, {**existing, "editions": existing["editions"] + [edition]})
        return edition


def pending_editions(source, accepted, proposed):
    """Carry over only a strict append to the adopted history from the verified review branch."""
    if proposed is None:
        return []
    release(source, proposed)
    history, current = proposed["editions"], accepted["editions"]
    if history[:len(current)] != current or len(history) <= len(current):
        raise LocalUpdateError("The pending sale history diverges from the accepted observations")
    return history[len(current):]


def plan_for(source, existing, edition, pending=None):
    # Bind every unmerged observation to this plan, including a return to an earlier price.
    identity = {"source": source, "base": digest(existing), "rows": edition and edition["rowsSha256"],
                "pending": [] if pending is None else pending}
    return {"changed": edition is not None, "revision": digest(identity), **identity}


def check(source, existing, proposed=None, *, unsubmitted=False, today=None, **options):
    pending = pending_editions(source, existing, proposed)
    history = {**existing, "editions": existing["editions"] + pending}
    day = today or japanese_today()
    edition = observe(source, history, today=day, **options)
    if unsubmitted and pending and edition is None:
        # Keep the revision, observation date and original hash even if GitHub lost the
        # PR creation response and the workflow patch artifact has already expired.
        plan = {**plan_for(source, existing, pending[-1], pending[:-1]), "restore": pending[-1]}
    else:
        plan = plan_for(source, existing, edition, pending)
    if end := ended_on(source, day):
        plan["applicationEndedOn"] = end
    return plan


def prepare(repo, stage, plan, *, source, today=None, **options):
    accepted = retained(repo, source)
    existing = {**accepted, "editions": accepted["editions"] + plan["pending"]}
    day = today or japanese_today()
    end = ended_on(source, day)
    if "restore" in plan:
        existing["editions"].append(plan["restore"])
        actual = check(source, accepted, existing, unsubmitted=True, today=day, **options)
        expected = {key: value for key, value in plan.items() if key != "applicationEndedOn"}
        actual.pop("applicationEndedOn", None)
        if actual != expected:
            raise RetrySource("The municipal price list changed while recovering the review")
        if end:
            print(json.dumps({"applicationEndedOn": end}))
        return write_files(stage, source, existing)
    edition = observe(source, existing, today=day, **options)
    if end:
        print(json.dumps({"applicationEndedOn": end}))
        return []
    if edition is None or plan_for(source, accepted, edition, plan["pending"]) != plan:
        raise RetrySource("The municipal price list changed after the source check")
    existing["editions"].append(edition)
    return write_files(stage, source, existing)


def write_files(stage, source, value):
    files = {
        Path("data/raw", source, "manifest.json"): value,
        Path("data/published", source, "current.json"): release(source, value),
    }
    for name, data in files.items():
        (stage / name).parent.mkdir(parents=True, exist_ok=True)
        (stage / name).write_bytes(json_bytes(data))
    return list(files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=ADAPTERS, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--initial-import", type=Path)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--offline", action="store_true")
    mode.add_argument("--plan", type=Path)
    parser.add_argument("--observation", type=Path, help="Pending proposal from the read-only check job")
    parser.add_argument("--expected-revision")
    parser.add_argument("--patch", type=Path)
    args = parser.parse_args()
    source = args.source
    try:
        if args.offline:
            from verify_public_data import rebuild_release
            with TemporaryDirectory() as tmp:
                rebuild_release(source, Path(tmp))
        elif args.initial_import:
            directory = args.initial_import
            if directory.exists():
                raise LocalUpdateError("Initial import requires a new destination")
            value = {**metadata(source), "editions": []}
            value["editions"].append(observe(source, value))
            write_files(directory, source, value)
        elif args.check:
            existing = retained(REPO, source)
            proposal = read_json(args.observation) if args.observation else None
            if proposal is None:
                plan = check(source, existing)
            else:
                plan = check(source, existing, proposal["manifest"], unsubmitted=proposal["unsubmitted"])
            if end := plan.get("applicationEndedOn"):
                print(f"{source}: application period ended {end} JST; official source not checked.", file=sys.stderr)
            print(json.dumps(plan))
        else:
            plan = read_json(args.plan)
            if not args.patch or not plan["changed"] or args.expected_revision != plan["revision"]:
                raise LocalUpdateError("Missing patch path or invalid checked revision")
            make_patch(REPO, plan, args.patch, prepare_source=prepare, source=source)
    except (OSError, KeyError, TypeError, ValueError, CalledProcessError, *TRANSPORT_ERRORS) as error:
        fail(parser, error)


if __name__ == "__main__":
    main()
