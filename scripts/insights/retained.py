"""Check past readings against the same dates in a newer release, without fetching history."""
from .inputs import DATASETS, MARKETS


def end_period(manifest):
    if "through" in manifest:
        return manifest["through"]
    if "years" in manifest:
        return max(manifest["years"])
    return manifest["asOf"]


class RetainedInputs:
    """Present a date-limited view *after* Ledger verifies today's files and identities.

    Ordinary appended months/years are deliberately invisible. A correction,
    dropped old row, or changed definition must still reproduce the adopted
    reading. Never pretend that a replaced single-edition table is its predecessor.
    """
    def __init__(self, ledger, ends):
        self.ledger = ledger
        self.root = ledger.root
        self.headers = {}
        if set(ends) != set(DATASETS):
            raise ValueError("Incomplete source periods in regional insights")
        for name in DATASETS:
            header = ledger.manifest(name)
            end, current = ends[name], end_period(header)
            if type(end) is not type(current) or end > current:
                raise ValueError(f"Source period moved backwards: {name}. Refresh the regional readings.")
            if current != end and ("asOf" in header or name in ("land-station-context", "station-directory")):
                raise ValueError(f"Replaced single-edition input: {name}. Refresh the regional readings.")
            self.headers[name] = {**header}
            if "years" in header and end != current:
                if end not in header["years"]:
                    raise ValueError(f"Missing source year: {name} {end}")
                self.headers[name]["years"] = [year for year in header["years"] if year <= end]
            if "through" in header:
                self.headers[name]["through"] = end

    def manifest(self, name):
        return self.headers[name]

    def sources(self, name, *years):
        return self.ledger.sources(name, *years)

    def area(self, name, code):
        doc = self.ledger.area(name, code)
        if not doc:
            return doc
        if name in MARKETS:
            end = self.manifest(name)["through"]
            if doc["through"] < end:
                raise ValueError(f"Market period moved backwards: {name} {code}")
            # New series can appear in a municipality with other, older series.
            # Merely backdating the header would add false missing-value warnings.
            rows = [row for row in doc["rows"] if row[3] <= end]
            return {**doc, "through": end, "rows": rows} if rows else None
        if name == "retail-rent":
            end = self.manifest(name)["through"]
            pairs = [(month, value) for month, value in zip(doc["months"], doc["values"], strict=True)
                     if month <= end]
            if not pairs and doc["months"]:
                return None
            return {**doc, "months": [m for m, _ in pairs], "values": [v for _, v in pairs],
                    "unavailableMonths": [m for m in doc.get("unavailableMonths", []) if m <= end]}
        return doc
