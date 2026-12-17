#!/usr/bin/env python3
"""Build one offline, deterministic edition of the regional readings from adopted public data."""
import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess

from insights import basis, context, demography, housing, readings, tenure
from insights.inputs import CODE, DATASETS, MARKETS, Ledger, check_manifest, digest, read_checked, regions
from insights.retained import RetainedInputs, end_period
from insights.model import Analysis, PURPOSES, STATION_PREFIXES, check_fact, ID
from publish_land_prices import package_area_release
from publish_retail_rent import json_bytes, verify_flat, write_flat


REPO = Path(__file__).resolve().parents[1]
DATASET = "regional-insights"
ROOT = REPO / "data/published"
TARGET = ROOT / DATASET
WITHDRAWALS = REPO / "data/reference" / DATASET / "withdrawals.json"
SOURCE_FIELDS = ("license", "terms", "licenses")


def withdrawals(path):
    raw = json.loads(path.read_bytes())
    items = raw["withdrawn"]
    if (path.is_symlink() or type(raw["schemaVersion"]) is not int
            or raw != {"schemaVersion": 1, "withdrawn": items}
            or not isinstance(items, list) or not all(isinstance(k, str) and CODE.fullmatch(k) for k in items)
            or sorted(set(items)) != items):
        raise ValueError("Expected a sorted, unique list of withdrawn area codes")
    return items


def check_area(data, code, city=None):
    if (set(data) != {"schemaVersion", "areaCode", "areaName", "prefectureName", "method",
                      "evidence", "readings", "limitations", "signals"}
            or data["schemaVersion"] != 1 or data["method"] != "template"
            or data["areaCode"] != code or not CODE.fullmatch(code) or not data["areaName"].strip()
            or not data["prefectureName"].strip() or set(data["readings"]) != set(PURPOSES)
            or not all(ID.fullmatch(k) for k in data["signals"])
            or len(set(data["signals"])) != len(data["signals"])
            or not all(t.strip() for t in data["limitations"])):
        raise ValueError(f"Invalid template payload: {code}")
    ids = set()
    for fact in data["evidence"]:
        fields = {"id", "dataset", "areaCode", "areaName", "period", "text", "sources", "unit", "values"}
        if fact["dataset"] in STATION_PREFIXES:
            fields.add("station")
        if set(fact) != fields:
            raise ValueError(f"Unknown evidence field: {code}")
        if city:
            check_fact(fact, city)
        if fact["id"] in ids:
            raise ValueError(f"Duplicate evidence ID: {code}")
        ids.add(fact["id"])
    for value in data["readings"].values():
        if value is None:
            continue
        if (set(value) != {"evidence", "title", "body", "next", "caution"}
                or not all(value[key].strip() for key in ("title", "body", "next"))
                or not isinstance(value["caution"], str) or not value["evidence"]
                or len(value["evidence"]) != len(set(value["evidence"]))
                or not set(value["evidence"]) <= ids):
            raise ValueError(f"Reading without traceable evidence: {code}")


def analyze(ledger, city):
    a = Analysis(city, ledger)
    demography.analyze(a)
    housing.analyze(a)
    context.analyze(a)
    tenure.populate(a)
    page = readings.render(a)
    check_area(page, a.code, city)
    return page


def source_conditions(name, item):
    if name == "retail-rent":
        return {"terms": "https://www.e-stat.go.jp/terms-of-use"}
    if name in MARKETS:
        # This documents our use of published indices, never a licence for third parties.
        return {
            "source": item["sourceUrl"], "editing": item["editing"],
            "usage": "公開中の地域別指標を比較。原表・図表・会員情報は含めません。利用条件は各発行元にご確認ください。",
            **({"notice": "首都圏版を使用。原表の継続転載は事前に発行元への問い合わせが必要です。リンク先は発行元トップ。"}
               if name == "reins-east" else {}),
        }
    return {t: item[t] for t in SOURCE_FIELDS if t in item}


