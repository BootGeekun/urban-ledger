"""Use retained observations, not the moving latest entries, for named regressions."""
import json
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from project_links import records

AS_OF = "2026-12-19T05:00:00Z"
SOURCES = {
    "tokyo-eia", "tokyo-yurakucho", "tokyo-yurakucho-progress", "nagoya-eia",
    "osaka-city-eia", "osaka-pref-eia", "osaka-city-planning-inspections", "osaka-naniwasuji",
    "mlit-urban-certifications",
}


def frozen_inventory():
    read = records._read_file

    def retained(root, relative):
        raw = read(root, relative)
        if relative.endswith("/current.json"):
            index = json.loads(raw)
            index["observations"] = [item for item in index["observations"] if item["observedAt"] <= AS_OF]
            return json.dumps(index).encode()
        return raw

    selected = {k: records.COLLECTOR_DOMAINS[k] for k in SOURCES}
    with patch.object(records, "COLLECTOR_DOMAINS", selected), patch.object(records, "_read_file", retained):
        return records.inventory(ROOT)
