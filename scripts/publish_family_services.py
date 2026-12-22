"""Join accepted municipal services, school attendance and demographics without crossing boundaries."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess

from family_catalog import (
    CATALOG, CITY, FAMILY_DATASET, FAMILY_SOURCES, ROOT, WARD, fingerprint, geography, json_bytes, local_name,
    normalized_file, raw_directory,
)
from insights.inputs import check_manifest, read_checked
from publish_retail_rent import verify_flat, write_flat


PUBLIC = Path("data/published")
OUT = PUBLIC / FAMILY_DATASET
AGE = "resident-ages"
MOVES = "migration-by-age"
CITY_SURVEYS = ("childcare", "medicalAid", "afterSchool")
METHODS = {
    "geography": "保育、学童、医療費助成は市区町村単位。政令市の区は市全体の値を別に表示します。",
    "childcare": "申込者には利用中の子どもを含みます。計画の申込者数は各年度版が見込んだ人数です。"
                 "当年4月の実績が1人以上で、計画の全期間（複数年）・全年齢が0人の項目がある場合、その版の比較を保留します。"
                 "未申込の家庭を含む地域全体の需要や将来の待機児童数は分かりません。",
    "schools": "5月1日の学校所在地別在籍数。政令市の市計は現行の全区がそろう年だけ合算。義務教育学校は小中学校と別集計です。",
    "demography": "住民数は各年1月1日。国内転入超過は暦年の転入数から転出数を引いた値で、出生・死亡と海外移動を含みません。",
    "turn": "公表された0〜14歳人口が2年続けて増えた後の減少と、2年続けて減った後の増加を示します。"
            "人口総数と年齢階級の合計との差をどの年齢にも割り振らず、差で向きが変わり得る場合は反転を示しません。"
            "国内の転入超過と転出超過の入れ替わりも0〜14歳についての集計です。世帯や全年齢の動きとは区別します。"
            "人口や転出入の変化から施策の効果は判定できません。",
}
SCHOOL_SCALARS = ("primary", "juniorHigh", "kindergarten", "integratedCenter", "compulsory",
                  "compulsoryLower", "compulsoryUpper")
SCHOOL_GRADES = ("primaryByGrade", "juniorHighByGrade", "compulsoryByGrade")
SCHOOL_AGES = ("kindergartenByAge", "integratedCenterByAge")


def total(values):
    return sum(values) if all(type(v) is int and v >= 0 for v in values) else None


def city_schools(rows):
    if not rows:
        raise ValueError("Missing school wards")
    # Don't add an earlier partial year when a city has reorganized its wards.
    surveys = []
    for school in rows:
        ward = {}
        for item in school["annual"]:
            year = item["year"]
            if type(year) is not int or year in ward or item["asOf"] != f"{year}-05-01":
                raise ValueError("Repeated school year or invalid May observation")
            ward[year] = item
        surveys.append(ward)
    annual = []
    for year in sorted(set.intersection(*(set(ward) for ward in surveys))):
        obs = [ward[year] for ward in surveys]
        meta = {key: obs[0][key] for key in ("year", "asOf", "sourceIds")}
        if any(any(item[k] != v for k, v in meta.items()) for item in obs):
            raise ValueError("Inconsistent school reference dates or editions")
        values = {k: total([item[k] for item in obs]) for k in SCHOOL_SCALARS}
        for key in SCHOOL_GRADES:
            values[key] = [total(col) for col in zip(*(item[key] for item in obs), strict=True)]
        for key in SCHOOL_AGES:
            if any(set(item[key]) != set(obs[0][key]) for item in obs):
                raise ValueError("School age band mismatch")
            values[key] = {k: total([item[key][k] for item in obs]) for k in obs[0][key]}
        annual.append({**meta, **values})
    if not annual:
        raise ValueError("Cannot form a complete designated city school count")
    return {"annual": annual, "wardCount": len(rows)}


def contiguous(rows, length, key):
    return (len(rows) == length and all(type(r.get(key)) is int for r in rows)
            and all(b["year"] - a["year"] == 1 for a, b in zip(rows, rows[1:])))


def turns(ages, moves):
    """Report a change in direction, not its size, significance or cause."""
    results = []
    last = ages[-4:]
    if (contiguous(last, 4, "age0To14") and all(
            r.get("missingAgeBandCount") == 0 and type(r.get("unallocatedPopulation")) is int
            and r["unallocatedPopulation"] >= 0 for r in last)
            and all(a["age0To14"] + a["unallocatedPopulation"] < b["age0To14"]
                    or b["age0To14"] + b["unallocatedPopulation"] < a["age0To14"]
                    for a, b in zip(last, last[1:]))):
        first, second, third = [b["age0To14"] - a["age0To14"] for a, b in zip(last, last[1:])]
        if first * second > 0 > second * third:
            results.append("childrenUp" if third > 0 else "childrenDown")
    a = moves[-2:]
    if contiguous(a, 2, "age0To14") and a[0]["age0To14"] * a[1]["age0To14"] < 0:
        results.append("netIn" if a[1]["age0To14"] > 0 else "netOut")
    return results


def survey(root, name):
    doc = json.loads((root / PUBLIC / name / "current.json").read_bytes())
    check_manifest(name, doc)
    return doc


def age_metadata(name, header):
    items = []
    for row in header["yearlyVerification"]:
        year = row["year"]
        if year not in header["years"][-4:]:
            continue
        items.append({
            "id": f"{name}-{year}", "publisher": "総務省" if name == AGE else "総務省統計局",
            "name": "住民基本台帳に基づく年齢階級別人口" if name == AGE else "住民基本台帳人口移動報告",
            "period": f"{year}年1月1日" if name == AGE else f"{year}年",
            "pageUrl": row["source"], "url": row["archiveSource"], "processing": header["credit"],
            "terms": header["terms"], "license": header.get("license", "政府統計の総合窓口（e-Stat）利用規約"),
            "notes": [METHODS["demography"]],
        })
    return items


def population(root, name, header, area, names):
    code = area["areaCode"]
    data = read_checked(root / PUBLIC / name / f"areas/{code}.json", header["sha256"][code])
    if data["areaCode"] != code:
        raise ValueError(f"Unexpected demographic area: {code}")
    cols = (("year", "age0To14", "age65Plus", "age0To4", "population", "missingAgeBandCount",
             "unallocatedPopulation") if name == AGE else ("year", "age0To14", "netMigration", "unallocatedNet"))
    rows = []
    for row in data["annual"]:
        y = row["year"]
        if y not in header["years"][-4:] or row["areaName"] not in names:
            continue
        if name == AGE and (row["referenceDate"] != f"{y}-01-01" or row["prefectureName"] != area["prefectureName"]
                            or row["geographyType"] != area["geographyType"]):
            raise ValueError("Invalid age reference date or region")
        rows.append({**{k: row[k] for k in cols}, "sourceId": f"{name}-{y}"})
    if not rows or rows[-1]["year"] != max(header["years"]):
        raise ValueError(f"Check {name} coverage for {code}")
    return rows


def normalized(root, name):
    meta = json.loads((root / raw_directory(name) / "manifest.json").read_bytes())
    table = read_checked(root / normalized_file(name), meta["normalizedSha256"])
    if (table["schemaVersion"] != 1 or table["source"] != name or meta["source"] != name
            or table["revision"] != meta["revision"]):
        raise ValueError(f"Incorrect adopted survey {name}")
    return table, meta["normalizedSha256"]


def childcare_comparisons(care):
    """Keep every reported zero. A full run of zeros is not evidence that demand or provision ends."""
    from family_childcare import PLAN_AGES

    revision = care["revision"]
    end = revision["year"]
    notes = {}
    for actual in care["annual"]:
        edition = actual["year"]
        forecast = [p for p in care["plans"] if p["edition"] == edition]
        if len(forecast) < 2 or sorted(p["year"] for p in forecast) != list(range(edition + 1, end + 1)):
            continue
        for key, name in (("applicants", "申込者数"), ("capacity", "利用定員")):
            # Require all bands, the totals, and an observed baseline for this same measure.
            if type(actual[key]) is not int or actual[key] < 1 or not all(
                    p[key] == 0 and all(p["byAge"][band][key] == 0 for band in PLAN_AGES)
                    for p in forecast):
                continue
            notes.setdefault(edition, []).append(
                f"{edition}年度版の{name}は{edition}年4月の実績が{actual[key]:,}人で、"
                f"{edition + 1}〜{end}年の計画欄は全ての年齢区分で0人です")
    if not notes:
        return care
    plans = [{**p, "reasons": p["reasons"] + notes.get(p["edition"], [])} for p in care["plans"]]
    extra = [reason for key in ("fromEdition", "toEdition") for reason in notes.get(revision[key], [])]
    if extra:
        revision = {**revision, "applicantsChange": None, "capacityChange": None,
                    "reasons": revision["reasons"] + extra}
    return {**care, "plans": plans, "revision": revision}


def childcare_totals(series, years):
    """Sum children, not municipal percentages. Never treat an absent age or town as zero."""
    from family_childcare_sources import PROVISIONAL

    if (not series or not years or any([r["year"] for r in annual] != years for annual in series)):
        raise ValueError("Incomplete municipal coverage in childcare comparison")
    result = []
    for year, rows in zip(years, zip(*series, strict=True), strict=True):
        item = {"year": year, "sourceId": f"childcare-{year}", "municipalities": len(rows),
                "provisional": year in PROVISIONAL}
        for field, age_key in (("applicants", "oneYearApplicants"), ("waiting", "oneYearWaiting")):
            overall = infants = 0
            for row in rows:
                bands = row["byAge"]
                counts = [bands[k][field] for k in ("0", "1", "2", "3+")]
                if (row["sourceId"] != item["sourceId"] or type(row[field]) is not int
                        or total(counts) != row[field]):
                    raise ValueError(f"Invalid childcare age counts for {year}")
                overall += row[field]
                infants += bands["1"][field]
            item[field], item[age_key] = overall, infants
        result.append(item)
    return result


def childcare_benchmarks(geo, sources):
    # Administrative wards inherit their parent city's survey and must not contribute again.
    cities = {code: area["childcare"]["annual"] for code, area in geo.items() if area["geographyType"] != WARD}
    tokyo = {code for code in cities if geo[code]["geographyType"] == "special_ward"}
    if len(cities) != 1741 or tokyo != {str(code) for code in range(13101, 13124)}:
        raise ValueError("Review the national and Tokyo childcare comparison boundaries")
    years = sorted(int(s["id"][-4:]) for s in sources if re.fullmatch(r"childcare-[0-9]{4}", s["id"]))
    return {"national": childcare_totals(list(cities.values()), years),
            "tokyoWards": childcare_totals([cities[code] for code in sorted(tokyo)], years)}


def build(root=ROOT):
    from family_childcare_local import attach_local_childcare
    from family_childcare_sources import TARGET_YEAR
    from family_school_sources import TABLES

    def check_series(code, kind, series, periods):
        # Two releases can have the same publisher and April date (childcare and medical aid).
        # Bind each value to its own survey, year and reference month before combining them.
        month = 5 if kind in ("school", "club") else 4
        years = [row["year"] for row in series["annual"]]
        if not years or any(type(y) is not int for y in years) or years != sorted(set(years)):
            raise ValueError(f"Missing, unsorted or repeated {kind} years for {code}")
        for row in series["annual"]:
            year = row["year"]
            if kind == "school":
                ids = [f"school-{year}-{key}" for key in TABLES]
                matches = row.get("sourceIds") == ids
            else:
                ids = [f"{kind}-{year}"]
                matches = row.get("sourceId") == ids[0]
            if (not matches or row.get("asOf") != f"{year}-{month:02d}-01"
                    or any(periods.get(key) != f"{year}年{month}月1日" for key in ids)):
                raise ValueError(f"Wrong {kind} source or date for {code} in {year}")
        if kind == "club":
            reports = series.get("reportedWaits", [])
            confirmed = sorted(k for k in periods if k.startswith("club-report-"))
            if [r.get("sourceId") for r in reports] != confirmed:
                raise ValueError(f"Annual club report coverage mismatch for {code}")
            for row in reports:
                year, waiting = row["year"], row["waiting"]
                if (type(year) is not int or row["sourceId"] != f"club-report-{year}"
                        or periods[row["sourceId"]] != f"{year}年5月1日"
                        or row.get("asOf") != f"{year}-05-01" or row.get("preliminary") is not False
                        or row.get("status") not in ("reported", "notListed")
                        or (row["status"] == "notListed" and waiting is not None)
                        or (row["status"] == "reported" and (type(waiting) is not int or waiting < 0))):
                    raise ValueError(f"Invalid annual club report for {code} in {year}")
        if kind != "childcare":
            return
        pairs = set()
        for row in series["plans"]:
            edition, target = row["edition"], row["year"]
            expected = f"childcare-plan-{edition}"
            if (type(edition) is not int or type(target) is not int or edition not in years
                    or not edition < target <= TARGET_YEAR or (edition, target) in pairs
                    or row.get("sourceId") != expected or periods.get(expected) != f"{edition}年度版"):
                raise ValueError(f"Incorrect childcare plan edition or target year for {code}")
            pairs.add((edition, target))
        revision = series["revision"]
        latest = sorted(e for e, target in pairs if target == TARGET_YEAR)[-2:]
        if (revision["year"] != TARGET_YEAR or len(latest) != 2 or latest[1] != latest[0] + 1
                or latest != [revision["fromEdition"], revision["toEdition"]]):
            raise ValueError(f"Inconsistent childcare plan comparison for {code}")

    geo, municipalities, by_school = geography(root)
    ages, moves = survey(root, AGE), survey(root, MOVES)
    read_checked(root / CATALOG, ages["catalog"]["sha256"])
    sources = age_metadata(AGE, ages) + age_metadata(MOVES, moves)
    versions = {AGE: ages["version"], MOVES: moves["version"]}
    for name, (kind, field) in FAMILY_SOURCES.items():
        table, versions[name] = normalized(root, name)
        sources.extend(table["sources"])
        periods = {s["id"]: s["period"] for s in table["sources"]}
        if set(table["areas"]) != (set(by_school) if kind == "school" else set(municipalities.values())):
            raise ValueError(f"Unexpected coverage for {name}")
        for code, values in table["areas"].items():
            if set(values) != {field}:
                raise ValueError(f"Unexpected survey field in {name}")
            check_series(code, kind, values[field], periods)
            geo[code][field] = childcare_comparisons(values[field]) if kind == "childcare" else values[field]
    attach_local_childcare(root, geo)
    if len(set(s["id"] for s in sources)) != len(sources):
        raise ValueError("Duplicate family source id")
    payloads = {}
    for code, area in sorted(geo.items()):
        title = area["areaName"]
        names = {title, local_name(title)}
        if code == "40344":
            names.add("須恵町")
        if area["geographyType"] == WARD:
            city = geo[area["parentCode"]]
            names.add(title.removeprefix(city["areaName"]))
            area["cityServices"] = {key: city[key] for key in ("areaName", "areaCode", *CITY_SURVEYS)}
        if area["geographyType"] == CITY:
            area["schools"] = city_schools([ward["schools"] for ward in geo.values() if ward.get("parentCode") == code])
        a = population(root, AGE, ages, area, names)
        m = population(root, MOVES, moves, area, names)
        area["demography"] = {"ages": a, "moves": m, "signals": turns(a, m)}
        payloads[code] = json_bytes({"schemaVersion": 1, **area})
    meta = {
        "schemaVersion": 1, "dataset": FAMILY_DATASET, "sources": sources, "methods": METHODS,
        "childcareBenchmarks": childcare_benchmarks(geo, sources),
        "sourceVersions": versions, "sha256": {c: sha256(raw).hexdigest() for c, raw in payloads.items()},
    }
    meta["version"] = version = fingerprint(meta)
    meta["areas"] = {c: f"versions/{version}/{c}.json" for c in payloads}
    return meta, payloads


def release(root=ROOT, *, update=False, retained=False, base=None):
    out = root / OUT
    if out.is_symlink() or (out / "areas").is_symlink():
        raise ValueError("Unexpected family publication symlink")
    catalog = out / "current.json"
    if retained:
        if catalog.is_symlink():
            raise ValueError("Unexpected catalog link")
        prev = json.loads(catalog.read_bytes())
        check_manifest(FAMILY_DATASET, prev)
        if prev["schemaVersion"] != 1 or len(prev["areas"]) != 1912 or set(prev["sourceVersions"]) != {*FAMILY_SOURCES, AGE, MOVES}:
            raise ValueError("Invalid retained survey inventory")
        for code, digest in prev["sha256"].items():
            if not re.fullmatch(r"[0-9]{5}", code):
                raise ValueError("Unexpected area code")
            item = read_checked(out / "areas" / f"{code}.json", digest)
            if item["areaCode"] != code or item["schemaVersion"] != 1:
                raise ValueError("Retained family geography mismatch")
        if {p.name for p in (out / "areas").iterdir()} != {c + ".json" for c in prev["areas"]}:
            raise ValueError("Unaccounted published family area")
        changed = base and subprocess.check_output(
            ["git", "diff", "--name-only", base, "HEAD", "--", str(OUT), "scripts/publish_family_services.py",
             "scripts/family_childcare_local.py", "data/reference/family-services"],
            cwd=root,
        )
        if not changed:
            # Collectors merge independently. New accepted years can precede the monthly publication.
            versions = {n: normalized(root, n)[1] for n in FAMILY_SOURCES}
            versions.update({n: survey(root, n)["version"] for n in (AGE, MOVES)})
            if versions != prev["sourceVersions"]:
                print("Adopted inputs have advanced since the last verified family publication.")
                return prev
    meta, areas = build(root)
    if update:
        (out / "areas").mkdir(parents=True, exist_ok=True)
    if {p.name for p in out.iterdir()} - {"areas", "current.json"}:
        raise ValueError("Unrecognized family release files")
    if {p.name for p in (out / "areas").iterdir()} - {f"{c}.json" for c in areas}:
        raise ValueError("Review removed municipalities before publication")
    if catalog.is_symlink() or any(p.is_symlink() for p in (out / "areas").iterdir()):
        raise ValueError("Unexpected link in family publication")
    if update:
        write_flat(out, meta, areas)
    else:
        verify_flat(out, meta, areas)
    return meta


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--update", action="store_true")
    mode.add_argument("--verify", action="store_true")
    mode.add_argument("--verify-retained", action="store_true")
    parser.add_argument("--base")
    args = parser.parse_args()
    if args.base and (not args.verify_retained or not re.fullmatch("[0-9a-f]{40}", args.base)):
        parser.error("A base SHA can only be used with --verify-retained")
    result = release(update=args.update, retained=args.verify_retained, base=args.base)
    print(f"Family services: {len(result['areas'])} areas, {result['version']}")


if __name__ == "__main__":
    main()
