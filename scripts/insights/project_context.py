"""Project-specific, read-only views of releases. No external requests or annual backfills."""
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
import re
from unicodedata import normalize

from .context import COLUMNS
from .inputs import CODE, Ledger, check_manifest, digest, read_checked, regions


STATIONS = "reins-kinki-stations"
DAYTIME = "census-daytime"
MIGRATION = "migration-by-age"
PROJECTIONS = "population-projections"
ECONOMIC = "economic-census"
PREFECTURE_SHARDS = (PROJECTIONS, ECONOMIC)
LINE = re.compile(r"line-[0-9a-f]{16}")


class ProjectLedger(Ledger):
    """Keep extra sources and their pins separate from monthly regional publications."""

    def __init__(self, root: Path):
        super().__init__(root)
        self.used = {}
        self._prefectures = {}
        self.cities = regions(self, include_towns=True)

    def manifest(self, dataset):
        if dataset not in (DAYTIME, MIGRATION, STATIONS, *PREFECTURE_SHARDS):
            result = super().manifest(dataset)
        else:
            if dataset not in self._manifests:
                path = self.root / dataset / "current.json"
                if path.is_symlink() or path.parent.is_symlink():
                    raise ValueError("Unexpected link in project data")
                data = json.loads(path.read_bytes())
                if dataset == STATIONS:
                    if (data["dataset"] != STATIONS or data["schema"] != 1
                            or data["frequency"] != "fiscalYear" or data["columns"] != COLUMNS
                            or data["version"] != digest({k: v for k, v in data.items() if k != "version"})):
                        raise ValueError("Unexpected REINS station release")
                elif dataset in PREFECTURE_SHARDS:
                    if (data["dataset"] != dataset or "prefectures" not in data
                            or data["version"] != digest({k: v for k, v in data.items() if k != "version"})):
                        raise ValueError(f"Invalid prefecture release: {dataset}")
                else:
                    check_manifest(dataset, data)
                self._manifests[dataset] = data
            result = self._manifests[dataset]
        self.used.setdefault(dataset, {"version": result["version"], "files": {}})
        return result

    def catalog(self):
        data = super().catalog()
        self.used["resident-registry"]["files"]["catalog"] = self.manifest("resident-registry")["catalog"]["sha256"]
        return data

    def area(self, dataset, code):
        meta = self.manifest(dataset)
        if dataset in PREFECTURE_SHARDS:
            return self._prefecture_area(dataset, meta, code)
        if dataset == STATIONS:
            if not LINE.fullmatch(code):
                raise ValueError("Use the unique line code for station sales")
            desc = meta["areas"].get(code)
            if not desc:
                return None
            if desc["path"] != f"areas/{code}.json":
                raise ValueError("Unexpected station data path")
            sha = desc["sha256"]
            row = read_checked(self.root / STATIONS / desc["path"], sha)
            if (row["code"] != code or any(row[k] != desc[k] for k in ("from", "through", "stations", "name"))
                    or any(row[k] != meta[k] for k in
                           ("dataset", "schema", "frequency", "columns", "credit", "editing", "sourceUrl"))):
                raise ValueError("Mismatch between the station line and its index")
        else:
            row = super().area(dataset, code)
            if row is None:
                return None
            sha = meta["sha256"][code] if "sha256" in meta else meta["areas"][code]["sha256"]
        self.used[dataset]["files"][code] = sha
        return row

    def _prefecture_area(self, dataset, meta, code):
        if not CODE.fullmatch(code):
            raise ValueError(f"Invalid area: {code!r}")
        prefix = code[:2]
        ref = meta["prefectures"].get(prefix)
        if ref is None:
            return None
        path = f"prefectures/{prefix}.json"
        if ref["path"] != path:
            raise ValueError(f"Invalid prefecture data path: {dataset} {prefix}")
        pair = (dataset, prefix)
        if pair not in self._prefectures:
            payload = read_checked(self.root / dataset / path, ref["sha256"])
            if (payload["dataset"] != dataset or payload["prefectureCode"] != prefix
                    or any(payload.get(key) != meta[key] for key in ("referenceDate", "schemaVersion") if key in meta)
                    or len(payload["areas"]) != ref["areaCount"]):
                raise ValueError(f"Prefecture shard mismatch: {dataset} {prefix}")
            self._prefectures[pair] = payload["areas"]
        self.used[dataset]["files"][path] = ref["sha256"]
        return self._prefectures[pair].get(code)

    def begin(self, code):
        self.used = {}
        self.catalog()
        if code not in self.cities:
            raise ValueError("Project region is not in the active registry")
        return self.cities[code]


