"""Compare age counts and April childcare observations without inferring causes."""
from family_childcare_sources import FIRST_YEAR as FIRST_PLAN_EDITION, TARGET_YEAR
from insights import demography
from insights.model import Analysis
from .care_reading import reading
from .sources import FAMILY, fact, page, unique


BANDS = ("0", "1", "2", "3+")


def source_page(url, year, *, plan=False):
    path = "shin-plan-jisshikeikaku/teikyo-taisei-r" if plan else "torimatome/r"
    return isinstance(url, str) and url.removesuffix("/") == f"https://www.cfa.go.jp/policies/hoiku/{path}{year - 2018}"


def source(header, entry, year, *, plan=False):
    # Medical aid can have the same April date and publisher as childcare.
    item = unique(header["sources"], id=entry["sourceId"])
    period = f"{year}年度版" if plan else f"{year}年4月1日"
    expected = f"childcare-plan-{year}" if plan else f"childcare-{year}"
    if (not item or item["id"] != expected or item["publisher"] != "こども家庭庁"
            or item["period"] != period or not source_page(item["pageUrl"], year, plan=plan)):
        raise ValueError("Incorrect childcare citation or period")
    return item["pageUrl"]


def counts_valid(record):
    return (isinstance(record, dict) and type(record.get("applicants")) is int and type(record.get("waiting")) is int
            and 0 <= record["waiting"] <= record["applicants"])


def valid_observation(row, year):
    if not row or row["asOf"] != f"{year}-04-01" or not counts_valid(row):
        return False
    bands = row.get("byAge")
    return (
        isinstance(bands, dict) and set(bands) == set(BANDS) and all(counts_valid(bands[k]) for k in BANDS)
        and all(sum(bands[k][key] for k in BANDS) == row[key] for key in ("applicants", "waiting"))
    )


def changes(pair, fields):
    values = {}
    for field in fields:
        before, after = (row[field] for row in pair)
        values.update({f"{field}Before": before, f"{field}After": after, f"{field}Change": after - before})
    return values


def valid_plan(plan, fields):
    if (not plan or type(plan.get("edition")) is not int or type(plan.get("year")) is not int
            or plan.get("reasons") != [] or not isinstance(plan.get("byAge"), dict)
            or set(plan["byAge"]) != {"0", "1-2", "3+"} or not all(isinstance(b, dict) for b in plan["byAge"].values())):
        return False
    for field in fields:
        counts = [band.get(field) for band in plan["byAge"].values()]
        if (not all(type(n) is int and n >= 0 for n in counts)
                or type(plan.get(field)) is not int or sum(counts) != plan[field]):
            return False
    return True


def comparable_editions(old, new, target, observed_year):
    return (all(type(n) is int for n in (old, new, target)) and target == TARGET_YEAR
            and FIRST_PLAN_EDITION <= old and old + 1 == new < target and new <= observed_year)


def plan_revision(header, care, year):
    revision = care.get("revision")
    if not revision or revision.get("reasons") != []:
        return None
    old, new = revision.get("fromEdition"), revision.get("toEdition")
    if not comparable_editions(old, new, revision.get("year"), year):
        return None
    plans = [unique(care["plans"], year=TARGET_YEAR, edition=edition) for edition in (old, new)]
    fields = ("applicants", "capacity")
    if not all(valid_plan(p, fields) for p in plans):
        return None
    values = changes(plans, fields)
    if any(type(revision.get(k)) is not int or revision[k] != values[k] for k in ("applicantsChange", "capacityChange")):
        return None
    links = [source(header, p, p["edition"], plan=True) for p in plans]
    band = changes([p["byAge"]["1-2"] for p in plans], fields)
    return {**values, **{"band" + k[0].upper() + k[1:]: v for k, v in band.items()},
            "fromEdition": old, "toEdition": new, "target": TARGET_YEAR}, links


def signed_change(n):
    return f"{n:+,}人" if n else "増減なし"


