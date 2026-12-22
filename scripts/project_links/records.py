"""Pin identity evidence to a row in an accepted, append-only observation."""
from hashlib import sha256
import re

from insights.inputs import digest
from insights.project_candidates import _read_file, _strict_json
from project_history_index import PUBLISHED, accepted_observations, index_path, verify_indexes
from project_sources import COLLECTOR_DOMAINS
from verify_project_history import SOURCES, verify

from .assessment import consistent_detail
from .geography import Geography
from .spatial import sections


# A collector name or its publication area is not in general a site's address.
ROUTES = {"osaka-naniwasuji", "tokyo-yurakucho", "tokyo-yurakucho-progress"}
RETAIL = {"osaka-city-retail-inspections", "osaka-retail-new-fy2026"}
CERTIFICATIONS = "mlit-urban-certifications"
ID = re.compile(r"[a-zA-Z0-9_-]{1,96}")
IDENTITY_FIELDS = ("location", "region", "wardName", "wardCode", "municipality", "organizationType",
                   "projectType", "planName", "inspectionType", "lawArticle", "filedOn", "certifiedOn")


def _rows(source, data):
    if source in ROUTES:
        yield "project", "route", "", data["project"], {}
    elif source in RETAIL:
        for i, row in enumerate(data["facts"]["notices"]):
            # Osaka City numbers can recur across notification categories.
            locator = ([row["noticeId"], row["lawArticle"], row["filedOn"]] if "noticeId" in row
                       else [row["municipality"], row["storeName"], row["filedOn"], row["summaryUrl"]])
            yield digest(locator), "notice", f"/facts/notices/{i}", row["storeName"], row
    else:
        kind = "assessment" if source.endswith("-eia") else "certificate" if source == CERTIFICATIONS else "notice"
        for i, row in enumerate(data["projects"]):
            if row["listed"] is True:
                yield row["id"], kind, f"/projects/{i}", row["title"], row


def _identity_fields(row):
    fields = {k: row[k] for k in (*IDENTITY_FIELDS, "scaleNote") if k in row}
    facts = row.get("detail", {}).get("facts", {})
    fields.update({f"detail.facts.{k}": facts[k] for k in ("location", "officialTitle", "title", "projectType")
                   if k in facts})
    for name, values in (("stageDates", row.get("stageDates", {})),
                         ("detail.facts.submissionDates", facts.get("submissionDates", {}))):
        for stage, stamp in values.items():
            if re.fullmatch(r"(?:配慮書|方法書|準備書|評価書)(?:提出|送付|受理)", stage):
                fields[f"{name}.{stage}"] = stamp
    aliases = row.get("aliases", [])
    if not isinstance(aliases, list) or len(aliases) > 30:
        raise ValueError("Malformed alias list")
    fields.update({f"aliases.{i}": v for i, v in enumerate(aliases)})
    return fields


def _proofs(data, row, first_hash):
    # Only a linked, changed reference affects this record. No page-wide ETag,
    # progress date or unrelated listing forces another identity decision.
    documents = [doc["url"] for obj in (row, row.get("detail", {}).get("facts", {}))
                 for doc in obj.get("documents", [])]
    urls = set(documents + row.get("sourceLinks", []))
    urls.update(row[k] for k in ("url", "noticeUrl", "trackUrl", "documentUrl", "summaryUrl") if k in row)
    proofs = data.get("pdfFingerprints", {})
    detail = row.get("detail", {})
    facts = detail.get("facts", {})
    if facts.get("documentUrl"):
        urls.add(facts["documentUrl"])
    # A first PDF fingerprint establishes a baseline, not a change to the listing.
    revisions = {}
    for url in sorted(urls):
        revision = proofs.get(url, {}).get("sha256")
        original = first_hash.setdefault(url, revision) if revision else first_hash.get(url)
        revisions[url] = revision if revision != original else None
        if revision is None and original is not None:
            raise ValueError("Previously observed PDF fingerprint missing")
    # Changes to the developer matter for disambiguation. Do not send the name to the model.
    return digest([revisions, detail.get("url"), row.get("finalDetailUrl"),
                   facts.get("developer"), facts.get("proponent"), facts.get("overview")])


