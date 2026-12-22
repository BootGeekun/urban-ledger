"""A one-day, one-response locator for separate trusted Actions jobs.

The public hand-off carries only digests. A missing locator never authorizes
another POST. Files API: https://developers.openai.com/api/reference/resources/files/
"""
from time import time
from uuid import uuid4

from .costs import DraftError
from .provider import FILE, RequestError, digest, identifier, packed, parse_json

HEX = r"[a-f0-9]{64}"
RESPONSE = r"resp_[A-Za-z0-9_-]{1,176}"
LIFETIME = 86400


class ListingError(RequestError):
    """The expected file could not be identified before downloading content."""


def _send(client, endpoint, **kwargs):
    try:
        return client._send(endpoint, **kwargs)
    except RequestError as error:
        raise RequestError(error.status if type(error.status) is int else None) from None
    except Exception:
        raise DraftError("Cannot verify private locator") from None


def _filename(trace):
    return "ledger-response-" + identifier(trace, HEX) + ".json"


def _payload(trace, response_id):
    return packed({"trace": trace, "response_id": identifier(response_id, RESPONSE)}).encode()


def _check(record, filename):
    if not isinstance(record, dict):
        raise DraftError("Invalid locator record")
    created, expires, size = (record.get(k) for k in ("created_at", "expires_at", "bytes"))
    now = time()
    if (record.get("object") != "file" or record.get("purpose") != "user_data"
            or record.get("status") not in (None, "uploaded", "processed")
            or record.get("filename") != filename or type(size) is not int or not 0 < size <= 320
            or type(created) is not int or type(expires) is not int
            or not 0 < created <= now + 120 or expires != created + LIFETIME or expires <= now):
        raise DraftError("Invalid or expired locator record")
    return identifier(record.get("id"), FILE)


def probe(client):
    """Round-trip a one-day synthetic marker before paying for background work.

    Listing permission does not establish that file content is downloadable.
    No response is requested and neither the order nor the case is attached.
    """
    trace = digest(["read-probe", uuid4().hex])
    marker = "resp_probe_" + uuid4().hex
    commitment = save(client, trace, marker)
    if retrieve(client, trace, commitment, digest(marker)) != marker:
        raise DraftError("Cannot verify the return channel")


def save(client, trace: str, response_id: str) -> str:
    """Store only the request trace and response ID. Return the file ID commitment."""
    filename = _filename(trace)
    content = _payload(trace, response_id)
    boundary = "ledger-" + uuid4().hex
    parts = []
    for name, value in (("purpose", "user_data"), ("expires_after[anchor]", "created_at"),
                        ("expires_after[seconds]", str(LIFETIME))):
        parts.extend([f"--{boundary}", f'Content-Disposition: form-data; name="{name}"', "", value])
    parts.extend([f"--{boundary}", f'Content-Disposition: form-data; name="file"; filename="{filename}"',
                  "Content-Type: application/json", "", content.decode(), f"--{boundary}--", ""])
    record = _send(client, "/files", body="\r\n".join(parts).encode(),
                   content_type="multipart/form-data; boundary=" + boundary,
                   request_id=digest(["locator", trace]))
    file_id = _check(record, filename)
    if record["bytes"] != len(content):
        raise DraftError("Unexpected locator size")
    return digest(file_id)


def _locate(client, filename, file_digest):
    default_order = "/files?purpose=user_data&limit=100"
    query = default_order + "&order=desc"
    suffix = ""
    for _ in range(5):
        try:
            page = _send(client, query + suffix)
        except RequestError as exc:
            # Descending order is the default. Only the first page may try
            # omitting the explicit order once. Never drop a cursor or purpose.
            if exc.status != 400 or suffix:
                raise
            query = default_order
            page = _send(client, query)
        if (not isinstance(page, dict) or page.get("object") != "list"
                or not isinstance(page.get("data"), list) or len(page["data"]) > 100
                or type(page.get("has_more")) is not bool or not all(isinstance(f, dict) for f in page["data"])):
            raise DraftError("Invalid locator listing")
        matches = [f for f in page["data"] if digest(identifier(f.get("id"), FILE)) == file_digest]
        if len(matches) > 1:
            raise DraftError("Duplicate locator record")
        if matches:
            record = matches[0]
            return _check(record, filename), record["bytes"]
        if not page["has_more"]:
            break
        if not page["data"] or page.get("last_id") != page["data"][-1]["id"]:
            raise DraftError("Invalid locator cursor")
        suffix = "&after=" + identifier(page["last_id"], FILE)
    raise DraftError("Private locator unavailable")


def retrieve(client, trace: str, file_digest: str, response_digest: str) -> str:
    """GET only. Never read a file chosen by filename alone or fall back to another ID."""
    filename = _filename(trace)
    identifier(file_digest, HEX)
    identifier(response_digest, HEX)
    try:
        file_id, size = _locate(client, filename, file_digest)
    except DraftError as exc:
        raise ListingError(getattr(exc, "status", None)) from None
    raw = _send(client, "/files/" + file_id + "/content", raw=True)
    if not isinstance(raw, bytes) or len(raw) != size:
        raise DraftError("Unexpected locator size")
    response_id = parse_json(raw).get("response_id")
    if raw != _payload(trace, response_id) or digest(response_id) != response_digest:
        raise DraftError("Locator does not match the order")
    return response_id
