"""Exit statuses and retry hints shared by the scheduled source collectors."""

from contextlib import contextmanager
from datetime import timezone
from email.message import Message
from email.utils import parsedate_to_datetime
from http.client import HTTPException, IncompleteRead
import json
from math import ceil
import os
from pathlib import Path
import re
from ssl import SSLCertVerificationError
from time import time
from urllib.error import HTTPError, URLError

RETRY_HINT_ENV = "COLLECTION_RETRY_HINT"
MAX_RETRY_TIMESTAMP = 9_999_999_999
HTTP_TIME = r"[0-9]{2}:[0-9]{2}:[0-9]{2}"
HTTP_DATE = re.compile(
    rf"(?:[A-Za-z]{{3}}, [0-9]{{2}} [A-Za-z]{{3}} [0-9]{{4}} {HTTP_TIME} GMT"
    rf"|[A-Za-z]+, [0-9]{{2}}-[A-Za-z]{{3}}-[0-9]{{2}} {HTTP_TIME} GMT"
    rf"|[A-Za-z]{{3}} [A-Za-z]{{3}} [ 0-9][0-9] {HTTP_TIME} [0-9]{{4}})"
)


# Imported by the publisher both as a CLI and by the archive helpers. Define
# the exceptions here so __main__ and source_update_pr see the same classes.
class UpdateError(Exception):
    """Review branch or publication failed."""


class RetryableUpdateError(UpdateError):
    """A later run may retry a verified update after checking its base."""


@contextmanager
def archive_transport():
    try:
        yield
    except (OSError, HTTPException) as error:
        # Do not include signed download URLs or raw server responses in the logs.
        raise RetryableUpdateError(f"could not confirm the Release ({type(error).__name__})") from error


class LocalUpdateError(ValueError):
    """A retained input or another local prerequisite failed verification."""


class PublicationPending(ValueError):
    """The release is announced but not all the required inputs have been published."""


class ManualReview(ValueError):
    """The source data failed a validation check."""

    exit_status = 65


class StoredOriginalMatch(ManualReview):
    """A candidate digest matches a receipt for the same target, possibly never adopted."""

    signal = "urban-ledger archive: same-slot-digest"


def review_message(error):
    # A source parse error can include newlines. Only this exception type may
    # emit the separate, fixed terminal line used by the incident reporter.
    detail = " ".join(str(error).splitlines())
    if isinstance(error, StoredOriginalMatch):
        return f"{detail}\n{StoredOriginalMatch.signal}"
    return detail


class RetrySource(ValueError):
    """The source changed during preparation or is temporarily unavailable."""

    exit_status = 75

    def __init__(self, message, *, transport=None):
        super().__init__(message)
        self.retry_hint = retry_hint(transport)

    @classmethod
    def until(cls, message, timestamp):
        """An explicitly dated publisher pause is not an HTTP error or a successful check."""
        if type(timestamp) is not int or not 0 < timestamp <= MAX_RETRY_TIMESTAMP:
            raise ValueError("Invalid source reopening timestamp")
        error = cls(message)
        error.retry_hint = {"kind": "transient", "http_status": 0, "not_before": timestamp}
        return error


TRANSPORT_ERRORS = (URLError, TimeoutError, ConnectionError, IncompleteRead)


def content_length_header(headers):
    """Reject ambiguous framing before a reader applies its own byte limits."""
    value = headers.get("Content-Length")
    transfer = headers.get("Transfer-Encoding")
    if transfer is not None:
        # HTTPResponse decodes exactly "chunked" (case-insensitive). Even
        # trailing whitespace can otherwise expose the framing as content.
        if (value is not None or not isinstance(transfer, str) or transfer.lower() != "chunked"
                or (isinstance(headers, Message) and len(headers.get_all("Transfer-Encoding")) != 1)):
            raise ValueError("Unsupported or ambiguous transfer encoding")
        return None
    if value is not None and isinstance(headers, Message) and len(headers.get_all("Content-Length")) != 1:
        raise ValueError("Invalid or ambiguous Content-Length")
    return value


