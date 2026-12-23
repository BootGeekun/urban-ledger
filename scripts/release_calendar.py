"""Publication cadence in JST. A temporary window is a hint, never a retry override."""

from calendar import monthrange
from datetime import date, datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
LIVE = 13
MONTHLY = 6 * 24 + 13
QUARTERLY = 14 * 24
ANNUAL = 30 * 24
MULTI_YEAR = 60 * 24

# Only narrow, approved watch windows. These are not publication guarantees.
# Each triple is (month or None for every month, first day, number of days).
# The first check cannot cut a preceding successful check shorter than 13 h.
WINDOWS = {
    "nta-road-maps": (7, 1, 2),
    "retail-rent": (None, 19, 3),
    "land-prices": (3, 17, 3),
    "prefecture-land-price-survey": (9, 16, 3),
}


# Dates for one edition must not become annual windows in subsequent years.
ONE_OFF = {
    "address-format": (
        (datetime(2027, 1, 27, 9, tzinfo=JST), 2),  # town format transition
        (datetime(2027, 2, 1, 9, tzinfo=JST), 2),  # first day after the planned freeze
    ),
    "population-table-calendar": (
        (datetime(2027, 1, 22, 9, tzinfo=JST), 2),  # small-area migration, 2025 census
    ),
}


def publication_due(day):
    """A planned publication is eligible only from its stated day in Japan."""
    published = date.fromisoformat(day)
    return published.isoformat() == day and published <= datetime.now(JST).date()


def deadline(source, hours, checked, now):
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Expected current time with a timezone")
    if checked is None or not 0 < checked <= now.timestamp():
        return now
    last = datetime.fromtimestamp(checked, timezone.utc)
    regular = last + timedelta(hours=hours)
    if regular <= now:
        return now
    for start, length in ONE_OFF.get(source, ()):
        candidate = max(now, start, last + timedelta(hours=LIVE))
        if candidate < start + timedelta(days=length):
            regular = min(regular, candidate.astimezone(timezone.utc))
    window = WINDOWS.get(source)
    if not window:
        return regular
    month, day, length = window
    local = now.astimezone(JST)
    # Include the next window even when the normal interval crosses a year.
    for offset in range(4):
        year, index = divmod(local.year * 12 + local.month - 1 + offset, 12)
        if month and month != index + 1:
            continue
        start = datetime(year, index + 1, min(day, monthrange(year, index + 1)[1]), 9, tzinfo=JST)
        end = start + timedelta(days=length)
        candidate = max(now, start, last + timedelta(hours=LIVE))
        if candidate < end:
            return min(regular, candidate.astimezone(timezone.utc))
    return regular
