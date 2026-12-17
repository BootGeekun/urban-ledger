"""Validate the public project-report protocol at its own edition time."""

from datetime import date
from ipaddress import IPv4Address, IPv6Address
import re
from urllib.parse import urlsplit

from .inputs import CODE
from .project_prose import GOALS, plain
from .project_tables import JST, check_table, public_url
from .projects import instant


PUBLIC = {"schemaVersion": 1, "distribution": "public", "visibility": "approved"}
HASH = re.compile(r"[0-9a-f]{64}")
ID = re.compile(r"[a-z0-9][a-z0-9_-]*")
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                   r"(?:\.[0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])")
SAFE_INTEGER = 2**53 - 1
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII | re.IGNORECASE)
URL_AUTHORITY = re.compile(r"(?:\[([0-9a-f:.]+)\]|([a-z0-9.-]+))(?::[0-9]+)?", re.ASCII | re.IGNORECASE)
NUMERIC_LABEL = re.compile(r"(?:[0-9]+|0x[0-9a-f]*)", re.ASCII | re.IGNORECASE)


def _shape(value, required, optional=""):
    fields = set(required.split())
    if not isinstance(value, dict) or not fields <= value.keys() <= fields | set(optional.split()):
        raise ValueError(f"Invalid public report fields: expected {required}")


def _items(value, check, *, nonempty=False):
    if not isinstance(value, list) or (nonempty and not value):
        raise ValueError("Invalid public report list")
    for item in value:
        check(item)


def _id(value):
    if not isinstance(value, str) or value in {"constructor", "prototype"} or not ID.fullmatch(value):
        raise ValueError("Invalid public report identifier")


def _refs(values, known, *, nonempty=False):
    _items(values, _id, nonempty=nonempty)
    if len(set(values)) != len(values) or not set(values) <= known:
        raise ValueError("Unknown or duplicate public report reference")


