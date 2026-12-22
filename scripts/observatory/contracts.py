"""Domain invariants rechecked on retained observations, independent of their reader."""

from collections import Counter
from datetime import date
from hashlib import sha256
import re

from .announcements import CONTEXT
from .inputs import require
from .national import AGE_BANDS, CODES, PARENTS
from .projects import SIGNS

SHA = re.compile("[a-f0-9]{64}")
GEO = re.compile("[0-9]{5}")
COMMON = {"area", "key", "period"}


def fields(item, names):
    require(set(item) == COMMON.union(names.split()), "Measurement fields changed")


def counts(row, names, *, signed=False, nullable=False):
    for name in names.split():
        value = row[name]
        if nullable and value is None:
            continue
        require(
            type(value) is int and (-(10**9) if signed else 0) <= value <= 10**9,
            "Invalid count for " + name,
        )


def label(value):
    require(
        isinstance(value, str)
        and 0 < len(value.strip()) <= 240
        and not re.search(r"[\x00-\x1f<>]", value),
        "Invalid place or category name",
    )


def migration(row):
    fields(row, "name movers byAge outside unknownAge")
    label(row["name"])
    counts(row, "movers outside unknownAge")
    require(
        row["key"] == "inbound"
        and row["outside"] <= row["movers"]
        and set(row["byAge"]) == set(AGE_BANDS),
        "Invalid migration totals or cohorts",
    )
    for stats in row["byAge"].values():
        require(set(stats) == {"leading", "total", "outside"}, "Unexpected origin measure")
        counts(stats, "total outside")
        ranks = stats["leading"]
        require(
            isinstance(ranks, list) and len(ranks) <= 3 and stats["outside"] <= stats["total"],
            "Invalid migration cohort",
        )
        for origin, value in ranks:
            require(
                GEO.fullmatch(origin)
                and origin not in PARENTS
                and not origin.endswith(("000", "999"))
                and type(value) is int
                and value >= 10,
                "Invalid or aggregate origin",
            )
        require(
            ranks == sorted(ranks, key=lambda v: (-v[1], v[0]))
            and len({a for a, _ in ranks}) == len(ranks)
            and sum(n for _, n in ranks) <= stats["total"],
            "Overlapping or unordered leading origins",
        )
    require(
        sum(g["total"] for g in row["byAge"].values()) + row["unknownAge"] == row["movers"]
        and 0 <= row["outside"] - sum(g["outside"] for g in row["byAge"].values()) <= row["unknownAge"],
        "Age breakdown does not reconcile",
    )


def childcare(code, row):
    fields(
        row,
        "age listed matched vacancyReported withVacancy places fullWithQueue"
        + (" observedOn" if code == "sakai-childcare" else ""),
    )
    counts(row, "age listed matched vacancyReported")
    counts(row, "withVacancy places fullWithQueue", nullable=True)
    require(
        row["key"] == str(row["age"])
        and row["age"] <= 5
        and row["listed"] > 0
        and row["matched"] <= row["vacancyReported"] <= row["listed"],
        "Incorrect coverage of nursery facilities",
    )
    if row["vacancyReported"]:
        require(
            row["withVacancy"] is not None
            and row["places"] is not None
            and row["withVacancy"] <= min(row["vacancyReported"], row["places"])
            and (row["withVacancy"] == 0) == (row["places"] == 0),
            "Vacancies and facilities disagree",
        )
    else:
        require(row["withVacancy"] is None and row["places"] is None, "Unknown vacancy recorded as zero")
    require(
        (not row["matched"] and row["fullWithQueue"] is None)
        or (
            code == "yokohama-childcare"
            and row["matched"] > 0
            and row["fullWithQueue"] is not None
            and row["fullWithQueue"] <= min(row["matched"], row["vacancyReported"] - row["withVacancy"])
        ),
        "Unreported queues or overlapping denominators",
    )
    if code == "sakai-childcare":
        require(
            date.fromisoformat(row["observedOn"]) < date.fromisoformat(row["period"]),
            "Application month confused with observation date",
        )


