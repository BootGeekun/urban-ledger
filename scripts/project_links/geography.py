"""Resolve only explicit locations in official records, independently of project identity."""

import json
from pathlib import Path
import re
import unicodedata

from insights.inputs import Ledger, check_manifest, read_checked, regions


CENSUS = "census-small-areas"
FIELDS = {
    "tokyo-eia": ("13000", "location"),
    "osaka-city-eia": ("27100", "location"),
    "osaka-city-retail-inspections": ("27100", "wardName"),
    "osaka-retail-new-fy2026": ("27000", "municipality"),
    "nagoya-eia": ("23100", "detail.facts.location"),
    "nagoya-planning-notices": ("23100", "detail.facts.location"),
    "osaka-pref-eia": ("27000", "detail.facts.location"),
}
# Reject qualifiers before splitting a list or discarding a parenthetical note.
EXCLUDED = re.compile(
    r"以外|除|のぞ[くきい]|含まれ?(?:ない|ず|ぬ)|含めず|対象外|ではな|旧|従前|境界|[区市町村県]の?[境外]|"
    r"未定|未確定|不明|候補|いずれか|または|又は|もしくは"
)
UNCERTAIN = re.compile(r"地先|丁目先|水面|水域|沖|周辺|付近|附近")
VIA = re.compile(r"経過地|経由|通過")
LABEL = re.compile(r"^(?:[（(](?:起点|終点)[）)]|(?:起点|終点)[：:])")
NOTE = re.compile(r"[（(][^()（）]*[)）]")
# Keep jurisdiction qualifiers together. Splitting 東京都 港区 could attach 港区 to Nagoya.
ADMIN_SPACE = r"(?<=[都道府県市郡])\s+(?=[^\s・、,，／/:：()（）]{1,12}[市区町村])"
PART = re.compile(rf"(?:{NOTE.pattern}|{ADMIN_SPACE}|\s*[～〜~]\s*|[^()（）・、,，／/\s])+")
# A numeric interval like 5～12番 is a parcel range.
ROUTE = re.compile(r"[～〜~](?!\s*(?:[0-9０-９]|[一二三四五六七八九十]+(?:番|丁)))|から")
CHOME = re.compile(r"(?<![0-9])[1-9][0-9]?(?=丁)")
PLACEHOLDER = re.compile(r"-|一円|全域|その他|町名不詳|町丁字コード[0-9]+の計")
REGION = re.compile(r"([^()（）]+?)(?:\s*[（(][^()（）]+[)）])?")


def _normalize(value):
    def kanji(match):
        digits = " 一二三四五六七八九"
        tens, ones = divmod(int(match[0]), 10)
        return ((digits[tens] if tens > 1 else "") + ("十" if tens else "")
                + (digits[ones] if ones else ""))

    return CHOME.sub(kanji, unicodedata.normalize("NFKC", value))


def _pieces(location):
    compact = re.sub(r"\s+", "", location)
    if EXCLUDED.search(compact) or re.search(r"[()（）]", NOTE.sub("", location)):
        return
    # If intermediate stops are named, take only labeled endpoints. An approximate
    # waypoint (e.g. 甲府市附近) does not qualify the separately labeled terminus.
    waypoints = VIA.search(compact)
    if not waypoints and UNCERTAIN.search(compact):
        return
    # For A及びB～C及びD, the endpoint role applies to both lists. Keep original offsets.
    tokens = location if ROUTE.search(location) else location.replace("及び", "  ")
    for match in PART.finditer(tokens):
        quote = location[match.start():match.end()]
        labeled = bool(LABEL.match(quote))
        if len(quote) > 100 or (waypoints and (not labeled or VIA.search(quote) or UNCERTAIN.search(quote))):
            continue
        part = NOTE.sub("", LABEL.sub("", quote))
        endpoints = ROUTE.split(part)
        if len(endpoints) > 2 or not all(endpoints):
            continue
        for end in endpoints:
            for item in end.split("及び"):
                yield re.sub(r"\s+", "", item), len(endpoints) == 2 or labeled, quote


