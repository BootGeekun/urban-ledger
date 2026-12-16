"""Publish per-collector discovery indexes for immutable, timestamped observations."""

import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re

from project_sources import COLLECTOR_DOMAINS


ROOT = Path(__file__).resolve().parents[1]
PUBLISHED = "data/published/project-history"
INDEXES = "data/published/project-history-index"
SNAPSHOT = re.compile(r"[0-9]{4}(?:-[0-9]{2}){2}T[0-9]{2}(?:-[0-9]{2}){2}Z\.json")
STAMP = re.compile(r"[0-9]{4}(?:-[0-9]{2}){2}T[0-9]{2}(?::[0-9]{2}){2}Z")
DIGEST = re.compile(r"[0-9a-f]{64}")


def index_path(source):
    if source not in COLLECTOR_DOMAINS:
        raise ValueError("Unknown project collector")
    return f"{INDEXES}/{source}/current.json"


def accepted_observations(source, previous):
    prior = json.loads(previous)
    if (not isinstance(prior, dict) or set(prior) != {"schemaVersion", "source", "observations"}
            or type(prior["schemaVersion"]) is not int or prior["schemaVersion"] != 1
            or prior["source"] != source or not isinstance(prior["observations"], list)
            or not prior["observations"]):
        raise ValueError("Invalid accepted observation index")
    latest = ""
    for entry in prior["observations"]:
        if (not isinstance(entry, dict) or set(entry) != {"observedAt", "sha256"}
                or not isinstance(entry["observedAt"], str) or not STAMP.fullmatch(entry["observedAt"])
                or not isinstance(entry["sha256"], str) or not DIGEST.fullmatch(entry["sha256"])
                or entry["observedAt"] <= latest):
            raise ValueError("Invalid entry in accepted observation index")
        latest = entry["observedAt"]
        datetime.strptime(latest, "%Y-%m-%dT%H:%M:%SZ")
    return prior["observations"]


def index_bytes(source, snapshots, previous=None):
    """Append in observation order. Never hash metadata, original PDFs or reserialized JSON."""
    index_path(source)
    observations = accepted_observations(source, previous) if previous is not None else []
    data = {"schemaVersion": 1, "source": source, "observations": observations}
    for name, content in snapshots:
        if not SNAPSHOT.fullmatch(name):
            raise ValueError("Invalid observation name")
        stamp = datetime.strptime(name, "%Y-%m-%dT%H-%M-%SZ.json").isoformat() + "Z"
        if observations and stamp <= observations[-1]["observedAt"]:
            raise ValueError("Project observations must append in chronological order")
        observations.append({"observedAt": stamp, "sha256": sha256(content).hexdigest()})
    if not observations:
        raise ValueError("Missing project observations")
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()


def rebuild(root, source):
    index_path(source)
    directory = root / PUBLISHED / source
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f"Invalid observation directory for {source}")
    files = sorted(directory.iterdir())
    if any(path.is_symlink() or not path.is_file() for path in files):
        raise ValueError(f"Invalid observation path for {source}")
    return index_bytes(source, ((path.name, path.read_bytes()) for path in files))


def verify_indexes(root):
    base = root / INDEXES
    if (base.is_symlink() or not base.is_dir()
            or {entry.name for entry in base.iterdir()} != COLLECTOR_DOMAINS.keys()):
        raise ValueError("Project indexes do not match the collector roster")
    for source in COLLECTOR_DOMAINS:
        path = root / index_path(source)
        if (path.parent.is_symlink() or path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o111
                or list(path.parent.iterdir()) != [path] or path.read_bytes() != rebuild(root, source)):
            raise ValueError(f"Project index differs from retained history for {source}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Root of the generated per-collector indexes")
    args = parser.parse_args()
    for collector in COLLECTOR_DOMAINS:
        target = args.output / collector / "current.json"
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(rebuild(ROOT, collector))
