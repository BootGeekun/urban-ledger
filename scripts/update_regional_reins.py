"""Check, refetch and submit verified changes for the regional REINS publications."""

import argparse
from copy import deepcopy
from http.client import IncompleteRead
import json
from pathlib import Path
import ssl
from subprocess import CalledProcessError, TimeoutExpired
from tempfile import TemporaryDirectory
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, Request, build_opener

import chubu_reins
import collect_kinki_stations as stations
import kinki_reins
from prepare_housing_starts_update import make_patch
from publish_regional_reins import (
    ANNUAL, CHUBU, EAST_ID, ETAG, KINKI, ORIGINS, ROOT, WEST, digest, extract, release_files,
    retained, valid_document, write_files,
)
from publish_retail_rent import json_bytes
from regional_reins_pdf import EAST_INDEX, WEST_INDEX, east_latest, west_links
from reins_listing import NoRedirect
from source_update_errors import (
    LocalUpdateError, RetrySource, TRANSPORT_ERRORS, content_length_header, fail, source_transport, validate_source,
)

ISSUER = "https://secure.globalsign.com/cacert/gsgccr46dvtlsca2025.crt"
ISSUER_HASH = "b59410f367b986e98e53a9789a6580553a74be515211d9f6ecb6e8a11e83aeaa"
MAX_BODY = 16 * 1024 * 1024


def issuer_context(certificate):
    # Some East REINS servers send the leaf twice instead of the intermediate.
    # Supply only the pinned intermediate. A root in the OS trust store is still required.
    if digest(certificate) != ISSUER_HASH:
        raise ValueError("Unexpected GlobalSign intermediate")
    context = ssl.create_default_context()
    context.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
    context.load_verify_locations(cadata=certificate)
    return context


def request(url, *, etag="", limit=MAX_BODY, context=None):
    headers = {"Accept-Encoding": "identity", "Cache-Control": "no-cache",
               "User-Agent": "urban-ledger-regional-market/1.0"}
    if etag:
        if not ETAG.fullmatch(etag):
            raise ValueError("Invalid ETag")
        headers["If-None-Match"] = etag
    try:
        response = build_opener(NoRedirect(), HTTPSHandler(context=context)).open(
            Request(url, headers=headers), timeout=35)
    except HTTPError as exc:
        if exc.code == 304 and etag:
            exc.close()
            return None
        raise
    with response:
        length = content_length_header(response.headers)
        if (response.status != 200 or response.geturl() != url
                or response.headers.get("Content-Encoding", "identity").lower() != "identity"
                or (length is not None and (not length.isdecimal() or not 0 < int(length) <= limit))):
            raise ValueError("Unexpected regional source response")
        body = response.read(limit + 1)
        if length is not None and len(body) < int(length):
            raise IncompleteRead(body, int(length) - len(body))
        if not 0 < len(body) <= limit or (length is not None and len(body) != int(length)):
            raise ValueError("Invalid regional source size")
        return body, response.headers.get("ETag", "")


class Client:
    def __init__(self, source, delay=sleep):
        self.source = source
        self.context = None
        self.delay = delay
        self.started = False

    def get(self, url, **kwargs):
        if self.started:
            self.delay(1)
        self.started = True
        try:
            return request(url, context=self.context, **kwargs)
        except URLError as exc:
            if (self.source != EAST_ID or self.context is not None
                    or not isinstance(exc.reason, ssl.SSLCertVerificationError)
                    or exc.reason.verify_code not in (20, 21)):
                raise
        cert, _ = request(ISSUER, limit=16384)
        self.context = issuer_context(cert)
        return request(url, context=self.context, **kwargs)

    def listing(self, url):
        return self.get(url, limit=2 * 1024 * 1024)[0]


def discover(source, listing):
    if source == KINKI:
        return kinki_reins.documents(listing(kinki_reins.ARCHIVE))
    if source == ANNUAL:
        pages = stations.year_pages(listing(stations.INDEX_URL))
        year = max(pages)
        return {str(year): stations.archive_url(listing(pages[year]), year)}
    if source == CHUBU:
        return chubu_reins.documents()
    if source == WEST:
        links = west_links(listing(WEST_INDEX))
        return {max(links): links[max(links)]}
    if source == EAST_ID:
        return east_latest(listing(EAST_INDEX), listing)
    raise ValueError("Unknown regional REINS source")


def observe(source, entries, *, client=None):
    client = client or Client(source)
    latest = {item["id"]: item for item in entries}
    with source_transport(), validate_source():
        documents = discover(source, client.listing)
        if (source != CHUBU and max(documents) < max(latest)):
            raise RetrySource("The public archive is behind the adopted edition")
        changes, bodies = [], {}
        for doc, url in sorted(documents.items()):
            if not valid_document(source, doc, url):
                raise ValueError("Unexpected source link")
            previous = latest.get(doc)
            validator = previous["etag"] if previous and previous["url"] == url else ""
            response = client.get(url, etag=validator)
            if response is None:
                if not validator:
                    raise ValueError("304 without a matching regional validator")
                continue
            body, etag = response
            checksum = digest(body)
            if previous and previous["sha256"] == checksum:
                continue
            if any(old["sha256"] == checksum for old in entries):
                raise ValueError("A superseded or mismatched document reappeared")
            changes.append({"id": doc, "url": url, "sha256": checksum})
            bodies[doc] = (body, etag)
    identity = {"source": source, "base": digest(json_bytes(entries)), "changes": changes}
    return {**identity, "changed": bool(changes), "revision": digest(json_bytes(identity))}, bodies


def prepare(repo, stage, plan, *, source, client=None):
    entries = retained(repo, source)
    checked, bodies = observe(source, entries, client=client)
    if checked != plan or not checked["changed"]:
        raise RetrySource("The regional publication changed between check and preparation")
    additions = []
    with validate_source(CalledProcessError, TimeoutExpired):
        for change in checked["changes"]:
            doc = change["id"]
            entry, data = extract(source, doc, change["url"], *bodies[doc])
            if any(e["id"] == doc and e["through"] > entry["through"] for e in entries):
                raise ValueError("A regional market table went backwards")
            additions.append((entry, data))
        files = release_files(repo, source, entries, additions)
        index = Path("data/published", source, "current.json")
        previous = json.loads((repo / index).read_bytes())
        revised = json.loads(files[index])
        if previous["areas"].keys() - revised["areas"].keys() or revised["through"] < previous["through"]:
            raise ValueError("Regional coverage went backwards")
        return write_files(stage, {path: data for path, data in files.items()
                                   if not (repo / path).exists() or (repo / path).read_bytes() != data})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=ORIGINS, required=True)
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
                raise LocalUpdateError("Missing patch path or mismatched regional revision")
            make_patch(ROOT, plan, args.patch, prepare_source=prepare, source=args.source)
    except (OSError, KeyError, TypeError, ValueError, CalledProcessError, TimeoutExpired, *TRANSPORT_ERRORS) as exc:
        fail(parser, exc)


if __name__ == "__main__":
    main()
