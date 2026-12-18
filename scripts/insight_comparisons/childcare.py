"""Compare age counts and April childcare observations without inferring causes."""
from insights import demography
from insights.model import Analysis
from .sources import FAMILY, fact, page, unique


TARGET_YEAR = 2029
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
    if (not plan or plan.get("reasons") != [] or not isinstance(plan.get("byAge"), dict)
            or set(plan["byAge"]) != {"0", "1-2", "3+"} or not all(isinstance(b, dict) for b in plan["byAge"].values())):
        return False
    for field in fields:
        counts = [band.get(field) for band in plan["byAge"].values()]
        if (not all(type(n) is int and n >= 0 for n in counts)
                or type(plan.get(field)) is not int or sum(counts) != plan[field]):
            return False
    return True


def plan_revision(header, care, year):
    revision = care.get("revision")
    if not revision or revision.get("reasons") != [] or revision.get("year") != TARGET_YEAR:
        return None
    old, new = revision["fromEdition"], revision["toEdition"]
    if (type(old) is not int or type(new) is not int or old + 1 != new
            or new > year or new >= TARGET_YEAR):
        return None
    plans = [unique(care["plans"], year=TARGET_YEAR, edition=edition) for edition in (old, new)]
    fields = ("applicants", "capacity")
    if not all(valid_plan(p, fields) for p in plans):
        return None
    values = changes(plans, fields)
    if any(type(revision.get(k)) is not int or revision[k] != values[k] for k in ("applicantsChange", "capacityChange")):
        return None
    links = [source(header, p, p["edition"], plan=True) for p in plans]
    return {**values, "fromEdition": old, "toEdition": new}, links


def signed_change(n):
    return f"{n:+,}人" if n else "増減なし"


def plan_fact(code, name, year, values, links):
    old, new = values["fromEdition"], values["toEdition"]
    if (type(old) is not int or type(new) is not int or old + 1 != new
            or new > year or new >= TARGET_YEAR or len(links) != 2
            or not all(source_page(link, y, plan=True) for link, y in zip(links, (old, new)))):
        raise ValueError("Invalid comparison of plan editions")
    verify_changes(values, ("applicants", "capacity"), ("fromEdition", "toEdition"))
    return fact(
        code, name, "childcare_plan", FAMILY, f"{TARGET_YEAR}-04-01", "人",
        values, links,
        f"{name}の{TARGET_YEAR}年4月の計画を{old}年度版と{new}年度版で比べると、"
        f"保育申込者の見込みは{values['applicantsBefore']:,}人から{values['applicantsAfter']:,}人"
        f"（{signed_change(values['applicantsChange'])}）、利用定員の計画は{values['capacityBefore']:,}人から"
        f"{values['capacityAfter']:,}人（{signed_change(values['capacityChange'])}）です。"
        "計画表では1歳と2歳の定員をまとめて示しています。", kind="plan",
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
    if not common or max(common) - 1 not in common:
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
    if before["unallocatedPopulation"] or after["unallocatedPopulation"]:
        ages.update(unallocatedBefore=before["unallocatedPopulation"], unallocatedAfter=after["unallocatedPopulation"])
    return render(code, name, year, ages, headline, infants, age_links, links, plan_revision(header, care, year))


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
    plan = (plans[0]["values"], plans[0]["sources"]) if plans else None
    return render(document["areaCode"], document["areaName"], year, population["values"], totals["values"],
                  age_one["values"], population["sources"], totals["sources"], plan)


def render(code, name, year, ages, headline, infants, age_links, links, plan):
    unallocated = ("unallocatedBefore", "unallocatedAfter") if "unallocatedBefore" in ages else ()
    verify_changes(ages, ("age0To14", "age0To4"), unallocated)
    for item in (headline, infants):
        verify_changes(item, ("applicants", "waiting"))
    if (ages["age0To14Change"] >= 0 or headline["applicantsChange"] <= 0 or headline["waitingChange"] <= 0
            or len(age_links) != 2 or len(links) != 2 or year < 2026
            or not all(source_page(link, y) for link, y in zip(links, (year - 1, year)))
            or any(type(ages[k]) is not int or ages[k] < 0 for k in unallocated)):
        raise ValueError("Ineligible childcare comparison")
    for suffix in ("Before", "After"):
        if (ages["age0To4" + suffix] > ages["age0To14" + suffix]
                or any(row["waiting" + suffix] > row["applicants" + suffix] for row in (headline, infants))
                or any(infants[key + suffix] > headline[key + suffix] for key in ("applicants", "waiting"))):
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
    signals = ["children_down_applications_waiting_up"]
    if ages["age0To4Change"] < 0 and infants["applicantsChange"] > 0 and infants["waitingChange"] > 0:
        signals.append("under_fives_down_age_one_applications_waiting_up")
    summary = (
        f"{name}で{year - 1}年から{year}年にかけて、1月1日の0〜14歳人口は{-ages['age0To14Change']:,}人減り、"
        f"4月1日の保育申込者は{headline['applicantsChange']:,}人増えました。"
        f"待機児童は{headline['waitingBefore']:,}人から{headline['waitingAfter']:,}人となり、"
        f"{year}年の待機児童のうち1歳児は{infants['waitingAfter']:,}人です。"
    )
    caution = (
        "人口と保育は対象年齢も集計日も異なり、申込者には利用中の子どもも含まれます。"
        "給付や助成の効果、希望園への入りやすさは分かりません。"
    )
    if ages.get("unallocatedBefore") or ages.get("unallocatedAfter"):
        caution += "年齢階級に配分されていない人口もあります。"
    if plan:
        caution += "計画は同じ将来時点の見直しです。改定幅の差から将来の不足人数は算出できません。"
    else:
        caution += f"{TARGET_YEAR}年4月を対象にした保育計画の改定幅は、比較を保留しています。"
    if "under_fives_down_age_one_applications_waiting_up" in signals:
        title = "乳幼児の人数と保育の申込みを分けて見る"
        body = "0〜4歳に絞っても人口は減っています。1歳児の保育申込者と待機児童はともに増えています。"
    else:
        title = "保育の申込みと待機を年齢別に見る"
        body = "小中学生を含む年齢層の人口だけでは、保育を必要とする家庭がどの年齢の枠を探しているかは分かりません。"
    return page("municipality", facts, signals, summary, caution, {"move": (
        title, body, "通える園ごとに、希望する入園月と年齢の募集枠、利用調整の条件を確認してください。",
    )})
