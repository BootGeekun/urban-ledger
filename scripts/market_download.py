"""Retrieve MLIT market releases without treating short downloads as bad editions."""

import re
from urllib.request import Request, build_opener

from check_urban_redevelopment_sources import HTML_LIMIT, NoRedirect
from source_update_errors import ManualReview, RetrySource, content_length_header, validate_source


def fetch_document(url, limit):
    request = Request(url, headers={
        "Accept-Encoding": "identity", "Cache-Control": "no-cache", "User-Agent": "urban-ledger-source-audit/1.0",
    })
    with build_opener(NoRedirect()).open(request, timeout=30) as response:
        with validate_source():
            length = content_length_header(response.headers)
        if (response.status != 200 or response.headers.get("Content-Encoding", "identity").lower() != "identity"
                or (length is not None and (not re.fullmatch(r"[0-9]{1,8}", length) or int(length) > limit))):
            raise ManualReview(f"Unexpected official response for {url}")
        body = response.read(limit + 1)
        if length is not None and len(body) < int(length):
            raise RetrySource(f"Incomplete official response for {url}")
        if not body or len(body) > limit or (length is not None and len(body) != int(length)):
            raise ManualReview(f"Unexpected official response size for {url}")
        return body


def fetch_listing(url):
    return fetch_document(url, HTML_LIMIT)
