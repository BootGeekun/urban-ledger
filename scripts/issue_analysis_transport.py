"""Authenticate with GitHub OIDC and send a single OpenAI Responses request."""

from contextlib import closing
from http.client import HTTPException, HTTPSConnection
import json
import os
import re
from urllib.parse import parse_qsl, urlencode, urlsplit


_AUDIENCE = "https://api.openai.com/v1"
_TIMEOUT = 30
_RESPONSE_TIMEOUT = 150
_MAX_RESPONSE_BYTES = 1024 * 1024
_MAX_ERROR_BYTES = 16 * 1024
_BEARER = re.compile(r"[A-Za-z0-9._~+/-]+=*")
_TOKEN_ERRORS = frozenset({
    "invalid_client", "invalid_grant", "invalid_request", "invalid_scope",
    "server_error", "temporarily_unavailable", "unauthorized_client",
    "unsupported_grant_type",
})
_RESPONSE_ERRORS = frozenset({
    "authentication_error", "insufficient_quota", "invalid_request_error",
    "permission_error", "rate_limit_error", "server_error",
})


class TransportError(Exception):
    """A transport failure with a message safe to report in a workflow log."""


def _setting(name, pattern):
    value = os.environ.get(name, "")
    if not re.fullmatch(pattern, value):
        raise TransportError(f"Missing or invalid {name}")
    return value


def _github_endpoint():
    try:
        url = urlsplit(os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL", ""))
        if (
            url.scheme != "https"
            or not (url.hostname or "").endswith(".actions.githubusercontent.com")
            or url.port not in (None, 443)
            or url.username is not None
            or url.fragment
        ):
            raise ValueError
        query = [(key, value) for key, value in parse_qsl(url.query, keep_blank_values=True)
                 if key != "audience"]
    except ValueError:
        raise TransportError("Missing or invalid ACTIONS_ID_TOKEN_REQUEST_URL") from None
    query.append(("audience", _AUDIENCE))
    return url.hostname, f"{url.path or '/'}?{urlencode(query)}"


def _read_json(response, stage, limit):
    body = response.read(limit + 1)
    if len(body) > limit:
        raise TransportError(f"{stage} response exceeded size limit")
    try:
        result = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        raise TransportError(f"{stage} returned invalid JSON") from None
    if not isinstance(result, dict):
        raise TransportError(f"{stage} returned an unexpected JSON value")
    return result


def _http_error(response, stage, error_types):
    message = f"{stage} failed with HTTP {response.status}"
    if error_types and 400 <= response.status < 600:
        try:
            error = _read_json(response, stage, _MAX_ERROR_BYTES).get("error")
        except (TransportError, OSError, HTTPException):
            return TransportError(message)
        if isinstance(error, dict):
            error = error.get("type")
        if isinstance(error, str) and error in error_types:
            message = f"{message} ({error})"
    return TransportError(message)


def _request_json(stage, host, path, *, payload=None, bearer=None, error_types=(), timeout=_TIMEOUT):
    headers = {"Accept": "application/json"}
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    method = "GET"
    body = None
    if payload is not None:
        method = "POST"
        headers["Content-Type"] = "application/json"
        try:
            body = json.dumps(payload, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError, RecursionError):
            raise TransportError(f"{stage} payload is not valid JSON") from None

    # HTTPSConnection performs one request and leaves redirect responses to the caller.
    try:
        with closing(HTTPSConnection(host, timeout=timeout)) as connection:
            connection.request(method, path, body=body, headers=headers)
            with connection.getresponse() as response:
                if not 200 <= response.status < 300:
                    raise _http_error(response, stage, error_types)
                return _read_json(response, stage, _MAX_RESPONSE_BYTES)
    except TimeoutError:
        raise TransportError(f"{stage} request timed out") from None
    except (OSError, HTTPException, ValueError):
        raise TransportError(f"{stage} request failed") from None


def _token(value, stage):
    if not isinstance(value, str) or not _BEARER.fullmatch(value):
        raise TransportError(f"{stage} returned an invalid token")
    return value


def get_access_token(*, for_repair=False) -> str:
    """Exchange the job's GitHub OIDC token for a short-lived OpenAI token."""
    account = "OPENAI_REPAIR_SERVICE_ACCOUNT_ID" if for_repair else "OPENAI_ISSUE_ANALYSIS_SERVICE_ACCOUNT_ID"
    return _exchange(account)


def get_draft_access_token(*, check_batch=False) -> str:
    """Only the editorial workflow's identity. Never fall back to an incident identity."""
    return _exchange("OPENAI_DEVELOPMENT_DRAFTS_SERVICE_ACCOUNT_ID", check_batch=check_batch)


def _exchange(account, *, check_batch=False):
    _setting("OPENAI_WIF_AUDIENCE", re.escape(_AUDIENCE))
    provider = _setting("OPENAI_IDENTITY_PROVIDER_ID", r"idp_[A-Za-z0-9_-]+")
    service_account = _setting(account, r"user-[A-Za-z0-9_-]+")
    credential = _setting("ACTIONS_ID_TOKEN_REQUEST_TOKEN", _BEARER)
    host, path = _github_endpoint()
    identity = _request_json("GitHub OIDC", host, path, bearer=credential)
    exchanged = _request_json(
        "OpenAI token exchange", "auth.openai.com", "/oauth/token",
        payload={
            "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
            "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
            "subject_token": _token(identity.get("value"), "GitHub OIDC"),
            "identity_provider_id": provider,
            "service_account_id": service_account,
        },
        error_types=_TOKEN_ERRORS,
    )
    if check_batch:
        scope = exchanged.get("scope")
        if isinstance(scope, str) and scope.strip():
            print("Explicit Batch write scope:", "present" if "api.batch.write" in scope.split() else "absent")
        else:
            print("Explicit Batch scope not reported")
    return _token(exchanged.get("access_token"), "OpenAI token exchange")


def check_draft_access():
    """Read one page of metadata per service. Do not log any of the returned data."""
    token = get_draft_access_token(check_batch=True)
    errors = []
    for name, endpoint in (("Batch", "/v1/batches?limit=1"), ("Files", "/v1/files?purpose=batch&limit=1")):
        try:
            response = _request_json(name, "api.openai.com", endpoint, bearer=token)
            if response.get("object") != "list" or not isinstance(response.get("data"), list):
                raise TransportError(f"{name} returned an unexpected response")
        except TransportError as exc:
            errors.append(str(exc))
        else:
            print(f"{name} metadata read succeeded")
    if errors:
        raise TransportError(", ".join(errors))


def create_response(access_token: str, payload: dict) -> dict:
    """Send one Responses API request using the exchanged access token."""
    if not isinstance(payload, dict):
        raise TransportError("OpenAI Responses payload must be a JSON object")
    return _request_json(
        "OpenAI Responses", "api.openai.com", "/v1/responses",
        payload=payload, bearer=_token(access_token, "OpenAI token exchange"),
        error_types=_RESPONSE_ERRORS, timeout=_RESPONSE_TIMEOUT,
    )