def compact(text):
    return "".join(normalize("NFKC", text).split()).replace("ヶ", "ケ")


def municipality_kind(area):
    if area["geographyType"] == "municipality" and area["areaName"].endswith(("町", "村")):
        return area["areaName"][-1]
    return "市区"


def statistical_names(area):
    """Validate an already code-matched row. Never look up a region by short name."""
    full = compact(area["areaName"])
    names = {full}
    if municipality_kind(area) in {"町", "村"}:
        # Split once: 赤穂郡上郡町 is 上郡町. Never drop a different county on the source side.
        county, _, town = full.partition("郡")
        if county and len(town) > 1:
            names.add(town)
    # Spelling variants verified against the registry and the source table
    # for these codes only. A change of name or boundary needs separate review.
    variant = {("40344", "糟屋郡須惠町"): "須恵町", ("04203", "塩竈市"): "塩竃市"}
    if other := variant.get((area.get("areaCode"), full)):
        names.add(other)
    return names


def _annual(ledger, dataset, code, name, years, *, short=False, statistical=False):
    area = ledger.area(dataset, code)
    if not area:
        return []
    valid = statistical_names(ledger.cities[code]) if statistical else {compact(name)}
    if short and ledger.cities[code]["geographyType"] == "designated_city_ward":
        parent = ledger.cities[code]["parent"]
        if parent in ledger.cities:
            valid.add(compact(name.removeprefix(ledger.cities[parent]["areaName"])))
    by_year = {}
    for row in area["annual"]:
        year = row["year"]
        if type(year) is not int or year in by_year:
            raise ValueError("Unusable annual geography")
        by_year[year] = row if compact(row["areaName"]) in valid else None
    return [by_year.get(year) for year in years]


