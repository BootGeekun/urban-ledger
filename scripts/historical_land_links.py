"""Verify predecessor links in the nationwide 2007–2021 L01 editions."""

import math
import re
import struct
from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from ingest_land_prices import USE_LABELS


LAST_HISTORICAL_YEAR = 2021
FIELD_REFERENCE = "https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-L01-v3_0.html"


@dataclass(frozen=True)
class HistoricalPoint:
    address: str
    coordinate: tuple[float, float]
    prior_code: tuple[str, str] | None
    recorded_prior_price: int | None


def historical_fields(offsets, year):
    # Specifications 2.1–2.5 and 3.0 use L01_003 and L01_004 for the
    # predecessor's use and serial number. They have no predecessor area code.
    address = 19 if year < 2018 else 23
    fields = (3, 4, 7, address)
    if year >= 2014:
        # The 2014–17 and 2018–21 editions use different history offsets.
        price = year - (1935 if year < 2018 else 1927)
        fields += (price, price - 1)
    return tuple(offsets[f"L01_{field:03d}"] for field in fields)


def historical_coordinates(archive, count):
    members = [name for name in archive.namelist() if name.endswith(".shp")]
    size = 100 + 28 * count
    if len(members) != 1 or archive.getinfo(members[0]).file_size != size:
        raise ValueError("Expected one point shapefile with a record for each L01 DBF row")
    with archive.open(members[0]) as stream:
        header = stream.read(100)
        if (len(header) != 100 or struct.unpack_from(">i", header, 0)[0] != 9994
                or struct.unpack_from(">i", header, 24)[0] * 2 != size
                or struct.unpack_from("<ii", header, 28) != (1000, 1)):
            raise ValueError("Unexpected historical L01 point shapefile header")
        for row in range(1, count + 1):
            record = stream.read(28)
            if len(record) != 28 or struct.unpack_from(">ii", record) != (row, 10):
                raise ValueError(f"Invalid historical L01 point shapefile record {row}")
            shape_type, lon, lat = struct.unpack_from("<idd", record, 8)
            if (shape_type != 1 or not math.isfinite(lon) or not math.isfinite(lat)
                    or not -180 <= lon <= 180 or not -90 <= lat <= 90):
                raise ValueError(f"Invalid coordinate in historical L01 point shapefile record {row}")
            yield lon, lat


def historical_point(site, row, columns, coordinate, price):
    prior_use, prior_serial, status, address, *history = (
        row[column].decode("cp932").strip() for column in columns
    )
    if status not in {"1", "2", "4", "5"}:
        raise ValueError(f"{site}: invalid historical selection status {status}")
    continuing = status in {"1", "2"}
    prior_code = None
    if continuing:
        if prior_use not in USE_LABELS or not re.fullmatch(r"[0-9]{3}", prior_serial):
            raise ValueError(f"{site}: invalid historical predecessor identifier")
        prior_code = (prior_use, prior_serial)
    prior_price = None
    if history:
        current_price, previous_price = history
        if (not re.fullmatch(r"[0-9]+", current_price) or int(current_price) != price
                or not re.fullmatch(r"[0-9]+", previous_price)):
            raise ValueError(f"{site}: inconsistent historical price fields")
        prior_price = int(previous_price)
        if (prior_price > 0) != continuing:
            raise ValueError(f"{site}: inconsistent historical previous-price availability")
    return HistoricalPoint(address, coordinate, prior_code, prior_price)


def candidate_predecessors(site, point, predecessor_index, previous_points, previous_prices):
    area = site[0]
    direct = (area, *point.prior_code)
    candidates = set(predecessor_index.get((area[:2], *point.prior_code, point.coordinate), ()))
    previous_point = previous_points.get(direct)
    if previous_point and (point.recorded_prior_price is not None or (
        point.address and point.address == previous_point.address
    )):
        candidates.add(direct)

    return {
        key for key in candidates
        if previous_prices[key] > 0 and (
            point.recorded_prior_price is None or previous_prices[key] == point.recorded_prior_price
        )
    }


def historical_comparisons(points, prices, previous_points, previous_prices):
    predecessor_index = defaultdict(list)
    for site, point in previous_points.items():
        area, use, number = site
        predecessor_index[area[:2], use, number, point.coordinate].append(site)

    proposed = defaultdict(list)
    unchecked = set()
    ambiguous_predecessors = set()
    for site, point in points.items():
        if point.prior_code is None or not prices[site]:
            continue
        choices = candidate_predecessors(site, point, predecessor_index, previous_points, previous_prices)
        if len(choices) != 1:
            ambiguous_predecessors.update(choices)
            unchecked.add(site)
            continue
        proposed[choices.pop()].append(site)

    comparisons = {}
    for previous_site, claimants in proposed.items():
        if len(claimants) != 1 or previous_site in ambiguous_predecessors:
            unchecked.update(claimants)
            continue
        site, = claimants
        previous_price = previous_prices[previous_site]
        tenths = (Decimal(prices[site] - previous_price) * 1000 / previous_price).quantize(
            Decimal(1), rounding=ROUND_HALF_UP,
        )
        comparisons[site] = (previous_site, int(tenths))
    return comparisons, unchecked