def metadata(ledger, withdrawn):
    inputs = {k: ledger.manifest(k) for k in DATASETS}
    return {
        "schemaVersion": 1, "method": "template", "dataset": DATASET, "withdrawn": withdrawn,
        "credits": {k: m["credit"] + ("。 " + m["editing"] if k in MARKETS else "") for k, m in inputs.items()},
        "sourcePeriods": {k: end_period(m) for k, m in inputs.items()},
        "sourceVersions": {k: m["version"] for k, m in inputs.items()},
        "sourceTerms": {k: source_conditions(k, m) for k, m in inputs.items()},
        "methods": {
            "scope": "住民基本台帳の最新年にある市、政令市の区、東京の特別区。市と区の重複に注意。",
            "households": "民営借家の割合は国勢調査の住宅に住む一般世帯が分母。住民基本台帳の世帯数とは定義が異なる。",
            "supply": "貸家・分譲とも新設共同住宅の着工戸数。貸家の前年増が10戸以上かつ5%以上の場合に人口減との組み合わせを見出しに採用。",
            "market": "成約の比較は前年同期と当期の件数がともに10件以上。東日本は件数・価格とも各月の3か月単純平均。",
            "land": "住宅地。年別の価格中央値と継続地点の変動率中央値を区別。継続5地点未満は見出しの傾向判定に使わない。",
            "rent": "小売物価は調査地区の3.3㎡当たり支払額。同一調査範囲の連続13か月のみ比較。住宅・土地統計は住戸当たり。",
            "station": "所在地確認済みの個別駅を優先。近傍の例は住宅地の公示標準地2地点以上で駅名と距離を照合。駅の所在地や地域全体の乗降客数は示さない。",
        },
    }


def generate(ledger, withheld_codes):
    cities = regions(ledger)
    # Keep retired codes suppressed even after municipal reorganisations.
    plan_revisions = 0
    areas, held, coverage, signals, evidence = {}, [], Counter(), Counter(), Counter()
    for code, city in cities.items():
        if code in withheld_codes:
            continue
        page = analyze(ledger, city)
        if not any(page["readings"].values()):
            held.append(code)
            continue
        areas[code] = page
        coverage.update(k for k, v in page["readings"].items() if v)
        evidence.update(f["dataset"] if "station" in f else f["id"] for f in page["evidence"])
        signals.update(page["signals"])
        plan_revisions += sum(f["values"]["changedDistricts"] for f in page["evidence"] if f["id"] == "plan_revisions")
    if not areas:
        raise ValueError("Refusing an empty release")
    manifest, payloads = package_area_release(metadata(ledger, withheld_codes), areas)
    return manifest, payloads, {
        "total": len(cities), "published": len(areas), "withdrawn": len(cities.keys() & set(withheld_codes)),
        "retiredWithdrawals": len(set(withheld_codes) - cities.keys()), "planRevisionDistricts": plan_revisions,
        "withheld": len(held), "coverage": coverage, "signalCounts": signals,
        "evidenceCounts": evidence, "version": manifest["version"],
        "payloadBytes": sum(map(len, payloads.values())), "catalogBytes": len(json_bytes(manifest)),
    }


def inventory(folder):
    if folder.is_symlink() or (folder / "areas").is_symlink():
        raise ValueError("A publication directory cannot be a symlink")
    if not folder.exists():
        return {}
    paths = {}
    for path in folder.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Unexpected link: {path}")
        if path == folder / "areas" and path.is_dir():
            continue
        if path == folder / "current.json" and path.is_file():
            continue
        if (path.parent != folder / "areas" or not path.is_file() or path.suffix != ".json"
                or not CODE.fullmatch(path.stem)):
            raise ValueError(f"Unexpected publication path: {path}")
        paths[path.stem] = path
    return paths


