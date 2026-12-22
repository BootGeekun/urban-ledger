"""Reserve undiscounted short-context rates. Money is integer nanodollars throughout."""
from dataclasses import dataclass
from decimal import Decimal
import re

USD = 1_000_000_000
TARGET = 20 * USD
OTHER_MINIMUM = 10 * USD
HARD_LIMIT = 50 * USD
SOL, ASTRA, LUNA = "gpt-6.2-sol", "gpt-6.3-astra", "gpt-6-luna"
RATE_VERSION = "2026-12-20.1"


class DraftError(ValueError):
    """Errors whose messages may be shown without revealing any response or credential."""


def nonnegative(*values):
    if not all(type(n) is int and 0 <= n <= 100_000 * USD for n in values):
        raise DraftError("Invalid nonnegative integer")


def amount(text):
    if type(text) is not str or not re.fullmatch(r"(?:0|[1-9][0-9]{0,4})(?:[.][0-9]{1,9})?", text):
        raise DraftError("Use a nonnegative dollar amount with at most nine decimal places")
    return int(Decimal(text) * USD)


def dollars(value):
    return f"{Decimal(value) / USD:.9f}"


@dataclass(frozen=True)
class Step:
    model: str
    inputs: int
    outputs: int


# https://developers.openai.com/api/docs/pricing
# https://developers.openai.com/api/docs/guides/decisions
# input, cache read, total 30-minute write, total 12-hour write, output.
RATES = {
    SOL: (2000, 100, 2500, 5000, 10000),
    ASTRA: (8000, 400, 10000, 20000, 40000),
    LUNA: (100, 10, 125, 0, 0),  # Decisions only
}
STEPS = {
    "district": Step(SOL, 16384, 2048),
    "decide": Step(LUNA, 8192, 0),
    "prepare": Step(SOL, 49152, 3072),
    "challenge": Step(ASTRA, 49152, 3072),
    "write": Step(SOL, 32768, 4096),
    "verify": Step(SOL, 49152, 2048),
    "stress": Step(SOL, 32768, 2048),
}
NORMAL = ("prepare", "write", "verify")
DEEP = ("prepare", "challenge", "write", "verify", "stress")
AUDIT = ("challenge", "verify")
TRACKS = {"decision": ("decide",), "normal": NORMAL, "deep": DEEP, "audit": AUDIT}


def reserve(step, *, inputs=None):
    item = STEPS[step]
    if inputs is None:
        inputs = item.inputs
    if type(inputs) is not int or not 0 < inputs <= item.inputs:
        raise DraftError("Invalid input allowance")
    rate = RATES[item.model]
    return inputs * max(rate[:4]) + item.outputs * rate[-1]


def ceiling(track):
    return sum(reserve(k) for k in TRACKS[track])


PRIORITY_RESERVE = 3 * ceiling("deep")


def budget_room(*, other, local, pending, project_total=None):
    """Other includes third-party payments, unconfirmed costs and non-overlapping plans.

    The optional provider total can overlap local spending. Use it as an additional
    ceiling, never as proof that older reservations have now cleared.
    """
    nonnegative(other, local, pending)
    headroom = TARGET - max(OTHER_MINIMUM, other) - local - pending
    if project_total is not None:
        nonnegative(project_total)
        headroom = min(headroom, TARGET - project_total - pending, HARD_LIMIT - project_total - pending)
    return max(0, headroom)


def metered(step, body, *, batch=True, eight=False):
    """Return normalized usage and an estimate. Never release unknown costs as zero.

    Batch discounts require a verified parent. Neither Decisions nor the separate
    synchronous comparison receive that discount. Reasoning is included in output.
    """
    if eight and (batch or step != "district" or not isinstance(body, dict) or body.get("service_tier") != "default"):
        raise DraftError("Cannot stack discounts or infer an unverified processing tier")
    item = STEPS[step]
    if not isinstance(body, dict) or body.get("model") != item.model:
        raise DraftError("Check returned model against tariff")
    if body.get("service_tier") not in (None, "default", "batch") or (
            body.get("service_tier") == "batch" and (step == "decide" or not batch)):
        raise DraftError("Unpriced processing tier")
    usage = body.get("usage")
    if not isinstance(usage, dict):
        raise DraftError("Missing usage")
    details = usage.get("input_tokens_details")
    output = usage.get("output_tokens_details", {})
    if not isinstance(details, dict) or not isinstance(output, dict):
        raise DraftError("Missing usage detail")
    n, m = usage.get("input_tokens"), usage.get("output_tokens")
    read = details.get("cached_tokens")
    written = details.get("cache_write_tokens", 0)
    reasoning = output.get("reasoning_tokens", 0)
    nonnegative(n, m, read, written, reasoning)
    nonnegative(usage.get("total_tokens", n + m))
    if (not n or n > 272000 or read + written > n or m < reasoning
            or (step == "decide" and m != 0)
            or usage.get("total_tokens", n + m) != n + m):
        raise DraftError("Inconsistent usage")
    ttl = details.get("cache_write_tokens_details", {})
    if ttl is None and not written:
        ttl = {}
    if not isinstance(ttl, dict):
        raise DraftError("Invalid cache write duration")
    # Unspecified duration for a nonzero cache write is not safe to price as 30m.
    long = ttl.get("ttl_12h_tokens", 0 if step == "decide" or not written else None)
    nonnegative(long)
    short = ttl.get("ttl_30m_tokens", written - long)
    nonnegative(short)
    if long + short != written or (step == "decide" and long):
        raise DraftError("Check cache write duration")
    normal, hit, w30, w12, generated = RATES[item.model]
    gross = (n - read - written) * normal + read * hit + short * w30 + long * w12 + m * generated
    total = gross if step == "decide" or not batch else (gross + 1) // 2
    if eight:
        total = (gross * 3 + 4) // 5  # 40% off, rounded up to the nearest nanodollar.
    return {
        "input": n, "output": m, "read": read, "write30m": short, "write12h": long,
        "reasoning": reasoning, "estimated": total,
        "overrun": n > item.inputs or (step != "decide" and m > item.outputs) or total > reserve(step),
    }