def check_fact(code, kind, row):
    area = row["area"]
    label(row["key"])
    if kind == "archive-check":
        from .retained import validate_row

        validate_row(code, row)
        return
    if kind == "calendar":
        from .bulletins import validate_entry

        fields(row, "url schedule status")
        validate_entry(code, row)
        return
    if kind in ("discovery", "documents"):
        if kind == "discovery":
            fields(row, "url titleHash signals status" + (" review" if "review" in row else ""))
            if "review" in row:  # Earlier trial observations predate these private matching hints.
                info = row["review"]
                require(isinstance(info, dict) and set(info) == {"terms", "flags"},
                        "Invalid announcement evidence")
                terms, flags = info["terms"], info["flags"]
                require(isinstance(terms, list) and len(terms) <= 8
                        and all(isinstance(t, str) and SHA.fullmatch(t) for t in terms)
                        and terms == sorted(set(terms))
                        and isinstance(flags, list) and all(isinstance(f, str) and f in CONTEXT for f in flags)
                        and flags == sorted(set(flags)), "Unverified announcement terms")
            tags = row["signals"]
            require(
                row["status"] == "candidate"
                and area == "publisher"
                and SHA.fullmatch(row["titleHash"])
                and row["key"] == sha256(row["url"].encode()).hexdigest()
                and tags
                and tags == sorted(set(tags))
                and set(tags) <= SIGNS.keys(),
                "Unverified project identity or stage",
            )
        else:
            fields(row, "url documentSha256 status")
            require(
                area == "corridor"
                and row["key"] in ("yurakucho", "namboku")
                and SHA.fullmatch(row["documentSha256"])
                and row["status"] == "progress-document"
                and row["url"].endswith(
                    "/" + row["key"] + "/pdf/progress/" + row["period"].replace("-", "/") + ".pdf"
                ),
                "Unexpected progress document",
            )
        return
    require(GEO.fullmatch(area), "Unknown jurisdiction")
    if code == "yokohama-nursery-cohort":
        fields(row, "age matched periods fullWithQueue")
        counts(row, "matched age")
        current = date.fromisoformat(row["period"])
        require(
            row["periods"] == [current.replace(year=current.year - lag).isoformat() for lag in (2, 1, 0)]
            and row["age"] < 6
            and row["key"] == str(row["age"])
            and row["matched"] > 0
            and len(row["fullWithQueue"]) == 3
            and all(type(x) is int and 0 <= x <= row["matched"] for x in row["fullWithQueue"]),
            "Unmatched ages, facilities or dates",
        )
    elif code == "police-injury-crashes":
        fields(row, "injuryCrashes priorOccurrence pedestrianVehicle")
        counts(row, "injuryCrashes priorOccurrence pedestrianVehicle")
        require(
            row["key"] == "injury-crashes"
            and len(row["period"]) == 4
            and row["injuryCrashes"] > 0
            and max(row["priorOccurrence"], row["pedestrianVehicle"]) <= row["injuryCrashes"],
            "Inconsistent accident counts",
        )
    elif code == "road-traffic-survey":
        fields(row, "dailyAverageVehicles congestion peakKmh dayKmh")
        counts(row, "dailyAverageVehicles")
        require(
            row["key"] == "ordinary-roads"
            and len(row["period"]) == 4
            and row["dailyAverageVehicles"] > 0
            and all(
                type(row[k]) in (int, float) and 0 < row[k] <= limit
                for k, limit in [("congestion", 12), ("peakKmh", 150), ("dayKmh", 150)]
            ),
            "Road indicators out of range",
        )
    elif code == "address-format":
        fields(row, "freezeStart transition freezeEnd formatDigest sampleRows")
        counts(row, "sampleRows")
        require(
            row["sampleRows"] > 0
            and SHA.fullmatch(row["formatDigest"])
            and date.fromisoformat(row["freezeStart"])
            <= date.fromisoformat(row["transition"])
            <= date.fromisoformat(row["freezeEnd"]),
            "Invalid release freeze",
        )
    elif code == "projected-age-structure":
        fields(row, "population under15 over74 kind")
        counts(row, "population under15 over74")
        require(
            row["under15"] + row["over74"] <= row["population"]
            and row["kind"] == ("census_base" if row["period"] == "2020" else "projection"),
            "Check projected ages or baseline",
        )
    elif code == "census-prior-residence":
        fields(row, "name updated byAge")
        label(row["name"])
        date.fromisoformat(row["updated"])
        require(
            set(row["byAge"])
            == {
                "fivePlus",
                "older",
                "age5To9",
                "age10To14",
                "age20To24",
                "age25To29",
                "age30To34",
                "age35To39",
            },
            "Changed prior residence cohorts",
        )
        for group in row["byAge"].values():
            require(
                isinstance(group, list)
                and len(group) == 4
                and all(n is None or type(n) is int and 0 <= n <= 10**9 for n in group)
                and (group[0] is None or sum(n for n in group[1:] if n is not None) <= group[0]),
                "Invalid residence distribution",
            )
    elif code == "migration-age-balance":
        fields(row, "name updated inbound outbound net netFiveYearBands unallocated")
        label(row["name"])
        date.fromisoformat(row["updated"])
        counts(row, "net unallocated", signed=True)
        bands = row["netFiveYearBands"]
        require(
            isinstance(bands, list)
            and len(bands) == 19
            and all(type(n) is int for n in bands)
            and sum(bands) + row["unallocated"] == row["net"],
            "Inconsistent five-year migration balances",
        )
        for vector in (row["inbound"], row["outbound"]):
            require(
                isinstance(vector, list)
                and len(vector) == 20
                and all(type(n) is int and 0 <= n <= 10**9 for n in vector)
                and vector[0] >= sum(vector[1:]),
                "Invalid annual migration counts",
            )
        require(
            [a - b for a, b in zip(row["inbound"], row["outbound"], strict=True)] == [row["net"], *bands],
            "Inconsistent annual migration tables",
        )
    elif code == "rental-stock-structure":
        fields(row, "name monthlyYenExcludingZero vacantForRent vacantApartmentsForRent")
        label(row["name"])
        counts(row, "vacantForRent vacantApartmentsForRent", nullable=True)
        rents = row["monthlyYenExcludingZero"]
        require(
            isinstance(rents, list)
            and len(rents) == 7
            and all(x is None or type(x) is int and 0 < x < 10**7 for x in rents),
            "Invalid monthly rent per household",
        )
    elif kind == "annual-xls":
        fields(row, "cities districts corrected url")
        counts(row, "cities districts")
        require(
            row["cities"] <= row["districts"]
            and row["url"].endswith(".xls")
            and (
                not row["corrected"]
                or date.fromisoformat(row["corrected"]) >= date.fromisoformat(row["period"])
            ),
            "Invalid district count or correction date",
        )
    elif code == "migration-origins":
        migration(row)
    elif code in ("meguro-childcare", "yokohama-childcare", "sakai-childcare"):
        childcare(code, row)
    elif code in ("osaka-childcare-guides", "osaka-nursery-tables", "osaka-nursery-attachments"):
        guide = code == "osaka-childcare-guides"
        fields(row, "referenceMonth name url" if guide else "referenceMonth name url facilities classes")
        if not guide:
            from .osaka_nursery import validate_record

            validate_record(row)
        label(row["name"])
        first = date.fromisoformat(row["referenceMonth"] + "-01")
        target = date.fromisoformat(row["period"] + "-01")
        require(
            (target.year - first.year) * 12 + target.month - first.month == 1
            and row["key"] == ("directory" if guide else "classes")
            and re.fullmatch(r"https://www\.city\.osaka\.lg\.jp/[a-z]+/page/[0-9]+\.html", row["url"]),
            "Invalid municipal information page",
        )
    elif code == "flat35-used-condo":
        fields(row, "cases incomeManYen costManYen debtServicePct repaymentThousandYen")
        counts(row, "cases", nullable=True)
        for name in ("incomeManYen", "costManYen", "debtServicePct", "repaymentThousandYen"):
            value = row[name]
            require(
                value is None
                or type(value) in (float, int)
                and 0 <= value <= (100 if name == "debtServicePct" else 1e6),
                "Loan amount, units or ratio changed",
            )
    elif code == "household-outlook":
        names = "households single single65Plus coupleWithChildren oneParentWithChildren"
        fields(row, names)
        counts(row, names)
        require(
            row["single65Plus"] <= row["single"]
            and row["single"] + row["coupleWithChildren"] + row["oneParentWithChildren"]
            <= row["households"] + 2,
            "Unexpected household composition",
        )
    elif code in ("fukuoka-district-population", "sapporo-ward-population"):
        names = "under15 over64 total"
        fields(row, names + (" households name" if code.startswith("fukuoka-") else ""))
        counts(row, names)
        if code.startswith("fukuoka-"):
            label(row["name"])
            counts(row, "households")
        require(row["under15"] + row["over64"] <= row["total"], "Overlapping age bands")
    elif code == "saitama-town-population":
        fields(row, "total households")
        counts(row, "total households")
    elif code == "kobe-arrivals":
        fields(row, "arrivals under15 age20To39 over64")
        counts(row, "arrivals under15 age20To39 over64")
        require(
            row["arrivals"] >= row["under15"] + row["age20To39"] + row["over64"],
            "Overlapping arrival bands",
        )
    elif code == "kyoto-moves":
        names = "fromOtherMunicipalities toOtherMunicipalities fromAbroad toAbroad"
        fields(row, names)
        counts(row, names)
    elif code == "kawasaki-demography":
        fields(row, "births deaths natural social net")
        counts(row, "births deaths")
        counts(row, "natural social net", signed=True)
        require(
            row["births"] - row["deaths"] == row["natural"]
            and row["natural"] + row["social"] == row["net"],
            "Population components disagree",
        )
    elif code == "nagoya-childcare-capacity":
        fields(row, "facilities capacity")
        counts(row, "facilities")
        counts(row, "capacity", nullable=True)
    elif code == "osaka-police-directory":
        fields(row, "name place")
        label(row["name"])
        label(row["place"])
        require(row["name"] + "・" + row["place"] == row["key"], "Police station address mismatch")
    elif code == "osaka-city-store-trends":
        from .osaka_stores import check_store_row

        fields(row, "name inventory years")
        check_store_row(row)
    elif code == "sakai-store-filings":
        from .projects import FILING_TAGS, SAKAI_WARDS

        fields(row, "ward listedDate signals filing url")
        date.fromisoformat(row["listedDate"])
        fy = int(row["period"][:4]) - int(row["period"][5:7] < "04") - 2018
        slug = {"new-notice": "shinsetsu", "cessation-notice": "haishi"}[row["filing"]]
        require(
            row["area"] == "27140"
            and row["ward"] in SAKAI_WARDS
            and SHA.fullmatch(row["key"])
            and row["signals"] == sorted(set(row["signals"]))
            and set(row["signals"]) <= FILING_TAGS.keys()
            and (slug == "haishi" or not row["signals"])
            and row["url"].endswith(f"/{slug}/r{fy}_{slug}/index.html"),
            "Check the year, ward or article",
        )
    elif code == "osaka-retail-filings":
        fields(row, "effectiveDate filing jurisdiction url")
        label(row["jurisdiction"])
        require(
            row["filing"] in ("new-notice", "change-notice", "below-threshold")
            and SHA.fullmatch(row["key"])
            and (row["effectiveDate"] is not None) == (row["filing"] == "below-threshold"),
            "Unknown notification type",
        )
        if row["effectiveDate"]:
            date.fromisoformat(row["effectiveDate"])
    else:
        raise ValueError("An observation feed needs an explicit measurement contract")


