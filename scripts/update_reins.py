"""Check RETPC monthlies and prepare a verified data-only patch for one report."""

import argparse
from hashlib import sha256
import json
import re
from pathlib import Path
from shutil import copytree
import subprocess
from tempfile import TemporaryDirectory

from prepare_housing_starts_update import REPO, make_patch, read_json
from publish_reins import (
    ACTIVITY, ATTRIBUTIONS, CONTRACTS, START, SUMMARY_START, manifest_for, months, published_on,
    read_manifest, release_files, table_file, write_files,
)
from publish_retail_rent import json_bytes
from reins_listing import PDF_LIMIT, fetch, latest_month, report_links, report_url
from source_update_errors import (
    LocalUpdateError, ManualReview, RetrySource, TRANSPORT_ERRORS, fail, source_transport, validate_source,
)


def seed_months(dataset, latest):
    if dataset == ACTIVITY:
        return months(START[dataset], latest)
    # One 13-month table per year covers the history with overlaps.
    # Start with the first December issue using the current suppression rule.
    return ["2018-12", *(f"{y}-11" for y in range(2019, 2026)), *months(SUMMARY_START, latest)]


def extract_pages(dataset, month, pdf):
    if not pdf.startswith(b"%PDF") or len(pdf) > PDF_LIMIT:
        raise ValueError("Invalid REINS PDF")
    try:
        body = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", "-layout", "-", "-"],
            input=pdf, check=True, capture_output=True, timeout=45,
        ).stdout.decode()
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as error:
        raise ValueError("Unable to read the RETPC PDF") from error
    pages = body.rstrip("\n\f").split("\f")
    if len(pages) != (16 if dataset == CONTRACTS else 8):
        raise ValueError("Unexpected RETPC report length")
    # Retain the credited statistics and evidence needed for offline rebuilds.
    # Omit cover contacts, illustrations and unrelated report text.
    cover = pages[0].strip().splitlines()
    titles = [line.strip() for line in cover if line.strip().startswith("指定流通機構の")]
    if len(titles) != 1:
        raise ValueError("Expected a single monthly report title")
    retained = {"1": [cover[0].strip(), titles[0]]}
    for num in (range(6, 17) if dataset == CONTRACTS else (4, 7, 8)):
        retained[str(num)] = [" ".join(line.split()) for line in pages[num - 1].splitlines() if line.strip()]
    if dataset == CONTRACTS and month >= SUMMARY_START:
        for num in (2, 4):
            # Only the first table on these pages is used, not the graphs below it.
            table = re.split(r"\n[ \t]*\n+", pages[num - 1].strip())
            if len(table) < 3:
                raise ValueError("Missing regional REINS summary")
            retained[str(num)] = [" ".join(line.split()) for line in table[1].splitlines()]
    return retained


def retain(raw, dataset, month, pdf):
    pages = extract_pages(dataset, month, pdf)
    digest = sha256(pdf).hexdigest()
    url = report_url(dataset, month)
    table = {"sourceAttribution": ATTRIBUTIONS[dataset], "source": url, "pdfSha256": digest, "pages": pages}
    content = (json.dumps(table, ensure_ascii=False, indent=2) + "\n").encode()
    name = table_file(month, digest)
    path = raw / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as f:
        f.write(content)
    return {
        "month": month, "releasedOn": published_on(pages["1"][0]), "url": url, "file": name,
        "pdfSha256": digest, "pdfBytes": len(pdf), "tableSha256": sha256(content).hexdigest(),
    }


def initial_import(dataset, output, *, fetcher=fetch):
    """Create a standalone seed tree. Never overwrite a checkout's existing history."""
    if output.exists():
        raise LocalUpdateError("Initial import requires a new output directory")
    with source_transport(), validate_source():
        latest = latest_month(dataset, fetch=fetcher)
        links = report_links(dataset, seed_months(dataset, latest), latest, fetch=fetcher)
        with TemporaryDirectory(dir=output.parent) as tmp:
            stage = Path(tmp)
            raw = stage / "raw" / dataset
            entries = [retain(raw, dataset, month, fetcher(url)) for month, url in links.items()]
            (raw / "manifest.json").write_bytes(json_bytes(manifest_for(dataset, entries)))
            write_files(stage / "published" / dataset, release_files(raw, dataset))
            stage.rename(output)


