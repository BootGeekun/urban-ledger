"""Only the fixed OpenAI endpoints needed by the private development desk.

No SDK retries or redirects. Never put tokens, remote text or signed URLs in errors.
The caller must persist a sending marker before every chargeable operation.
"""
from hashlib import sha256
import json
import os
import re
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from .costs import DraftError

API = "https://api.openai.com/v1"
MAX_SIZE = 8 * 1024 * 1024
FILE = r"file[-_][A-Za-z0-9_-]{1,176}"
BATCH = r"batch_[A-Za-z0-9_-]{1,176}"
TERMINAL = {"completed", "cancelled", "expired", "failed"}
PENDING = {"validating", "in_progress", "finalizing", "cancelling"}


def packed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return sha256(packed(value).encode()).hexdigest()


def parse_json(raw):
    def pairs(items):
        if len(dict(items)) != len(items):
            raise DraftError("Duplicate JSON key")
        return dict(items)

    def invalid(_):
        raise DraftError("Non-finite value")

    try:
        value = json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)
        if type(value) is not dict:
            raise ValueError
        packed(value).encode()
        return value
    except (TypeError, ValueError, RecursionError, UnicodeError):
        raise DraftError("Invalid JSON object") from None


def identifier(value, pattern):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise DraftError("Unexpected API identifier")
    return value


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class RequestError(DraftError):
    def __init__(self, status=None):
        self.status = status
        super().__init__(f"OpenAI HTTP {status}" if status else "OpenAI request unconfirmed")


class OpenAI:
    def __init__(self, key):
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", key):
            raise DraftError("Missing or invalid credential")
        self._key = key
        self._opener = build_opener(NoRedirect())

    @classmethod
    def local(cls):
        return cls(os.environ.get("OPENAI_API_KEY"))

    def _send(self, endpoint, *, body=None, request_id=None, content_type="application/json", raw=False):
        headers = {"Authorization": "Bearer " + self._key, "Accept": "application/octet-stream" if raw else "application/json"}
        if request_id is not None:
            headers["X-Client-Request-Id"] = identifier(request_id, r"[a-f0-9]{64}")
        if body is not None:
            if not isinstance(body, bytes):
                body = packed(body).encode()
            if len(body) > MAX_SIZE:
                raise DraftError("Request too large")
            headers["Content-Type"] = content_type
        req = Request(API + endpoint, data=body, headers=headers)
        try:
            with self._opener.open(req, timeout=70) as response:
                data = response.read(MAX_SIZE + 1)
                if len(data) > MAX_SIZE:
                    raise DraftError("API result too large")
        except HTTPError as exc:
            exc.close()
            raise RequestError(exc.code) from None
        except DraftError:
            raise
        except Exception:
            raise RequestError() from None
        return data if raw else parse_json(data)

    def decide(self, data, trace):
        return self._send("/decisions", body=data, request_id=trace)

    def respond(self, body, trace):
        """Separate, explicitly requested Standard trial. No Batch discount."""
        return self._send("/responses", body={**body, "service_tier": "default"}, request_id=trace)

    def check(self):
        for path in ("/batches?limit=1", "/files?limit=1&purpose=batch"):
            if self._send(path).get("object") != "list":
                raise DraftError("Check Batch and Files access")

    def upload(self, rows, trace):
        identifier(trace, r"[a-f0-9]{64}")
        if not rows or len(rows) > 32 or len({r["custom_id"] for r in rows}) != len(rows):
            raise DraftError("Invalid group size or duplicate request")
        if len({r["body"]["model"] for r in rows}) != 1 or any(
            r["url"] != "/v1/responses" or r["method"] != "POST" or r["body"].get("background")
            for r in rows
        ):
            raise DraftError("Expected independent, same-model Responses requests")
        # A Files permission alone cannot run or reconcile a batch. In
        # particular, don't create even the input file when Batch GET is denied.
        self.check()
        boundary = "ledger-" + uuid4().hex
        parts = []
        for name, value in (("purpose", "batch"), ("expires_after[anchor]", "created_at"),
                            ("expires_after[seconds]", "259200")):
            parts.extend([f"--{boundary}", f'Content-Disposition: form-data; name="{name}"', "", value])
        content = "".join(packed(row) + "\n" for row in rows)
        parts.extend([f"--{boundary}",
                      f'Content-Disposition: form-data; name="file"; filename="ledger-{trace}.jsonl"',
                      "Content-Type: application/jsonl", "", content, f"--{boundary}--", ""])
        result = self._send("/files", body="\r\n".join(parts).encode(), request_id=trace,
                            content_type="multipart/form-data; boundary=" + boundary)
        if result.get("purpose") != "batch" or result.get("bytes") != len(content.encode()):
            raise DraftError("Check uploaded file")
        return identifier(result.get("id"), FILE)

    def submit(self, input_id, trace):
        return self._send("/batches", request_id=trace, body={
            "endpoint": "/v1/responses", "input_file_id": identifier(input_id, FILE),
            "completion_window": "24h", "metadata": {"ledger": trace},
            "output_expires_after": {"anchor": "created_at", "seconds": 259200},
        })

    def retrieve(self, batch_id):
        return self._send("/batches/" + identifier(batch_id, BATCH))

    def find(self, trace, identities, *, recover=False):
        """Resolve only previous submissions; never pass remote file IDs through dispatch."""
        suffix = ""
        matches = set()
        for _ in range(5):
            page = self._send("/batches?limit=100" + suffix)
            for item in page["data"]:
                if (digest((item.get("metadata") or {}).get("ledger")) == trace
                        and digest([None if recover else item["id"], item["input_file_id"]]) == identities):
                    if not recover:
                        return self.retrieve(item["id"])
                    matches.add(identifier(item["id"], BATCH))
            if page.get("has_more") is False:
                if recover:
                    return self.retrieve(matches.pop()) if len(matches) == 1 else None
                break
            suffix = "&after=" + identifier(page["last_id"], BATCH)
        if recover:
            return None  # Partial list or more than one match. No release or retry.
        raise DraftError("Prior batch unavailable")

    def content(self, file_id):
        return self._send("/files/" + identifier(file_id, FILE) + "/content", raw=True)
