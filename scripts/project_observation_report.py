"""Report project observation coverage without echoing source data."""
import errno
from http.client import RemoteDisconnected
import os
import socket
import sys
from urllib.error import HTTPError, URLError

from discovery_validation import DiscoveryReason, DiscoveryValidationError
from project_sources import COLLECTOR_DOMAINS, PROJECT_SOURCES


def observation_heading(collector):
    domain = COLLECTOR_DOMAINS[collector]
    return f"## {PROJECT_SOURCES[domain].name} (`{domain}`) · `{collector}`"


def report_observation(message):
    text = f"{message}\n\n"
    sys.stderr.write(text)
    if target := os.environ.get("GITHUB_STEP_SUMMARY"):
        try:
            with open(target, "a", encoding="utf-8") as summary:
                summary.write(text)
        except OSError:
            print("Warning — could not write the observation step summary", file=sys.stderr)


def safe_observation_error(error):
    """Keep known transport categories and omit URLs, response text and parser input."""
    if isinstance(error, HTTPError) and type(error.code) is int and 400 <= error.code <= 599:
        return f"HTTP Error {error.code}"
    if isinstance(error, URLError):
        error = error.reason
    if isinstance(error, TimeoutError):
        return "timed out"
    if isinstance(error, RemoteDisconnected):
        return "Remote end closed connection without response"
    if isinstance(error, (ConnectionError, socket.gaierror)):
        causes = {
            errno.ECONNRESET: "Connection reset by peer",
            errno.ECONNREFUSED: "Connection refused",
            errno.ECONNABORTED: "Software caused connection abort",
            socket.EAI_AGAIN: "Temporary failure in name resolution",
        }
        if cause := causes.get(error.errno):
            return cause
    if (isinstance(error, DiscoveryValidationError)
            and type(error.reason) is DiscoveryReason):
        return f"Response or observation validation failed [{error.reason.value}]"
    if isinstance(error, ValueError):
        return "Response or observation validation failed"
    return "Collection operation failed"