def _instant(value):
    if not isinstance(value, str) or not STAMP.fullmatch(value):
        raise ValueError("Invalid public report timestamp")
    parsed = instant(value)
    # Use the same millisecond precision as the Worker's Date.parse comparisons.
    return parsed.replace(microsecond=parsed.microsecond // 1000 * 1000)


def _url(value):
    if not isinstance(value, str) or re.search(r"[\s\x00-\x20\x7f\ufeff]", value):
        raise ValueError("Invalid public report URL")
    public_url(value)
    url = urlsplit(value)
    _ = url.port  # urlsplit defers validation of the port until it is read.
    authority = URL_AUTHORITY.fullmatch(url.netloc)
    if not authority:
        raise ValueError("Invalid public report URL host")
    ipv6, hostname = authority.groups()
    if ipv6:
        IPv6Address(ipv6)
        return
    # Use host forms that both urlsplit and the Worker's WHATWG URL parser interpret
    # consistently. Require canonical IPv4 when the final label looks numeric.
    host = hostname.removesuffix(".").lower()
    labels = host.split(".")
    if len(host) > 253 or not all(DNS_LABEL.fullmatch(label) for label in labels):
        raise ValueError("Invalid public report URL host")
    if NUMERIC_LABEL.fullmatch(labels[-1]):
        IPv4Address(host)
    try:
        for label in labels:
            if label.startswith("xn--"):
                label.encode("ascii").decode("idna")
    except UnicodeError as error:
        raise ValueError("Invalid public report URL host") from error


def _day(value):
    if not isinstance(value, str):
        raise ValueError("Invalid public report date")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("Invalid public report date")
    return parsed


def _claim(claim, as_of, sources):
    _shape(claim, "id kind role asOf text evidence state", "publisher eventDate expiresAt")
    _id(claim["id"])
    plain(claim["asOf"])
    plain(claim["text"])
    _refs(claim["evidence"], sources, nonempty=True)
    if (claim["kind"] not in ("actual", "procedure", "context", "target", "estimate", "plan")
            or claim["role"] not in ("current", "history", "context")):
        raise ValueError("Invalid public claim kind or role")
    if "publisher" in claim:
        plain(claim["publisher"])
    if "eventDate" in claim:
        event_day = _day(claim["eventDate"])
        if claim["kind"] in ("actual", "procedure") and event_day > as_of.astimezone(JST).date():
            raise ValueError("An actual event or completed procedure cannot be later than the edition")
    expired = "expiresAt" in claim and _instant(claim["expiresAt"]) <= as_of
    if claim["state"] != ("expired" if expired else "current") or (expired and claim["role"] == "current"):
        raise ValueError("Public claim expiry disagrees with the edition")


def _table(table, as_of, claims, area_code=None):
    _shape(table, "id title dataset unit periodKind periods series summary method caution sources credit", "claimId")
    _id(table["id"])
    for key in ("title", "dataset", "unit", "summary", "method", "caution", "credit"):
        plain(table[key])
    if "claimId" in table:
        _refs([table["claimId"]], claims)
    _items(table["periods"], plain, nonempty=True)
    if "0000" in table["periods"]:
        raise ValueError("Statistical periods must have a positive year")
    _items(table["sources"], _url, nonempty=True)
    if len(set(table["sources"])) != len(table["sources"]) or not isinstance(table["series"], list) or not table["series"]:
        raise ValueError("Missing series or duplicate statistical sources")
    for series in table["series"]:
        _shape(series, "label values", "counts")
        plain(series["label"])
        if not isinstance(series["values"], list) or ("counts" in series and (
                not isinstance(series["counts"], list) or any(value is not None and (
                    type(value) is not int or not 0 <= value <= SAFE_INTEGER
                ) for value in series["counts"])
        )):
            raise ValueError("Invalid report table series or counts")
    try:
        check_table(table, as_of, area_code)
    except OverflowError as error:
        raise ValueError("Statistical value exceeds the public number range") from error


def _index(values, check, *, nonempty=False):
    _items(values, check, nonempty=nonempty)
    result = {value["id"]: value for value in values}
    if len(result) != len(values):
        raise ValueError("Duplicate public report identifier")
    return result


def _reading(reading, claims, tables, *, decision=False):
    _shape(reading, "headline reading claimIds tableIds" + (" changesIf" if decision else ""))
    plain(reading["headline"])
    plain(reading["reading"])
    if decision:
        plain(reading["changesIf"])
    _refs(reading["claimIds"], claims, nonempty=True)
    _refs(reading["tableIds"], tables)


def _project(project, as_of, code):
    _shape(project, "id title category areaCode areaName scope identity basis focus lead reviewBy state "
                    "sources timeline changes related comparisons decisions unknown watch limits")
    _id(project["id"])
    for key in ("title", "category", "areaName", "scope"):
        plain(project[key])
    if (project["areaCode"] != code or project["state"] != "approved" or project["focus"] not in GOALS
            or not isinstance(project["basis"], str) or not HASH.fullmatch(project["basis"])
            or _instant(project["reviewBy"]) <= as_of):
        raise ValueError("Invalid public project's approval, area or review deadline")
    identity = project["identity"]
    _shape(identity, "issuer name anchor record collector site")
    for value in identity.values():
        plain(value)
    sources = project["sources"]
    if not isinstance(sources, dict) or identity["anchor"] not in sources:
        raise ValueError("Invalid sources or identity anchor")
    for source_id, source in sources.items():
        _id(source_id)
        _shape(source, "url locator")
        _url(source["url"])
        plain(source["locator"])
    claims = _index(project["timeline"], lambda claim: _claim(claim, as_of, sources.keys()))
    if not any(claim["role"] == "current" for claim in claims.values()):
        raise ValueError("An approved project requires a current claim")
    tables = _index(project["comparisons"], lambda table: _table(table, as_of, claims.keys(), code))

    def change(value):
        _shape(value, "before after note")
        _refs([value["before"], value["after"]], claims.keys())
        before = claims[value["before"]].get("eventDate")
        after = claims[value["after"]].get("eventDate")
        if before and after and before > after:
            raise ValueError("Inverted public project change dates")
        plain(value["note"])

    def related(value):
        _shape(value, "id title here there note")
        _id(value["id"])
        _id(value["there"])
        _refs([value["here"]], claims.keys())
        plain(value["title"])
        plain(value["note"])

    _items(project["changes"], change)
    _index(project["related"], related)
    _reading(project["lead"], claims.keys(), tables.keys())
    _shape(project["decisions"], " ".join(GOALS))
    for decision in project["decisions"].values():
        _reading(decision, claims.keys(), tables.keys(), decision=True)
    for key in ("unknown", "watch", "limits"):
        _items(project[key], plain)


def validate_area(bundle, code):
    _shape(bundle, "schemaVersion distribution visibility areaCode asOf projects")
    if (not isinstance(code, str) or not CODE.fullmatch(code) or bundle["areaCode"] != code
            or type(bundle["schemaVersion"]) is not int or any(bundle[field] != value for field, value in PUBLIC.items())):
        raise ValueError("Unapproved or mismatched public report bundle")
    as_of = _instant(bundle["asOf"])
    projects = _index(bundle["projects"], lambda project: _project(project, as_of, code), nonempty=True)
    if len({project["areaName"] for project in projects.values()}) != 1:
        raise ValueError("Inconsistent public report area name")
    identities = {(project["identity"]["collector"], project["identity"]["record"]) for project in projects.values()}
    if len(identities) != len(projects):
        raise ValueError("Duplicate official project identity in a public report area")
    for project in projects.values():
        for link in project["related"]:
            other = projects.get(link["id"])
            if (other is None or other is project or link["title"] != other["title"]
                    or not any(claim["id"] == link["there"] for claim in other["timeline"])):
                raise ValueError("Invalid reference to another approved project")
    return projects.keys()