def population_context(ledger, code, name):
    dataset = "resident-registry"
    years = ledger.manifest(dataset)["years"][-8:]
    rows = _annual(ledger, dataset, code, name, years)
    if not rows:
        return []
    # Keep one continuous run for the current boundary/name. A 0/0 row cannot be a base year.
    start = 0
    for i, row in enumerate(rows):
        if not row or any(type(row[k]) is not int or row[k] <= 0 for k in ("population", "households")):
            start = i + 1
        elif (row["referenceDate"] != f"{years[i]}-01-01"
              or str(row["authorityCode"])[:5] != code or row["sourceKind"] != "official"):
            raise ValueError("Annual population scope mismatch")
        elif i and years[i] != years[i - 1] + 1:
            start = i
    years, rows = years[start:], rows[start:]
    if len(rows) < 2:
        return []
    first, last = rows[0], rows[-1]
    series = []
    labels = []
    for field, desc, unit in (("population", "人口", "人"), ("households", "世帯数", "世帯")):
        base = first[field]
        values = [float((Decimal(100 * r[field]) / base).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
                  for r in rows]
        series.append({"label": desc, "values": values})
        # A second rounding of the displayed index can change even the first decimal.
        rate = (Decimal(100 * (last[field] - base)) / base).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        change = f"{rate:+.1f}" if rate else "0.0"
        labels.append(f"{desc}は{base:,}{unit}から{last[field]:,}{unit}（{change}%）")
    return [{"id": "people", "dataset": dataset, "title": f"{name}の人口と世帯数の変化",
             "periodKind": "year", "periods": list(map(str, years)), "unit": f"{years[0]}年＝100",
             "series": series, "summary": f"{years[0]}年から{years[-1]}年に、" + "、".join(labels) + "となりました。",
             "method": "各年1月1日の住民基本台帳の人口と世帯数を、それぞれ最初の年を100として比較しました。",
             "caution": "市区全体の居住者の推移です。世帯数には持ち家世帯も含み、特定の物件の借り手の数は分かりません。",
             "sources": ledger.sources(dataset, *years)}]


def daytime_context(ledger, code, name):
    years = ledger.manifest(DAYTIME)["years"][-3:]
    rows = _annual(ledger, DAYTIME, code, name, years)
    good = [(y, row) for y, row in zip(years, rows) if row
            and row["referenceDate"] == f"{y}-10-01"
            and all(type(row[k]) is int and row[k] > 0 for k in ("nighttimePopulation", "daytimePopulation"))]
    if not good:
        return []
    last_year, last = good[-1]
    night, day = last["nighttimePopulation"], last["daytimePopulation"]
    return [{"id": "daytime", "dataset": DAYTIME, "title": f"{name}の昼間人口と常住人口",
             "periodKind": "year", "periods": [str(y) for y, _ in good], "unit": "人",
             "series": [{"label": label, "values": [r[key] for _, r in good]}
                        for key, label in (("daytimePopulation", "昼間人口"), ("nighttimePopulation", "常住人口"))],
             "summary": f"{last_year}年の常住人口は{night:,}人、昼間人口は{day:,}人です。"
                        f"常住人口100人に対して昼間人口は{day * 100 / night:.1f}人でした。",
             "method": "国勢調査の各年10月1日時点の男女・全年齢計。昼間人口は通勤・通学の移動を反映し、従業地・通学地を特定できない人等を含みます。",
             "caution": f"{last_year}年までの市区の統計です。現在の来店者数、道路の交通量、歩行者の数は分かりません。",
             "sources": ledger.sources(DAYTIME, *(year for year, _ in good))}]


def paid_rent_context(ledger, code, name):
    dataset = "housing-rent"
    meta = ledger.manifest(dataset)
    years = meta["years"][-3:]
    rows = _annual(ledger, dataset, code, name, years, short=True)
    if not rows:
        return []
    expected = {"2": "30~49m2", "3": "50~69m2"}
    if (meta.get("rentBandCountsUnit") != "戸" or meta["rentBands"][0].get("code") != "00"
            or not expected.items() <= {r["code"]: compact(r["label"]) for r in meta["floorAreaBands"]}.items()):
        raise ValueError("Rent reference categories changed")
    series, notes = [], []
    for band, label in (("2", "30〜49㎡"), ("3", "50〜69㎡")):
        vals = []
        for row in rows:
            rent = row.get("values", {}).get("0", {}).get(band) if row else None
            counts = row.get("rentBandCounts", {}).get("0", {}).get(band) if row else None
            valid = (type(rent) is int and rent > 0 and counts and type(counts[0]) is int and counts[0] > 100)
            vals.append(rent if valid else None)
        if vals[-1] is not None:
            series.append({"label": label, "values": vals})
            notes.append(f"{label}が月{vals[-1]:,}円")
    if not series:
        return []
    return [{"id": "paid_rent", "dataset": dataset, "title": f"{name}の広さ別の平均支払家賃",
             "unit": "円/月・1住戸", "periodKind": "year", "periods": list(map(str, years)), "series": series,
             "summary": f"{years[-1]}年の入居中の民営借家では、" + "、".join(notes) + "でした。",
             "method": "住宅・土地統計調査の各年10月1日時点、専用住宅・建て方総数。平均家賃からは家賃0円・不詳と管理費等を除きます。"
                       "全家賃階級の推計戸数が100戸以下、金額が表章単位未満、未掲載の区分は空欄です。推計戸数は標本数とは異なります。",
             "caution": "各年で物件の構成が異なります。現在の募集額、新築物件や共同寮の家賃は分かりません。",
             "sources": ledger.sources(dataset, *years)}]