def plan_fact(code, name, year, values, links):
    old, new = values["fromEdition"], values["toEdition"]
    if (not comparable_editions(old, new, values.get("target"), year) or len(links) != 2
            or not all(source_page(link, y, plan=True) for link, y in zip(links, (old, new)))):
        raise ValueError("Invalid comparison of plan editions")
    verify_changes(values, ("applicants", "capacity", "bandApplicants", "bandCapacity"),
                   ("fromEdition", "toEdition", "target"))
    for suffix in ("Before", "After"):
        if (values["bandApplicants" + suffix] > values["applicants" + suffix]
                or values["bandCapacity" + suffix] > values["capacity" + suffix]):
            raise ValueError("Inconsistent planned 1–2 year age band")
    return fact(
        code, name, "childcare_plan", FAMILY, f"{TARGET_YEAR}-04-01", "人",
        values, links,
        f"{name}の{TARGET_YEAR}年4月の計画を{old}年度版と{new}年度版で比べると、"
        f"保育申込者の見込みは{values['applicantsBefore']:,}人から{values['applicantsAfter']:,}人"
        f"（{signed_change(values['applicantsChange'])}）、利用定員の計画は{values['capacityBefore']:,}人から"
        f"{values['capacityAfter']:,}人（{signed_change(values['capacityChange'])}）です。"
        f"このうち1歳と2歳を合わせた申込見込みは{values['bandApplicantsBefore']:,}人から"
        f"{values['bandApplicantsAfter']:,}人、定員計画は{values['bandCapacityBefore']:,}人から"
        f"{values['bandCapacityAfter']:,}人に変わりました。", kind="plan",
    )


def plan_vs_actual(header, care, previous, row, year):
    """Hold the reference date fixed. A later projection is not an observation."""
    plan = unique(care["plans"], edition=year - 1, year=year)
    capacities = row.get("capacityByAge")
    if (not valid_plan(plan, ("applicants", "capacity"))
            or not isinstance(capacities, dict) or set(capacities) != {"0", "1-2", "3+"}
            or any(type(n) is not int or n < 0 for n in capacities.values())
            or type(row.get("capacity")) is not int or sum(capacities.values()) != row["capacity"]):
        return None
    values = changes((plan["byAge"]["1-2"], {
        "applicants": sum(row["byAge"][k]["applicants"] for k in ("1", "2")),
        "capacity": capacities["1-2"],
    }), ("applicants", "capacity"))
    values.update(edition=year - 1, allApplicants=row["applicants"], allCapacity=row["capacity"],
                  waitingOne=row["byAge"]["1"]["waiting"],
                  priorApplicants=sum(previous["byAge"][k]["applicants"] for k in ("1", "2")))
    return values, [source(header, previous, year - 1), source(header, plan, year - 1, plan=True),
                    source(header, row, year)]


def actual_fact(code, name, year, totals, ones, values, links):
    verify_changes(values, ("applicants", "capacity"), ("edition", "allApplicants", "allCapacity", "waitingOne", "priorApplicants"))
    if (values["edition"] != year - 1 or len(links) != 3 or not source_page(links[0], year - 1)
            or not source_page(links[1], year - 1, plan=True) or not source_page(links[2], year)
            or any(type(values[k]) is not int for k in ("edition", "allApplicants", "allCapacity", "waitingOne", "priorApplicants"))
            or not ones["applicantsBefore"] <= values["priorApplicants"] <= totals["applicantsBefore"]
            or values["waitingOne"] != ones["waitingAfter"] or values["allApplicants"] != totals["applicantsAfter"]
            or not ones["applicantsAfter"] <= values["applicantsAfter"] <= values["allApplicants"]
            or values["capacityAfter"] > values["allCapacity"]):
        raise ValueError("Invalid plan versus outcome")
    return fact(
        code, name, "childcare_plan_check", FAMILY, f"{year}-04-01", "人", values, links,
        f"{name}の{year}年4月1日について、{year - 1}年度の計画と実績を照合しました。"
        f"1・2歳の申込者は前年実績{values['priorApplicants']:,}人、見込み{values['applicantsBefore']:,}人、実績{values['applicantsAfter']:,}人、"
        f"利用定員は計画{values['capacityBefore']:,}人、実績{values['capacityAfter']:,}人です。"
        f"全年齢の実績は申込者{values['allApplicants']:,}人、利用定員{values['allCapacity']:,}人です。",
        kind="plan",
    )