def check_coverage(code, rows):
    from .retained import BOOKS, coverage

    if code in BOOKS:
        coverage(code, rows)
        return
    if code == "migration-age-balance":
        ids = {r["area"]: r for r in rows}
        require(
            set(CODES.values()) | PARENTS <= set(ids)
            and len(rows) == len(ids)
            and len({r["period"] for r in rows}) == 1,
            "Missing migration geography",
        )
        whole = ids["00000"]
        require(whole["inbound"] == whole["outbound"], "Domestic migration must balance nationally")
        for kind in ["inbound", "outbound"]:
            matrix = [ids[a][kind] for a in CODES.values() if a != "00000"]
            require(
                whole[kind] == list(map(sum, zip(*matrix, strict=True))),
                "Migration prefectures do not reconcile",
            )
    if code == "yokohama-nursery-cohort":
        require(
            len(rows) == 19 * 6 and len({r["period"] for r in rows}) == 1,
            "Mixed nursery publication dates",
        )
        for age in range(6):
            cells = {r["area"]: r for r in rows if r["age"] == age}
            require(cells.keys() == {str(i) for i in range(14100, 14119)}, "Missing Yokohama wards")
            whole = cells.pop("14100")
            require(
                whole["matched"] == sum(r["matched"] for r in cells.values())
                and whole["fullWithQueue"]
                == list(map(sum, zip(*(r["fullWithQueue"] for r in cells.values()), strict=True))),
                "Matched nursery wards do not add up",
            )
    if code in ("osaka-nursery-tables", "osaka-nursery-attachments"):
        from .osaka_nursery import coverage

        coverage(code, rows)
    if code == "osaka-city-store-trends":
        from .osaka_stores import check_city

        check_city(rows)
    if code.endswith("-table-calendar"):
        from .bulletins import validate_coverage

        validate_coverage(code, rows)
        return
    if code in ("police-injury-crashes", "road-traffic-survey"):
        ids = {r["area"]: r for r in rows}
        required = set(CODES.values()) | PARENTS
        require(
            len(ids) == len(rows) and len({r["period"] for r in rows}) == 1 and required <= set(ids),
            "Incomplete prefectural coverage",
        )
        if code == "road-traffic-survey":
            require(ids.keys() == required, "Unexpected road code")
        else:
            from .mobility import designated

            require(len(ids) > 1500, "Check municipal accident coverage")
            for field in ("injuryCrashes", "pedestrianVehicle", "priorOccurrence"):
                expected = Counter()
                for k, r in ids.items():
                    if k in required:
                        continue
                    for parent in filter(None, ["00000", k[:2] + "000", designated(k)]):
                        expected[parent] += r[field]
                require(
                    all(ids[k][field] == expected[k] for k in required), "Accident subtotals disagree"
                )

    if code in ("district-plan-inventory", "redevelopment-inventory"):
        (whole,) = [r for r in rows if r["area"] == "00000"]
        for field in ("districts", "cities"):
            require(
                whole[field] == sum(r[field] for r in rows if r["area"] != "00000"),
                "District coverage mismatch",
            )
    if code in ("flat35-used-condo", "household-outlook"):
        for period in {r["period"] for r in rows}:
            block = [r for r in rows if r["period"] == period]
            require(
                len(block) == 48 and {r["area"] for r in block} == set(CODES.values()),
                "Incomplete prefecture coverage",
            )
    if code in ("meguro-childcare", "sakai-childcare", "yokohama-childcare"):
        for area in {r["area"] for r in rows}:
            require(
                sorted(r["age"] for r in rows if r["area"] == area) == list(range(6)),
                "Incomplete age coverage",
            )
    for key, parent, count in (
        ("kobe-arrivals", "28100", 10),
        ("kyoto-moves", "26100", 12),
        ("kawasaki-demography", "14130", 8),
        ("sapporo-ward-population", "01100", 11),
    ):
        if code != key:
            continue
        for period in {r["period"] for r in rows}:
            block = [r for r in rows if r["period"] == period]
            require(
                len({r["area"] for r in block}) == len(block) == count, "Incomplete administrative wards"
            )
            (total,) = [r for r in block if r["area"] == parent]
            for column in set(total) - COMMON:
                require(
                    total[column] == sum(r[column] for r in block if r["area"] != parent),
                    "Municipal row does not reconcile with wards",
                )
