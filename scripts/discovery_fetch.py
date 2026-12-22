"""Bounded fetching of official notices and streaming fingerprints of their PDFs."""

from collections import OrderedDict
from email.utils import parsedate_to_datetime
from hashlib import sha256
from http.client import IncompleteRead
import re
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


MIB = 1024 * 1024
MAX_BYTES = 20 * MIB
MAX_PDF_BYTES = 64 * MIB
CHUNK_BYTES = 256 * 1024
CACHE_ENTRIES = 4
PDF_HEADER = b"%PDF-"
ETAG = re.compile(r'(?:W/)?"[!#-~]{0,252}"')
HTTP_DATE = re.compile(r"[A-Za-z]{3}, [0-9]{2} [A-Za-z]{3} [0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2} GMT")
USER_AGENT = "urban-ledger/1.0 (+https://github.com/BootGeekun/urban-ledger)"


def validators(etag, last_modified):
    fields = {}
    if isinstance(etag, str) and ETAG.fullmatch(etag):
        fields["etag"] = etag
    if isinstance(last_modified, str) and HTTP_DATE.fullmatch(last_modified):
        try:
            parsedate_to_datetime(last_modified)
        except ValueError:
            pass
        else:
            fields["lastModified"] = last_modified
    return fields


def response_validators(response):
    return validators(response.headers.get("ETag"), response.headers.get("Last-Modified"))


class OfficialRedirect(HTTPRedirectHandler):
    """Check the actual destination of every redirect before opening it."""

    def __init__(self, approved):
        self.approved = approved

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, self.approved(newurl))


class OfficialFetch:
    def __init__(self, source_url, extra_hosts, *, scope=None):
        source = urlsplit(source_url)
        if not source.hostname or source.netloc != source.hostname:
            raise ValueError("source URL must use an official HTTPS hostname")
        self.hosts = frozenset((source.hostname, *extra_hosts))
        self.scope = scope
        self._approved(source_url)
        self.opener = build_opener(OfficialRedirect(self._redirect))
        self._cache = OrderedDict()

    def _redirect(self, url):
        # A scoped document must not inherit the identity of its redirect target.
        if self.scope is not None:
            raise ValueError("Redirect requires review for this registered project")
        return self._approved(url)

    def _approved(self, url):
        if self.scope is not None and not self.scope(url):
            raise ValueError("URL is outside the registered project")
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc not in self.hosts or parts.netloc != parts.hostname:
            raise ValueError("URL is outside the publisher's HTTPS hosts")
        return urlunsplit((parts.scheme, parts.netloc, quote(parts.path, safe="/%:@!$&'()*+,;=-._~"),
                           quote(parts.query, safe="%=&+/,;?:@"), ""))

    def _open(self, approved_url, conditional=None):
        headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
        if conditional:
            headers.update(conditional)
        request = Request(approved_url, headers=headers)
        return self.opener.open(request, timeout=15)

    @staticmethod
    def _length(response, limit):
        if response.status != 200:
            raise ValueError(f"unexpected HTTP {response.status}")
        length = response.headers.get("Content-Length")
        if length is None:
            return None
        length = int(length)
        if not 0 < length <= limit:
            raise ValueError(f"empty response or exceeds {limit // MIB} MiB")
        return length

    @staticmethod
    def _validate_size(size, declared, limit):
        if not 0 < size <= limit:
            raise ValueError(f"empty response or exceeds {limit // MIB} MiB")
        if declared is not None and size != declared:
            raise ValueError("truncated response or incorrect Content-Length")

    def __call__(self, url):
        """Return at most 20 MiB of HTML or of an original archive."""
        approved = self._approved(url)
        if approved in self._cache:
            self._cache.move_to_end(approved)
            return self._cache[approved][0]
        with self._open(approved) as response:
            declared = self._length(response, MAX_BYTES)
            try:
                body = response.read(MAX_BYTES + 1)
            except IncompleteRead as error:
                raise ValueError("truncated response") from error
            self._validate_size(len(body), declared, MAX_BYTES)
            metadata = response_validators(response)
        self._cache[approved] = (body, metadata)
        if len(self._cache) > CACHE_ENTRIES:
            self._cache.popitem(last=False)
        return body

    def fingerprint(self, url, previous=None):
        """Fingerprint an official PDF up to 64 MiB without retaining its body."""
        fingerprint, _ = self.observe_pdf(url, previous)
        return fingerprint

    def observe_pdf(self, url, previous=None):
        """Return the PDF fingerprint and whether HTTP 304 validated it."""
        approved = self._approved(url)
        if approved in self._cache:
            self._cache.move_to_end(approved)
            body, metadata = self._cache[approved]
            if not body.startswith(PDF_HEADER):
                raise ValueError("official link no longer serves a PDF")
            return {"sha256": sha256(body).hexdigest(), "bytes": len(body), **metadata}, False

        conditional = {}
        prior_metadata = {}
        if (isinstance(previous, dict) and isinstance(previous.get("sha256"), str)
                and re.fullmatch(r"[0-9a-f]{64}", previous["sha256"])
                and type(previous.get("bytes")) is int and len(PDF_HEADER) <= previous["bytes"] <= MAX_PDF_BYTES):
            prior_metadata = validators(previous.get("etag"), previous.get("lastModified"))
            header_names = {"etag": "If-None-Match", "lastModified": "If-Modified-Since"}
            conditional = {header_names[key]: value for key, value in prior_metadata.items()}

        try:
            response = self._open(approved, conditional)
        except HTTPError as error:
            if error.code != 304:
                raise
            with error:
                if not conditional:
                    raise ValueError("HTTP 304 without a verified previous PDF fingerprint") from error
                return ({"sha256": previous["sha256"], "bytes": previous["bytes"],
                         **prior_metadata, **response_validators(error)}, True)

        size = 0
        digest = sha256()
        header = b""
        with response:
            declared = self._length(response, MAX_PDF_BYTES)
            metadata = response_validators(response)
            try:
                while chunk := response.read(min(CHUNK_BYTES, MAX_PDF_BYTES - size + 1)):
                    size += len(chunk)
                    if size > MAX_PDF_BYTES:
                        raise ValueError(f"PDF exceeds {MAX_PDF_BYTES // MIB} MiB")
                    if len(header) < len(PDF_HEADER):
                        header += chunk[:len(PDF_HEADER) - len(header)]
                        if not PDF_HEADER.startswith(header):
                            raise ValueError("official link no longer serves a PDF")
                    digest.update(chunk)
            except IncompleteRead as error:
                raise ValueError("truncated PDF response") from error
            self._validate_size(size, declared, MAX_PDF_BYTES)
        if header != PDF_HEADER:
            raise ValueError("official link no longer serves a PDF")
        return {"sha256": digest.hexdigest(), "bytes": size, **metadata}, False


def official_fetch(source_url, extra_hosts=()):
    return OfficialFetch(source_url, extra_hosts)