def _read_source(root, source):
    index = _read_file(root, index_path(source))
    observations = accepted_observations(source, index)
    current, first_hash, registrations = {}, {}, {}
    heading_since = None
    for ref in observations:
        stamp = ref["observedAt"]
        path = f"{PUBLISHED}/{source}/{stamp.replace(':', '-')}.json"
        raw = _read_file(root, path)
        if sha256(raw).hexdigest() != ref["sha256"]:
            raise ValueError("Observation digest has changed")
        data = _strict_json(raw)
        if data["source"] != source or data["observedAt"] != stamp:
            raise ValueError("Observation identity has changed")
        if ref == observations[-1] and any(data.get(k) != v for k, v in SOURCES[source].items()):
            raise ValueError(f"Source registration has changed for {source}")
        if source in ROUTES:
            known = ROUTE_HEADINGS.get(data["pageSha256"], (None,))[0] == source
            heading_since = (heading_since or stamp) if known else None
        previous, current = current, {}
        # A withdrawn phase can still explain why two broad names were
        # ambiguous. Never expose it to a model or count it as a listed site.
        if source.endswith("-eia") or source == CERTIFICATIONS:
            for row in data["projects"]:
                if row.get("title"):
                    key = f"{source}:{row['id']}"
                    registrations[key] = {
                        "key": key, "source": source, "title": row["title"], "observedAt": stamp,
                        "coverage": row.get("areaCodes") or data["areaCodes"],
                        "kind": "certificate" if source == CERTIFICATIONS else "assessment",
                    }
        for local, kind, pointer, title, row in _rows(source, data):
            key = f"{source}:{local}"
            if not ID.fullmatch(local) or key in current:
                raise ValueError(f"Missing or ambiguous record key in {source}")
            if "detail" in row and (row.get("finalDetailUrl") or
                                    row["detail"]["url"] != (row.get("trackUrl") or row.get("url"))):
                row = {k: v for k, v in row.items() if k != "detail"}
            fields = _identity_fields(row)
            if any(not isinstance(v, str) or not v.strip() or len(v) > 512
                   or re.search(r"[\x00-\x1f\x7f]", v) for v in (title, *fields.values())):
                raise ValueError(f"Malformed identity fields in {source}")
            areas = row["areaCodes"] if source == CERTIFICATIONS else data["areaCodes"]
            if not isinstance(areas, list) or any(not re.fullmatch("[0-9]{5}", c) for c in areas):
                raise ValueError("Malformed registered area")
            identity = {"key": key, "kind": kind, "title": title, "fields": fields, "coverage": areas}
            signature = digest([identity, data["publisher"], data["url"], _proofs(data, row, first_hash)])
            prior = previous.get(key)
            # A -> removed -> A and A -> B -> A must not revive an old verdict.
            since = prior["validSince"] if prior and prior["signature"] == signature else stamp
            current[key] = {**identity, "source": source, "recordId": local, "signature": signature,
                            "validSince": since, "pointer": pointer, "row": row}
    inactive = {k: v for k, v in registrations.items() if k not in current}
    return current, inactive, {**observations[-1], "historyDigest": digest(observations),
                     **({"pageSha256": data["pageSha256"], "headingSince": heading_since} if source in ROUTES else {}),
                     "domain": COLLECTOR_DOMAINS[source], "publisher": data["publisher"], "url": data["url"],
                     "indexSha256": sha256(index).hexdigest(), "observationCount": len(observations)}


def inventory(root):
    verify_indexes(root)
    verify(root)
    geo = Geography(root)
    records, sources, inactive = {}, {}, {}
    for source in sorted(COLLECTOR_DOMAINS):
        rows, former, sources[source] = _read_source(root, source)
        inactive.update(former)
        for key, row in rows.items():
            original = row.pop("row")
            if not consistent_detail(row):
                original = {k: v for k, v in original.items() if k != "detail"}
            links = geo.resolve(source, row["coverage"], original)
            for item in links:
                if not item["quote"] or item["quote"] not in row["fields"][item["field"]]:
                    raise ValueError("Untraceable location")
            row["locations"] = links
            if parts := sections(geo, row):
                row["sections"] = parts
            # Do not promote the publication area of an assessment to a site.
            codes = {loc["areaCode"] for loc in links}
            if row["kind"] == "route":
                codes.update(row["coverage"])
            row["municipalities"] = sorted(codes)
            row["cities"] = sorted({geo.areas[c]["parent"] if geo.areas[c]["geographyType"] == "designated_city_ward"
                                    else c for c in codes})
            # Navigation to a Census town total does not change identity evidence.
            sites = [{k: v for k, v in link.items() if k != "parentTownId"} for link in links]
            row["fingerprint"] = digest([row.pop("signature"), row["validSince"], sites, row["cities"]])
            records[key] = row
    _route_aliases(records, sources)
    return {"sources": sources, "catalogs": geo.version, "records": records, "inactiveRegistrations": inactive}


# Factual transcription of an official H1. The byte digest is already in
# project-history. A new page cannot silently inherit this equivalence.
ROUTE_HEADINGS = {
    "34b9e021e27cdc71a304c4a8a4a30b813b8db60bc3fa0c360e2fc3a8c7215ab6":
        ("tokyo-yurakucho", "地下鉄8号線(有楽町線)の延伸(豊洲～住吉)"),
}


def _route_aliases(records, sources):
    for source in ROUTES.intersection(sources):
        proof = sources[source]["pageSha256"]
        issuer, heading = ROUTE_HEADINGS.get(proof, (None, None))
        if issuer != source:
            continue
        official = records[source + ":project"]
        for row in records.values():
            if (row["kind"] == "route" and row["title"] == official["title"]
                    and row["coverage"] == official["coverage"]):
                row["routeHeading"] = {"source": source, "title": heading, "pageSha256": proof}
                row["fingerprint"] = digest([row["fingerprint"], row["routeHeading"], sources[source]["headingSince"]])