def build(ledger, withdrawn, target, *, update=False, verify=False):
    manifest, payloads, result = generate(ledger, withdrawn)
    paths = inventory(target)
    result["changed"] = sum(code not in paths or paths[code].read_bytes() != raw
                            for code, raw in payloads.items())
    result["removed"] = len(paths.keys() - payloads.keys())
    current = target / "current.json"
    result["catalogChanged"] = not current.exists() or current.read_bytes() != json_bytes(manifest)
    result["citationCoverage"] = basis.summarize(payloads, current, paths)
    if update:
        write_flat(target, manifest, payloads)
    if verify:
        verify_flat(target, manifest, payloads)
    return result


def _edition_changed(base):
    ref = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}"], cwd=REPO, text=True).strip()
    paths = ["data/published/regional-insights", "data/reference/regional-insights",
             "scripts/publish_regional_insights.py", "scripts/insights",
             ":(exclude)scripts/insights/budget.py", ":(exclude)scripts/insights/projects.py"]
    return bool(subprocess.check_output(
        ["git", "diff", "--no-renames", "--name-only", ref, "HEAD", "--", *paths], cwd=REPO))


def verify_retained(ledger, withdrawn, target, base=None):
    # Source publications can advance independently. An unchanged monthly edition
    # remains a historical snapshot until another review PR replaces it.
    files = inventory(target)
    data = json.loads((target / "current.json").read_bytes())
    check_manifest(DATASET, data)
    current = metadata(ledger, withdrawn)
    touched = base and _edition_changed(base)
    if touched or data["sourceVersions"] == current["sourceVersions"]:
        return build(ledger, withdrawn, target, verify=True)
    # An older edition is allowed only when the tracked pipeline and output
    # have not changed. Its manifest, file set and references must still agree.
    if (set(data["sourceVersions"]) != set(DATASETS) or data["schemaVersion"] != 1 or data["method"] != "template"
            or data["withdrawn"] != withdrawn or set(withdrawn).intersection(data["areas"])
            or set(data["areas"]) != set(files) or not data["areas"]):
        raise ValueError("Invalid retained snapshot")
    historical = RetainedInputs(ledger, data["sourcePeriods"])
    for name in DATASETS:
        if any(data[field][name] != current[field][name] for field in ("credits", "sourceTerms")):
            raise ValueError(f"Attribution or usage terms changed: {name}. Review and rebuild the readings.")
    cities = regions(ledger)
    conflicts = []
    for code, checksum in data["sha256"].items():
        area = read_checked(files[code], checksum)
        if code not in cities or area != analyze(historical, cities[code]):
            conflicts.append(code)
    if conflicts:
        raise ValueError(f"Adopted readings no longer match the cited periods in {len(conflicts)} areas: "
                         f"{', '.join(conflicts[:12])}. Regenerate or withdraw affected readings in the same PR.")
    return {"snapshot": "retained", "published": len(data["areas"]), "version": data["version"],
            "updatedSources": [k for k in DATASETS if current["sourceVersions"][k] != data["sourceVersions"][k]]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--update", action="store_true", help="Replace changed public template files")
    actions.add_argument("--verify", action="store_true", help="Require an exact rebuild from current inputs")
    actions.add_argument("--verify-retained", action="store_true", help="Verify an adopted monthly edition in CI")
    parser.add_argument("--base", help="Verified pull request base for retained-edition checks")
    parser.add_argument("--summary", type=Path, help="Write the non-public operational counters outside the checkout")
    args = parser.parse_args()
    if args.summary and args.summary.resolve().is_relative_to(REPO):
        parser.error("Keep the operational report outside the checkout")
    if args.base and not args.verify_retained:
        parser.error("--base is for --verify-retained only")
    ledger = Ledger(ROOT)
    held = withdrawals(WITHDRAWALS)
    if args.verify_retained:
        report = verify_retained(ledger, held, TARGET, args.base)
    else:
        report = build(ledger, held, TARGET, update=args.update, verify=args.verify)
    if args.summary:
        args.summary.write_bytes(json_bytes(report))
    print(json_bytes(report).decode().strip())


if __name__ == "__main__":
    main()
