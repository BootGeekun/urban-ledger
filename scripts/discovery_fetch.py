"""Bounded fetching of official notices and streaming fingerprints of their PDFs."""

from collections import OrderedDict
from hashlib import sha256
from http.client import IncompleteRead
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


MIB = 1024 * 1024
MAX_BYTES = 20 * MIB
MAX_PDF_BYTES = 64 * MIB
CHUNK_BYTES = 256 * 1024
CACHE_ENTRIES = 4
PDF_HEADER = b"%PDF-"
USER_AGENT = "urban-ledger/1.0 (+https://github.com/BootGeekun/urban-ledger)"


class OfficialRedirect(HTTPRedirectHandler):
    """Check the actual destination of every redirect before opening it."""

    def __init__(self, approved):
        self.approved = approved

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, self.approved(newurl))


class OfficialFetch:
    def __init__(self, source_url, extra_hosts):
        source = urlsplit(source_url)
        if not source.hostname or source.netloc != source.hostname:
            raise ValueError("source URL must use an official HTTPS hostname")
        self.hosts = frozenset((source.hostname, *extra_hosts))
        self._approved(source_url)
        self.opener = build_opener(OfficialRedirect(self._approved))
        self._cache = OrderedDict()

    def _approved(self, url):
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc not in self.hosts or parts.netloc != parts.hostname:
            raise ValueError("URL is outside the publisher's HTTPS hosts")
        return urlunsplit((parts.scheme, parts.netloc, quote(parts.path, safe="/%:@!$&'()*+,;=-._~"),
                           quote(parts.query, safe="%=&+/,;?:@"), ""))

    def _open(self, approved_url):
        request = Request(approved_url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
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
            return self._cache[approved]
        with self._open(approved) as response:
            declared = self._length(response, MAX_BYTES)
            try:
                body = response.read(MAX_BYTES + 1)
            except IncompleteRead as error:
                raise ValueError("truncated response") from error
            self._validate_size(len(body), declared, MAX_BYTES)
        self._cache[approved] = body
        if len(self._cache) > CACHE_ENTRIES:
            self._cache.popitem(last=False)
        return body

    def fingerprint(self, url):
        """Fingerprint an official PDF up to 64 MiB without retaining its body."""
        approved = self._approved(url)
        if approved in self._cache:
            self._cache.move_to_end(approved)
            body = self._cache[approved]
            if not body.startswith(PDF_HEADER):
                raise ValueError("official link no longer serves a PDF")
            return {"sha256": sha256(body).hexdigest(), "bytes": len(body)}

        size = 0
        digest = sha256()
        header = b""
        with self._open(approved) as response:
            declared = self._length(response, MAX_PDF_BYTES)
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
        return {"sha256": digest.hexdigest(), "bytes": size}


def official_fetch(source_url, extra_hosts=()):
    return OfficialFetch(source_url, extra_hosts)