def age_pair(ledger, city, year):
    """Apply the regional checks to the two years shared with childcare, even if ages advanced."""
    code = city["areaCode"]
    registry = demography._annual(ledger.area(demography.REGISTRY, code), code)
    annual = demography._annual(ledger.area(demography.AGES, code), code)
    manifest = ledger.manifest(demography.AGES)
    years = (year - 1, year)
    analysis = Analysis(city, ledger)
    rows = [demography._year_row(annual, y) for y in years]
    sources = [demography._source(manifest, y) for y in years]
    if (not all(demography._year_row(registry, y) for y in years)
            or not all(sources) or sources[0] == sources[1]
            or not all(row and demography._scope(analysis, row) and demography._valid_age_bands(row) for row in rows)
            # The raw series remains available. Either year can have an unassigned
            # population large enough to reverse the 0–14 or 0–4 trend.
            or any(row["unallocatedPopulation"] or row["missingAgeBandCount"] for row in rows)
            or demography._age_registry_conflict(analysis, rows, registry)):
        return None
    return rows[0], rows[1], sources


def comparison(ledger, city):
    if city["geographyType"] not in {"municipality", "special_ward", "designated_city"}:
        return None
    code, name = city["areaCode"], city["areaName"]
    family = ledger.area(FAMILY, code)
    if not family or "childcare" not in family:
        return None
    if (family["schemaVersion"] != 1 or family["areaName"] != name
            or family["geographyType"] != city["geographyType"] or family["prefectureName"] != city["prefectureName"]):
        raise ValueError(f"Unexpected childcare area identity: {code}")
    care = family["childcare"]
    common = (set(ledger.manifest(demography.AGES)["years"])
              & set(ledger.manifest(demography.REGISTRY)["years"])
              & {row["year"] for row in care["annual"]})
    if not common or max(common) <= FIRST_PLAN_EDITION or max(common) - 1 not in common:
        return None
    year = max(common)
    annual = [unique(care["annual"], year=y) for y in (year - 1, year)]
    if not all(valid_observation(row, y) for row, y in zip(annual, (year - 1, year))):
        return None
    headline = changes(annual, ("applicants", "waiting"))
    if headline["applicantsChange"] <= 0 or headline["waitingChange"] <= 0:
        return None
    ages = age_pair(ledger, city, year)
    if not ages:
        return None
    before, after, age_links = ages
    for row in (before, after):
        counts = [row.get(k) for k in ("age0To4", "age5To9", "age10To14")]
        if not all(type(n) is int and n >= 0 for n in counts) or sum(counts) != row["age0To14"]:
            return None
    if after["age0To14"] >= before["age0To14"]:
        return None
    ages = changes((before, after), ("age0To14", "age0To4"))
    infants = changes([row["byAge"]["1"] for row in annual], ("applicants", "waiting"))
    header = ledger.manifest(FAMILY)
    links = [source(header, row, row["year"]) for row in annual]
    benchmarks = header.get("childcareBenchmarks", {}).get("national", [])
    for observation, flag in zip(annual, ("previousProvisional", "provisional"), strict=True):
        reference = unique(benchmarks, year=observation["year"])
        if reference:
            if reference.get("sourceId") != observation["sourceId"] or type(reference.get("provisional")) is not bool:
                raise ValueError("Invalid childcare revision status")
            if reference["provisional"]:
                headline[flag] = 1
    return render(code, name, year, ages, headline, infants, age_links, links, plan_revision(header, care, year),
                  plan_vs_actual(header, care, *annual, year))


def verify_changes(values, fields, additional=()):
    if set(values) != {k + suffix for k in fields for suffix in ("Before", "After", "Change")} | set(additional):
        raise ValueError("Unexpected comparison values")
    for field in fields:
        before, after, change = (values[field + suffix] for suffix in ("Before", "After", "Change"))
        if not all(type(n) is int for n in (before, after, change)) or min(before, after) < 0 or after - before != change:
            raise ValueError("Inconsistent childcare comparison")


