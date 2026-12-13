"""Exit statuses shared by the scheduled source checks and preparations."""

from contextlib import contextmanager
from http.client import IncompleteRead
from ssl import SSLCertVerificationError
from urllib.error import HTTPError, URLError


class LocalUpdateError(ValueError):
    """A retained input or another local prerequisite failed verification."""


class PublicationPending(ValueError):
    """The release is announced but not all the required inputs have been published."""


class ManualReview(ValueError):
    """The source data failed a validation check."""

    exit_status = 65


class RetrySource(ValueError):
    """The source changed during preparation or is temporarily unavailable."""

    exit_status = 75


TRANSPORT_ERRORS = (URLError, TimeoutError, ConnectionError, IncompleteRead)


def is_transient(error):
    if isinstance(error, HTTPError):
        return error.code in (408, 425, 429) or 500 <= error.code < 600
    if isinstance(error, URLError) and isinstance(error.reason, SSLCertVerificationError):
        return False
    return isinstance(error, TRANSPORT_ERRORS)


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
    status = error.exit_status if isinstance(error, (ManualReview, RetrySource)) else 1
    parser.exit(status, f"{parser.prog}: {error}\n")