class Geography:
    def __init__(self, root: Path):
        ledger = Ledger(root / "data/published")
        self.areas = regions(ledger, include_towns=True)
        self.directory = ledger.root / CENSUS
        path = self.directory / "current.json"
        if path.is_symlink() or self.directory.is_symlink():
            raise ValueError("Unexpected Census manifest link")
        self.census = json.loads(path.read_bytes())
        check_manifest(CENSUS, self.census)
        if (self.census["schemaVersion"], self.census["year"], self.census["asOf"],
                self.census["tableNumber"]) != (1, 2025, "2025-10-01", "1-2"):
            raise ValueError("Unsupported Census town edition")
        self.version = {"resident-registry": ledger.manifest("resident-registry")["version"],
                        CENSUS: self.census["version"]}
        self.towns = {}
        self.parent_towns = {}
        self.names = {}
        for code, row in self.areas.items():
            name = row["areaName"]
            full = row["prefectureName"] + name
            self._register("mlit", full, code)
            # Use ward abbreviations only under an explicit designated-city scope.
            for scope in (code[:2] + "000", row["parent"] or code):
                self._register(scope, full, code)
                self._register(scope, name, code)
                if row["geographyType"] == "designated_city_ward" and scope == row["parent"]:
                    self._register(scope, name.removeprefix(self.areas[scope]["areaName"]), code)
                if "郡" in name and name.endswith(("町", "村")):
                    self._register(scope, name.split("郡", 1)[1], code)

    def _register(self, scope, name, code):
        ids = self.names.setdefault(scope, {})
        key = _normalize(name)
        if ids.setdefault(key, code) != code:
            ids[key] = None

    def _towns(self, code):
        index = {}
        if code not in self.census["areas"]:
            return index
        data = read_checked(self.directory / "areas" / f"{code}.json", self.census["sha256"][code])
        name = self.areas[code]["areaName"]
        if (data["areaCode"] != code or data["asOf"] != self.census["asOf"]
                or data["areaName"] not in (name, name.split("郡", 1)[-1])):
            raise ValueError(f"Census location mismatch for {code}")
        by_code = {}
        for row in data["rows"]:
            town, aza, level = row["townName"], row["azaName"], row["level"]
            names = (town, aza) if level == 4 else (town,)
            if level == 1 or any(not name.strip() or PLACEHOLDER.fullmatch(name.strip()) for name in names):
                continue
            town_code = row["townCode"]
            if not re.fullmatch({2: r"[0-9]{4}", 3: r"[0-9]{4}", 4: r"[0-9]{6}"}[level], town_code):
                raise ValueError(f"Invalid Census town code for {code}")
            by_code[town_code] = row if town_code not in by_code else None
            key = _normalize("".join(names))
            if index.setdefault(key, town_code) != town_code:
                index[key] = None
        # A unique child can belong to one of several identically named town totals.
        # Only navigate to a parent independently identifiable in the same Census area.
        for child, row in by_code.items():
            if not row or row["level"] != 4:
                continue
            parent = by_code.get(child[:4])
            if (parent and parent["level"] == 3 and parent["townName"] == row["townName"]
                    and index.get(_normalize(row["townName"])) == child[:4]):
                self.parent_towns[code, child] = (child[:4], row["townName"])
        return index

    def _town(self, code, address):
        if code not in self.towns:
            self.towns[code] = self._towns(code)
        # A named town alone must not match a similarly prefixed district or an unknown chome.
        key = re.split(r"(?:の?各?一部|地内|まで|ほか|[0-9]+(?:番|号|-|[~〜][0-9]+番))", address, 1)[0]
        return self.towns[code].get(key)

    def _listed_chome(self, location, ward, parent, item):
        """Only a whole field like 港区虎ノ門一丁目・二丁目内 can share a prefix."""
        code = item["areaCode"]
        _, town = parent
        prefix = ward + town
        if (self.areas[code]["geographyType"] != "special_ward" or len(location) > 100
                or not location.startswith(prefix)):
            return []
        terms = re.split(r"・|、|及び", location[len(prefix):].removesuffix("内"))
        if len(terms) < 2:
            return []
        children = []
        for term in terms:
            if not re.fullmatch(r"(?:[一二三四五六七八九十]+|[0-9０-９]{1,2})丁目", term):
                return []
            child = self.towns[code].get(_normalize(town + term))
            if self.parent_towns.get((code, child)) != parent or child in children:
                return []
            children.append(child)
        return [{**item, "townId": f"town-2025-{code}-{child}", "quote": location} for child in children]

    def resolve(self, source: str, area_codes: list[str], row: dict) -> list[dict]:
        if source == "mlit-urban-certifications":
            region = row.get("region")
            match = REGION.fullmatch(region) if isinstance(region, str) else None
            quote = match[1].strip() if match else ""
            code = self.names["mlit"].get(_normalize(quote))
            if (not code or EXCLUDED.search(re.sub(r"\s+", "", region)) or row.get("areaCodes", area_codes) != area_codes
                    or (area_codes and area_codes != [code[:2] + "000"])):
                return []
            return [{"areaCode": code, "relation": "municipality", "field": "region", "quote": quote}]

        if source not in FIELDS:
            return []
        scope, field = FIELDS[source]
        if area_codes != [scope]:
            return []
        location = row
        for key in field.split("."):
            location = location.get(key) if isinstance(location, dict) else None
        if not isinstance(location, str):
            return []

        results = {}
        names = self.names.get(scope, {})
        exact = field in ("wardName", "municipality")
        pieces = [(location, False, location)] if exact else _pieces(location)
        for part, endpoint, quote in pieces:
            value = _normalize(part)
            name = max((n for n in names if value.startswith(n)), key=len, default="")
            code = names.get(name)
            if not code or (exact and value != name):
                continue
            if field == "wardName" and (row.get("wardCode") != code or self.areas[code]["parent"] != scope):
                continue
            if source == "osaka-city-eia" and value != name:
                continue
            suffix = value[len(name):]
            town = self._town(code, suffix) if suffix else None
            relation = "endpoint" if endpoint else "town" if town else "municipality"
            item = {"areaCode": code, "relation": relation, "field": field, "quote": quote}
            if town:
                item["townId"] = f"town-2025-{code}-{town}"
                if parent := self.parent_towns.get((code, town)):
                    item["parentTownId"] = f"town-2025-{code}-{parent[0]}"
                    if source == "tokyo-eia" and not endpoint:
                        if listed := self._listed_chome(location, name, parent, item):
                            return listed
            results.setdefault((code, relation, town), item)
        return list(results.values())
