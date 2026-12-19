"""Private, file-based blind rounds for in-session reviewers. No provider, SQLite or network."""
from pathlib import Path
import re
import stat
from uuid import uuid4

from draft_regional_insight import compact
from insights import budget
from insights.inputs import digest
from insights.project_candidates import _strict_json
from insights.projects import ROOT, private_location, write_private
from .provider import MODELS
from .state import require_continuity


class Panel:
    """A local answer is reusable only for this role and immutable question."""

    engine = "local-panel"
    sent = 0
    blocked = 0

    def __init__(self, directory: Path, *, verify=False):
        private_location(directory, ROOT)
        if not verify:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        budget.private_file(directory, stat.S_ISDIR)
        self.directory = directory
        self.round_id = None
        self.accepted = {}
        self.requests = {role: {} for role in MODELS}
        self.answers = {}
        for role in MODELS:
            path = directory / f"{role}.answers.json"
            if not path.exists() and not path.is_symlink():
                self.answers[role] = {}
                continue
            budget.private_file(path, stat.S_ISREG)
            if path.stat().st_size > 16 * 1024 * 1024:
                raise ValueError("Oversize review round")
            data = _strict_json(path.read_bytes())
            if (not isinstance(data, dict) or data.keys() != {"role", "answers"} or data["role"] != role
                    or not isinstance(data["answers"], dict)
                    or any(not re.fullmatch(r"[a-f0-9]{64}", key) for key in data["answers"])):
                raise ValueError("Invalid local review file")
            self.answers[role] = data["answers"]

    def vote(self, case_id, role, payload):
        key = panel_id(case_id, role, payload)
        if key in self.accepted and self.accepted[key] != digest(self.answers[role].get(key)):
            raise ValueError("A verified panel answer was removed or changed")
        if key in self.answers[role]:
            self.accepted[key] = digest(self.answers[role][key])
            return {"requestId": key, "status": "cached", "answer": self.answers[role][key]}
        self.ask_again(role, key, payload)
        return {"requestId": key, "status": "not_requested"}

    def ask_again(self, role, key, payload):
        self.accepted.pop(key, None)
        self.requests[role][key] = {
            "instructions": payload["instructions"], "input": payload["input"],
            "schema": payload["text"]["format"]["schema"],
        }

    def check_output(self, path):
        names = {"inputs.json"} | {f"{role}.{kind}.json" for role in MODELS for kind in ("questions", "answers")}
        if path.resolve().parent == self.directory.resolve() and path.name in names:
            raise ValueError("Reserved local review file name")

    def check_history(self, root):
        path = self.directory / "inputs.json"
        if path.exists() or path.is_symlink():
            budget.private_file(path, stat.S_ISREG)
            previous = _strict_json(path.read_bytes())
            if (previous.get("kind") != "project_link_inputs"
                    or not re.fullmatch(r"[a-f0-9]{32}", previous.get("panelId", ""))):
                raise ValueError("Invalid review history")
            require_continuity(root, previous)
            self.round_id = previous["panelId"]
            self.accepted = previous["verifiedAnswers"]
            if (not isinstance(self.accepted, dict)
                    or not all(re.fullmatch("[a-f0-9]{64}", x) for pair in self.accepted.items() for x in pair)):
                raise ValueError("Invalid verified answer index")
        else:
            if any(self.directory.glob("*.questions.json")) or any(self.directory.glob("*.answers.json")):
                raise ValueError("Missing local review history")
            self.round_id = uuid4().hex

    def save(self, sources):
        paths = {role: self.directory / f"{role}.questions.json" for role in self.requests}
        for path in paths.values():
            if path.is_symlink() or path.exists() and (
                    not path.is_file() or _strict_json(path.read_bytes()).get("kind") != "project_link_questions"):
                raise ValueError("Refusing to overwrite a different review file")
        # Pin the round before writing reproducible question files. An
        # interruption during the very first handoff must be resumable.
        state = {"kind": "project_link_inputs", "panelId": self.round_id, "sources": sources,
                 "verifiedAnswers": self.accepted}
        write_private(self.directory / "inputs.json", compact(state) + "\n")
        for role, path in paths.items():
            packet = {"kind": "project_link_questions", "role": role, "questions": self.requests[role]}
            write_private(path, compact(packet) + "\n")


def panel_id(case_id, role, payload):
    return digest([Panel.engine, case_id, role, payload["instructions"], payload["input"], payload["text"]])


class Assisted:
    """Reuse verified panel votes without relabelling them as provider responses."""

    def __init__(self, panel, provider):
        self.panel = panel
        self.provider = provider
        if not panel.accepted:
            raise ValueError("A verified seed round is required")
        for key, value in panel.accepted.items():
            if not any(key in answers and digest(answers[key]) == value for answers in panel.answers.values()):
                raise ValueError("Verified answer missing from the seed panel")

    def for_question(self, case_id, role, payload):
        key = panel_id(case_id, role, payload)
        if key in self.panel.accepted:
            return self.panel
        if key in self.panel.answers[role]:
            raise ValueError("Finish validating the local panel before requesting more votes")
        return self.provider
