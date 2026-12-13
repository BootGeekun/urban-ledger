"""Validate and rebuild price observations for two specific municipal sale programmes."""

import argparse
from datetime import date
from hashlib import sha256
from importlib import import_module
import json
from pathlib import Path
import re

from publish_retail_rent import json_bytes
from source_registry import SALE_OFFERS as ADAPTERS


REPO = Path(__file__).resolve().parents[1]


def metadata(source):
    a = import_module(ADAPTERS[source])
    return {
        "dataset": source, "source": a.SOURCE, "url": a.URL, "attribution": a.ATTRIBUTION,
        "terms": a.TERMS, "areaCode": a.AREA, "propertyType": a.KIND,
        "applicationThrough": a.END, "currency": "JPY", "areaUnit": "m2",
        "areaBasis": "登記専有面積" if a.KIND == "condo" else "宅地面積",
    }


def digest(value):
    return sha256(json_bytes(value)).hexdigest()


def release(source, manifest):
    """Compare consecutive observations only. Absence isn't a sale or a price of zero."""
    base = metadata(source)
    if (not isinstance(manifest, dict) or not isinstance(manifest.get("editions"), list)
            or not manifest["editions"] or manifest != {**base, "editions": manifest["editions"]}):
        raise ValueError(f"{source}: invalid sale manifest")
    observations, known_areas, prior = [], {}, {}
    for edition in manifest["editions"]:
        if not isinstance(edition, dict) or set(edition) != {"observedOn", "sourceSha256", "rows", "rowsSha256"}:
            raise ValueError("Unexpected municipal observation fields")
        day, rows = edition["observedOn"], edition["rows"]
        if (not isinstance(day, str) or date.fromisoformat(day).isoformat() != day
                or (base["applicationThrough"] and day > base["applicationThrough"])
                or (observations and day <= observations[-1]["observedOn"])):
            raise ValueError("Invalid or unordered sale observation date")
        if (not re.fullmatch(r"[0-9a-f]{64}", edition["sourceSha256"]) or digest(rows) != edition["rowsSha256"]
                or not isinstance(rows, list) or not rows):
            raise ValueError("Missing or corrupt sale observation")
        import_module(ADAPTERS[source]).validate(rows)
        current = {row["id"]: row for row in rows}
        if len(current) != len(rows) or current == prior:
            raise ValueError("Duplicate or unchanged sale observation")
        published = []
        for key, row in current.items():
            if (set(row) != {"id", "areaSqm", "priceYen", "status"}
                    or known_areas.setdefault(key, row["areaSqm"]) != row["areaSqm"]):
                raise ValueError("Unknown fields or a reused sale ID")
            previous = prior.get(key)
            comparable = previous and "closed" not in (previous["status"], row["status"])
            old = previous["priceYen"] if comparable else None
            published.append({
                **row, "previousPriceYen": old,
                "changeYen": row["priceYen"] - old if old is not None else None,
            })
        observations.append({"observedOn": day, "rows": published,
                             "absentSincePrevious": sorted(prior.keys() - current.keys())})
        prior = current
    return {
        **base, "version": digest(manifest), "observations": observations,
        "processedBy": "街模様が自治体の公開資料から物件番号・面積・価格・受付表示を抽出し、前回との差額を算出。",
        "note": "自治体の特定の募集で示された売出価格。地域相場や成約価格、現在の購入可否は示しません。"
                "日付は初回・変化を確認した日で、価格の改定日や契約日とは異なります。",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, choices=ADAPTERS)
    parser.add_argument("--raw", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    manifest = (args.raw or REPO / "data/raw" / args.source) / "manifest.json"
    body = release(args.source, json.loads(manifest.read_bytes()))
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "current.json").write_bytes(json_bytes(body))


if __name__ == "__main__":
    main()
