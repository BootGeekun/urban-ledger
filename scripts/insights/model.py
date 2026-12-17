"""Evidence and readings belong to one requested geography. Sources keep their own scope."""
from datetime import date
from math import isfinite
import re
from urllib.parse import urlsplit

from .inputs import CODE, DATASETS

ID = re.compile(r"[a-z][a-z0-9_]{0,63}")
PURPOSES = ("common", "sell", "buy", "move", "land")
STATION_LABELS = ("stationCode", "stationName", "operator", "line")
STATION_PREFIXES = {"station-passengers": "station_", "land-station-context": "station_nearby_"}


def valid_period(period):
    if not isinstance(period, str):
        return False
    bounds = period.split("/")
    if len(bounds) not in (1, 2) or len(bounds[0]) != len(bounds[-1]) or bounds[0] > bounds[-1]:
        return False
    for value in bounds:
        if not re.fullmatch(r"[0-9]{4}(?:-[0-9]{2}(?:-[0-9]{2})?)?", value):
            return False
        try:
            date.fromisoformat(value + "-01" * (2 - value.count("-")))
        except ValueError:
            return False
    return True


def source_url(url):
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password
            and not re.search(r"[\s\\<>]", url))


def check_fact(fact, city):
    code = city["areaCode"]
    if (not ID.fullmatch(fact["id"]) or fact["dataset"] not in DATASETS or not fact["text"].strip()
            or not fact["unit"].strip() or not valid_period(fact["period"]) or not fact["areaName"].strip()
            or not CODE.fullmatch(fact["areaCode"])):
        raise ValueError(f"Invalid fact: {fact['id']} in {code}")
    if fact["areaCode"] != code:
        if (fact["dataset"] != "retail-rent" or fact["areaCode"] != city["parent"]
                or fact["areaName"] not in fact["text"]):
            raise ValueError(f"Mixed geography: {fact['id']} in {code}")
    elif fact["areaName"] != city["areaName"]:
        raise ValueError(f"Mismatched area name: {code}")
    if not fact["values"] or not all(
        re.fullmatch(r"[a-z][a-zA-Z0-9]{0,63}", key) and key != "constructor" and
        (value is None or (type(value) in (int, float) and isfinite(value)))
        for key, value in fact["values"].items()
    ):
        raise ValueError(f"Invalid metric: {fact['id']} in {code}")
    if not fact["sources"] or not all(source_url(url) for url in fact["sources"]):
        raise ValueError(f"Missing or invalid citation: {fact['id']} in {code}")
    if prefix := STATION_PREFIXES.get(fact["dataset"]):
        station = fact.get("station", {})
        if (set(station) != set(STATION_LABELS) or not all(isinstance(v, str) and v.strip() for v in station.values())
                or not re.fullmatch(r"(?!000000)[0-9]{6}", station["stationCode"])
                or fact["id"] != prefix + station["stationCode"]):
            raise ValueError(f"Station identity mismatch in {code}")
    elif "station" in fact:
        raise ValueError(f"Unexpected station identity in {code}")


class Analysis:
    def __init__(self, city, ledger):
        self.city = city
        self.ledger = ledger
        self.code = city["areaCode"]
        self.name = city["areaName"]
        self.facts = {}
        self.signals = []
        self.limitations = []

    def add(self, id, dataset, period, text, values, unit, *, sources=None, area_code=None, area_name=None, station=None):
        if id in self.facts:
            raise ValueError(f"Duplicate evidence: {id}")
        if sources is None:
            sources = self.ledger.sources(dataset)
        fact = {
            "id": id, "dataset": dataset, "areaCode": area_code or self.code,
            "areaName": area_name or self.name, "period": period, "text": text,
            "sources": list(dict.fromkeys(sources)), "values": values, "unit": unit,
        }
        if station is not None:
            fact["station"] = {key: station[key] for key in STATION_LABELS}
        check_fact(fact, self.city)
        self.facts[id] = fact

    def mark(self, signal):
        if not ID.fullmatch(signal):
            raise ValueError(f"Invalid signal: {signal}")
        if signal not in self.signals:
            self.signals.append(signal)

    def limit(self, text):
        if text and text not in self.limitations:
            self.limitations.append(text)