def declared_length(headers, limit):
    """Accept a single, bounded byte count or a response with no declared size."""
    value = content_length_header(headers)
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,10}", value.strip(" \t")):
        raise ValueError("Invalid or ambiguous Content-Length")
    size = int(value)
    if not 0 < size <= limit:
        raise ValueError(f"Declared length must be between 1 and {limit} bytes")
    return size


def verify_received_size(size, declared, limit):
    """Bounded HTTPResponse.read(n) can return a short body without raising."""
    if declared is not None and size < declared:
        raise ValueError("truncated response") from IncompleteRead(b"", declared - size)
    if not 0 < size <= limit or (declared is not None and size != declared):
        raise ValueError("Unexpected response length")


def transient_http(status):
    return status in (408, 425, 429) or 500 <= status <= 599


def is_transient(error):
    if isinstance(error, HTTPError):
        return transient_http(error.code)
    if isinstance(error, URLError) and isinstance(error.reason, SSLCertVerificationError):
        return False
    return isinstance(error, TRANSPORT_ERRORS)


def retry_after(error):
    """Return the earliest retry time promised by a current HTTP response."""
    if not isinstance(error, HTTPError) or error.headers is None:
        return 0
    value = error.headers.get("Retry-After")
    if not isinstance(value, str):
        return 0
    value = value.strip(" \t")
    now = time()
    try:
        if value.isascii() and value.isdecimal():
            seconds = value.lstrip("0")
            if not 1 <= len(seconds) <= 10:
                return 0
            timestamp = ceil(now) + int(seconds)
        elif HTTP_DATE.fullmatch(value):
            date = parsedate_to_datetime(value)
            timestamp = int(date.replace(tzinfo=timezone.utc).timestamp())
        else:
            return 0
    except (TypeError, ValueError, OverflowError, OSError):
        return 0
    return timestamp if now < timestamp <= MAX_RETRY_TIMESTAMP else 0


def retry_hint(error):
    """Classify a terminal public-source failure from its explicit cause."""
    while error is not None:
        if isinstance(error, (LocalUpdateError, PublicationPending)):
            return None
        if isinstance(error, RetrySource) and error.retry_hint is not None:
            return error.retry_hint
        status = error.code if isinstance(error, HTTPError) else 0
        if status == 403 or is_transient(error):
            return {"kind": "denied" if status == 403 else "transient",
                    "not_before": retry_after(error), "http_status": status}
        if isinstance(error, TRANSPORT_ERRORS):
            return None
        error = error.__cause__
    return None


def record_retry_hint(error):
    """Share only the category, delay and status with the calling workflow."""
    if path := os.environ.get(RETRY_HINT_ENV):
        if hint := retry_hint(error):
            try:
                Path(path).write_text(json.dumps(hint) + "\n", encoding="utf-8")
            except OSError:
                # The original failure and its exit status still need to reach the workflow.
                pass
            return hint
    return None


@contextmanager
def source_transport():
    try:
        yield
    except TRANSPORT_ERRORS as error:
        if is_transient(error):
            raise RetrySource(str(error)) from error
        raise


@contextmanager
def validate_source(*parse_errors):
    try:
        yield
    except (LocalUpdateError, ManualReview, RetrySource, PublicationPending):
        raise
    except (ValueError, KeyError, TypeError, *parse_errors) as error:
        raise ManualReview(str(error)) from error


def fail(parser, error):
    hint = record_retry_hint(error)
    status = error.exit_status if isinstance(error, (ManualReview, RetrySource)) else 1
    if hint and hint["http_status"]:
        # Stable terminal cause for history replay if Actions cannot save a cache.
        parser.exit(status, f"{parser.prog}: HTTP Error {hint['http_status']}: source request failed\n")
    detail = review_message(error) if isinstance(error, ManualReview) else str(error)
    parser.exit(status, f"{parser.prog}: {detail}\n")