def previous_correction(entry, fetcher):
    """Recheck the pinned issue once when the publisher switches to a new month."""
    pdf = fetcher(entry["url"])
    return {} if sha256(pdf).hexdigest() == entry["pdfSha256"] else {entry["month"]: pdf}


def observe(dataset, adopted, fetcher):
    latest = latest_month(dataset, fetch=fetcher)
    if latest < adopted["through"]:
        raise ManualReview("The RETPC listing predates the retained report")
    # Hash the latest publication even if the link has not changed. On a missed
    # run verify every intervening month against the official archive.
    due = months(adopted["through"], latest)[1:] or [latest]
    links = report_links(dataset, due, latest, fetch=fetcher)
    corrections = previous_correction(adopted["editions"][-1], fetcher) if latest > adopted["through"] else {}
    return {**corrections, **{month: fetcher(url) for month, url in links.items()}}


def plan_for(dataset, adopted, issues):
    stamps = {month: sha256(pdf).hexdigest() for month, pdf in issues.items()}
    previous = adopted["editions"][-1]
    changed = stamps != {previous["month"]: previous["pdfSha256"]}
    if changed and set(stamps.values()).intersection(item["pdfSha256"] for item in adopted["editions"]):
        raise ManualReview("The RETPC listing reverted to an earlier PDF")
    candidate = {"dataset": dataset, "base": sha256(json_bytes(adopted)).hexdigest(), "issues": stamps}
    return {"changed": changed, "revision": sha256(json_bytes(candidate)).hexdigest(), "candidate": candidate}


def check(dataset, adopted, *, fetcher=fetch):
    with source_transport(), validate_source():
        return plan_for(dataset, adopted, observe(dataset, adopted, fetcher))


def prepare(repo, stage, plan, *, dataset, fetcher=fetch):
    raw, published = (Path("data") / layer / dataset for layer in ("raw", "published"))
    adopted = read_manifest(repo / raw, dataset)
    if plan["changed"] is not True or plan["candidate"]["dataset"] != dataset:
        raise LocalUpdateError("Expected a changed plan for the selected RETPC series")
    with source_transport(), validate_source():
        issues = observe(dataset, adopted, fetcher)
        if plan_for(dataset, adopted, issues) != plan:
            raise RetrySource("The RETPC listing or PDF changed after the source check")
    copytree(repo / raw, stage / raw)
    with validate_source(IndexError):
        entries = [retain(stage / raw, dataset, m, pdf) for m, pdf in issues.items()]
        updated = manifest_for(dataset, adopted["editions"] + entries)
        (stage / raw / "manifest.json").write_bytes(json_bytes(updated))
        files = release_files(stage / raw, dataset)
        write_files(stage / published, files)
    print(f"{dataset}: {len(entries)} monthly report(s) through {updated['through']}")
    return [raw / "manifest.json", *(raw / item["file"] for item in entries), *(published / f for f in files)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=START, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--plan", type=Path)
    mode.add_argument("--initial-import", type=Path, help="New destination for a one-time full remote import")
    parser.add_argument("--expected-revision")
    parser.add_argument("--patch", type=Path)
    args = parser.parse_args()
    try:
        if not args.plan and (args.patch or args.expected_revision):
            raise LocalUpdateError("Preparing an update requires --plan")
        if args.initial_import:
            initial_import(args.source, args.initial_import)
        elif args.check:
            adopted = read_manifest(REPO / "data/raw" / args.source, args.source)
            print(json_bytes(check(args.source, adopted)).decode().strip())
        else:
            plan = read_json(args.plan)
            if args.patch is None or plan["revision"] != args.expected_revision:
                raise LocalUpdateError("Provide the checked revision and a new patch path")
            make_patch(REPO, plan, args.patch, prepare_source=prepare, dataset=args.source)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError, *TRANSPORT_ERRORS) as error:
        fail(parser, error)


if __name__ == "__main__":
    main()