def replay(document):
    population, totals, age_one, *plans = document["evidence"]
    year = int(population["period"].split("/")[-1][:4])
    extras = {f["id"]: (f["values"], f["sources"]) for f in plans}
    if len(extras) != len(plans) or set(extras) - {"childcare_plan", "childcare_plan_check"}:
        raise ValueError("Unexpected childcare evidence")
    plan = extras.get("childcare_plan")
    return render(document["areaCode"], document["areaName"], year, population["values"], totals["values"],
                  age_one["values"], population["sources"], totals["sources"], plan,
                  extras.get("childcare_plan_check"))


def render(code, name, year, ages, headline, infants, age_links, links, plan, actual=None):
    verify_changes(ages, ("age0To14", "age0To4"))
    flags = headline.keys() & {"previousProvisional", "provisional"}
    if any(type(headline[f]) is not int or headline[f] != 1 for f in flags):
        raise ValueError("Unknown revision flag")
    verify_changes(headline, ("applicants", "waiting"), flags)
    verify_changes(infants, ("applicants", "waiting"))
    if (ages["age0To14Change"] >= 0 or headline["applicantsChange"] <= 0 or headline["waitingChange"] <= 0
            or len(age_links) != 2 or len(links) != 2 or year <= FIRST_PLAN_EDITION
            or not all(source_page(link, y) for link, y in zip(links, (year - 1, year)))):
        raise ValueError("Ineligible childcare comparison")
    for suffix in ("Before", "After"):
        other_applicants = headline["applicants" + suffix] - infants["applicants" + suffix]
        other_waiting = headline["waiting" + suffix] - infants["waiting" + suffix]
        if (ages["age0To4" + suffix] > ages["age0To14" + suffix]
                or infants["waiting" + suffix] > infants["applicants" + suffix]
                or not 0 <= other_waiting <= other_applicants):
            raise ValueError("Invalid age subtotal")
    period = f"{year - 1}-04-01/{year}-04-01"
    facts = [
        fact(
            code, name, "child_population", demography.AGES, f"{year - 1}-01-01/{year}-01-01", "人", ages, age_links,
            f"{name}の住民基本台帳で、{year - 1}年と{year}年の各1月1日の0〜14歳は"
            f"{ages['age0To14Before']:,}人と{ages['age0To14After']:,}人、うち0〜4歳は"
            f"{ages['age0To4Before']:,}人と{ages['age0To4After']:,}人です。",
        ),
        fact(
            code, name, "childcare_totals", FAMILY, period, "人", headline, links,
            f"{name}の{year - 1}年と{year}年の各4月1日の保育申込者は"
            f"{headline['applicantsBefore']:,}人と{headline['applicantsAfter']:,}人、"
            f"待機児童は{headline['waitingBefore']:,}人と{headline['waitingAfter']:,}人です。",
        ),
        fact(
            code, name, "childcare_age_1", FAMILY, period, "人", infants, links,
            f"{name}の1歳児に絞ると、{year - 1}年と{year}年の各4月1日の保育申込者は"
            f"{infants['applicantsBefore']:,}人と{infants['applicantsAfter']:,}人、"
            f"待機児童は{infants['waitingBefore']:,}人と{infants['waitingAfter']:,}人です。",
        ),
    ]
    if plan:
        facts.append(plan_fact(code, name, year, *plan))
    if actual:
        facts.append(actual_fact(code, name, year, headline, infants, *actual))
    signals = ["children_down_applications_waiting_up"]
    if ages["age0To4Change"] < 0 and infants["applicantsChange"] > 0 and infants["waitingChange"] > 0:
        signals.append("under_fives_down_age_one_applications_waiting_up")
    summary, caution, text = reading(name, year, ages, headline, infants, plan[0] if plan else None,
                                     actual[0] if actual else None)
    return page("municipality", facts, signals, summary, caution, {"move": text})
