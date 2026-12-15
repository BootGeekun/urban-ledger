"""Check and verify public monthly and periodic REINS reports with independent edition clocks."""
import argparse
import json
from pathlib import Path
from subprocess import CalledProcessError, TimeoutExpired
from tempfile import TemporaryDirectory
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from prepare_housing_starts_update import make_patch
from publish_regional_reins import EAST_ID, ROOT, digest, write_files
from publish_reins_reports import extract, latest, release_files, retained
from publish_retail_rent import json_bytes
from reins_report_sources import GROUPS, Document, discover
from source_update_errors import LocalUpdateError, RetrySource, TRANSPORT_ERRORS, fail, source_transport, validate_source
from update_regional_reins import Client


def observe(source, entries, *, client=None):
    # Both monthly and annual East reports use the same pinned intermediate
    # fallback as the existing East monitor. Hostname and root checks stay on.
    client = client or Client(EAST_ID if GROUPS[source][0].startswith("E") else source)
    accepted = latest(source, entries)
    seen = {x["sha256"] for x in entries}
    changes, bodies = [], {}
    with source_transport(), validate_source():
        docs = discover(source, client.listing)
        for slot, doc in sorted(docs.items()):
            previous = accepted[slot]
            if doc.period < previous["period"]:
                raise RetrySource(f"{slot}: official listing is behind the retained edition")
            same = (doc.url, doc.period) == (previous["url"], previous["period"])
            validator = previous["etag"] if same else ""
            response = client.get(doc.url, etag=validator)
            if response is None:
                if not validator:
                    raise ValueError(f"{slot}: 304 without a matching validator")
                continue
            body, etag = response
            checksum = digest(body)
            if checksum == previous["sha256"]:
                if doc.period != previous["period"]:
                    raise RetrySource(f"{slot}: old body still served for the next edition")
                continue
            if checksum in seen:
                raise ValueError(f"{slot}: repeated or superseded source returned")
            seen.add(checksum)
            changes.append({"slot": slot, "url": doc.url, "period": doc.period, "sha256": checksum})
            bodies[slot] = body, etag
    identity = {"source": source, "base": digest(json_bytes(entries)), "changes": changes}
    return {**identity, "changed": bool(changes), "revision": digest(json_bytes(identity))}, bodies


def prepare(repo, stage, plan, *, source, client=None):
    entries = retained(repo, source)
    checked, bodies = observe(source, entries, client=client)
    if checked != plan or not checked["changed"]:
        raise RetrySource("REINS report changed during verification")
    additions = []
    with validate_source(CalledProcessError, TimeoutExpired, ParseError, BadZipFile, IndexError, StopIteration):
        for item in checked["changes"]:
            doc = Document(item["slot"], item["period"], item["url"])
            additions.append(extract(source, doc, *bodies[doc.slot]))
        files = release_files(repo, source, entries, additions)
        return write_files(stage, files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=GROUPS, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--plan", type=Path)
    mode.add_argument("--offline", action="store_true")
    parser.add_argument("--expected-revision")
    parser.add_argument("--patch", type=Path)
    args = parser.parse_args()
    try:
        if args.offline:
            from verify_public_data import rebuild_release
            with TemporaryDirectory() as tmp:
                rebuild_release(args.source, Path(tmp))
        elif args.check:
            plan, _ = observe(args.source, retained(ROOT, args.source))
            print(json.dumps(plan))
        else:
            plan = json.loads(args.plan.read_bytes())
            if not args.patch or not plan["changed"] or args.expected_revision != plan["revision"]:
                raise LocalUpdateError("Missing patch or mismatched report revision")
            make_patch(ROOT, plan, args.patch, prepare_source=prepare, source=args.source)
    except (OSError, KeyError, TypeError, ValueError, CalledProcessError, TimeoutExpired, *TRANSPORT_ERRORS) as exc:
        fail(parser, exc)


if __name__ == "__main__":
    main()
