"""Only adopted public data can supply facts to comparison templates or drafts."""
import json
import re
from urllib.parse import urlsplit

from insights.inputs import CODE, MARKETS, Ledger, check_manifest, digest, read_checked
from insights.model import ID, source_url, valid_period


DATASET = "insight-comparisons"
FAMILY = "family-services"
PRICE = "residential-condo-price-index"
VOLUME = "existing-home-sales-volume"
MONTHLY = "reins-monthly"
KINKI = "reins-kinki"
PREFECTURE = re.compile(r"(?:0[1-9]|[1-3][0-9]|4[0-7])")
ALL_INPUTS = ("resident-registry", "resident-ages", FAMILY, PRICE, VOLUME, MONTHLY, KINKI)
HOSTS = {
    "resident-ages": "www.e-stat.go.jp", FAMILY: "www.cfa.go.jp", PRICE: "www.mlit.go.jp",
    VOLUME: "www.mlit.go.jp", KINKI: "www.kinkireins.or.jp", MONTHLY: "www.retpc.jp",
}


def area_code(value):
    """Five digits on disk. Only prefectures have a two-digit CLI alias."""
    if PREFECTURE.fullmatch(value):
        return value + "000"
    if CODE.fullmatch(value) or (len(value) == 5 and PREFECTURE.fullmatch(value[:2]) and value[2:] == "000"):
        return value
    raise ValueError("Expected a prefecture or municipal code")


def unique(rows, **match):
    found = [row for row in rows if all(row[key] == value for key, value in match.items())]
    if len(found) > 1:
        raise ValueError(f"Ambiguous comparison observations: {match}")
    return found[0] if found else None


class Sources(Ledger):
    """The two MLIT indices carry their complete series inside the hashed manifest."""
    def __init__(self, published):
        if published.is_symlink():
            raise ValueError("Unexpected published directory link")
        super().__init__(published)

    def manifest(self, dataset):
        if dataset not in (PRICE, VOLUME, MONTHLY, FAMILY):
            return super().manifest(dataset)
        if dataset not in self._manifests:
            path = self.root / dataset / "current.json"
            if path.is_symlink() or path.parent.is_symlink():
                raise ValueError("Unexpected comparison source link")
            header = json.loads(path.read_bytes())
            if dataset == FAMILY:
                check_manifest(FAMILY, header)
            elif (header["dataset"] != dataset
                    or digest({k: v for k, v in header.items() if k != "version"}) != header["version"]):
                raise ValueError(f"Invalid comparison source version: {dataset}")
            self._manifests[dataset] = header
        return self._manifests[dataset]

    def indexed(self, dataset, code):
        if dataset not in (MONTHLY, KINKI) or not PREFECTURE.fullmatch(code):
            raise ValueError("Invalid dataset or area for an indexed comparison")
        header = self.manifest(dataset)
        ref = header["areas"].get(code)
        if ref is None:
            return None
        if ref["path"] != f"areas/{code}.json":
            raise ValueError("Invalid area path")
        area = read_checked(self.root / dataset / ref["path"], ref["sha256"])
        if dataset in MARKETS:
            fields = ("frequency", "columns", "credit", "sourceUrl", "editing", "through")
            valid = area["code"] == code and area["name"] == ref["name"] and area["through"] == ref["through"]
        else:
            fields = ("methodology", "through", "sourceAttribution", "terms")
            valid = area["areaCode"] == code and area["areaName"] == ref["areaName"]
        if (not valid or area["dataset"] != dataset
                or any(area[field] != header[field] for field in fields)):
            raise ValueError(f"Comparison geography or source mismatch: {dataset} {code}")
        return area


def fact(code, name, fact_id, dataset, period, unit, values, sources, text, *, kind="actual"):
    if (not ID.fullmatch(fact_id) or dataset not in HOSTS or not valid_period(period)
            or not text.strip() or not name.strip() or kind not in {"actual", "plan"}
            or not sources or len(sources) != len(set(sources))
            or not all(source_url(url) and urlsplit(url).netloc == HOSTS[dataset] for url in sources)
            or not values or not all(type(v) in (float, int) and abs(v) < 2**53 for v in values.values())):
        raise ValueError(f"Unverifiable comparison evidence: {code} {fact_id}")
    return {
        "id": fact_id, "dataset": dataset, "kind": kind, "areaCode": code, "areaName": name,
        "period": period, "unit": unit, "values": values, "sources": sources, "text": text,
    }


def input_digest(scope, purpose, facts):
    # Keep unrelated release changes and presentation edits outside the key.
    return digest({
        "schemaVersion": 1, "scope": scope, "purpose": purpose,
        "evidence": [{key: value for key, value in f.items() if key != "text"} for f in facts],
    })


def page(scope, facts, signals, summary, caution, templates):
    """Numbers, comparisons and caveats never come from generated prose."""
    ids = [f["id"] for f in facts]
    code, name = facts[0]["areaCode"], facts[0]["areaName"]
    if (len(set(ids)) != len(ids) or len({f["dataset"] for f in facts}) < 2
            or not all(f["areaCode"] == code and f["areaName"] == name for f in facts)):
        raise ValueError("Comparison must use distinct same-area sources")
    return {
        "schemaVersion": 1, "areaCode": code, "areaName": name, "scope": scope,
        "evidence": facts, "signals": signals,
        "readings": {
            purpose: {
                "method": "template", "inputDigest": input_digest(scope, purpose, facts),
                "summary": summary, "caution": caution, "evidence": ids,
                "title": title, "body": body, "next": followup,
            }
            for purpose, (title, body, followup) in templates.items()
        },
    }
