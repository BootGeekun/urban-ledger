"""Bind the selectors used for an offline article to that article's private trace."""

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path

from insights import project_analysis
from insights.project_candidates import _strict_json
from insights.projects import ROOT, private_location

from .checkpoint import read_private


def prepare(cases, selection, stories, primary, out, *, root=ROOT, as_of=None):
    for path in (cases, selection, stories, out):
        private_location(path, root)
    now = datetime.now(timezone.utc)
    if as_of and as_of > now:
        raise ValueError("A review date cannot be in the future")
    spec = _strict_json(read_private(cases))
    facts, trace = project_analysis.prepare(
        spec, _strict_json(read_private(selection)), root, primary, as_of or now)
    # Hash the same in-memory citations that passed the editorial checks. A
    # document digest alone cannot distinguish two rows of the same register.
    for project in spec["projects"]:
        trace[project["id"]]["citationDigest"] = project_analysis.fingerprint(project["evidence"])
    project_analysis.save_edition(out, facts, trace, _strict_json(read_private(stories)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("input", "selection", "stories", "primary-root", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    os.umask(0o077)
    args = parser.parse_args()
    try:
        prepare(args.input, args.selection, args.stories, args.primary_root, args.out)
    except (OSError, KeyError, AttributeError, IndexError, TypeError, ValueError):
        parser.error("Check the private inputs, evidence, stories and unused output directory")


if __name__ == "__main__":
    main()
