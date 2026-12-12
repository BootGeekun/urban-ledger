"""Use local Git for real, isolate GitHub and never use developer credentials."""

import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_publisher as probe
from source_update_pr import git, sha, UpdateError


BOT = {"id": 12345, "login": "publisher[bot]", "type": "Bot"}
BRANCH = "check/publisher-123-1"


def check(head, event="opened"):
    return dict(head_branch=BRANCH, head_sha=head, event="pull_request", run_attempt=1,
                path=".github/workflows/verify-public-data.yml", actor=BOT, triggering_actor=BOT,
                status="in_progress", conclusion=None, pull_requests=[{"number": 27}],
                display_title=f"Publisher verification · {event} · #27", html_url=f"https://example.invalid/run/{head}")


class PublisherCheckTests(unittest.TestCase):
    def test_only_initial_unassisted_run_counts(self):
        run = check("rev")
        args = (27, BRANCH, "rev", BOT["id"], "opened")
        self.assertTrue(probe.started([run], *args))
        self.assertFalse(probe.started([], *args))
        self.assertFalse(probe.started([dict(run, status="queued")], *args))
        self.assertTrue(probe.started([dict(run, status="completed", conclusion="success")], *args))
        with self.assertRaises(RuntimeError):
            probe.started([run, run], *args)
        for change in (dict(run_attempt=2), dict(conclusion="action_required"), dict(conclusion="failure"),
                       dict(display_title="Publisher verification · synchronize · #27"),
                       dict(head_sha="other"), dict(head_branch="main"), dict(event="workflow_dispatch"),
                       dict(actor={"id": 41898282}), dict(triggering_actor={"id": 1}),
                       dict(pull_requests=[{"number": 1}]), dict(path="another-workflow")):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                probe.started([{**run, **change}], *args)

    def test_isolated_draft_and_synchronize_use_only_a_new_branch(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        previous = Path.cwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(root)
        self.enterContext(patch.dict(os.environ, dict(
            GITHUB_REPOSITORY="BootGeekun/urban-ledger", GITHUB_REF="refs/heads/main",
            GH_TOKEN="fake-publisher", ACTIONS_READ_TOKEN="fake-reader", PUBLISHER="publisher",
            GITHUB_RUN_ID="123", GITHUB_RUN_ATTEMPT="1", BOT_ID=str(BOT["id"]),
            GITHUB_STEP_SUMMARY=str(root / "summary"), GITHUB_EVENT_NAME="workflow_dispatch")))
        git("init", "--bare", "-b", "main", "remote.git")
        git("init", "-b", "main", "work")
        os.chdir("work")
        git("remote", "add", "origin", str(root / "remote.git"))
        Path("data").mkdir()
        Path("data/public").write_text("retained")
        git("add", "data")
        git("-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-m", "Seed")
        git("push", "origin", "main")
        git("sparse-checkout", "set", "scripts")
        base = os.environ["GITHUB_SHA"] = sha(git("rev-parse", "HEAD"))
        heads = []

        def tip():
            return sha(git("rev-parse", f"origin/{BRANCH}"))

        def create(*args, **kwargs):
            if args == ("gh", "api", "users/publisher%5Bbot%5D"):
                return json.dumps(BOT).encode()
            self.assertIn("draft=true", args)
            self.assertIn(f"head={BRANCH}", args)
            self.assertIn("base=main", args)
            return json.dumps({"number": 27, "html_url": "https://example.invalid/27", "draft": True,
                               "user": BOT, "head": {"sha": tip()}}).encode()

        def read(token, path):
            if path == "pulls/27":
                self.assertEqual(token, "fake-publisher")
                return dict(draft=True, state="open", head=dict(ref=BRANCH, sha=tip()), base=dict(ref="main"))
            self.assertEqual(token, "fake-reader")
            if path == "git/ref/heads/main":
                return {"object": {"sha": base}}
            self.assertTrue(path.endswith("head_sha=" + tip()))
            heads.append(tip())
            return {"workflow_runs": [check(tip(), "opened" if len(heads) == 1 else "synchronize")]}

        with patch.object(probe, "read_api", side_effect=read), patch.object(probe, "run", side_effect=create):
            with patch.dict(os.environ, {"BOT_ID": "11111"}), patch.object(probe, "publish") as publish:
                with self.assertRaisesRegex(RuntimeError, "BOT_ID"):
                    probe.main()
                publish.assert_not_called()
            probe.main()
        self.assertEqual(len(set(heads)), 2)
        self.assertEqual(sha(git("rev-parse", "origin/main")), base)
        for event, head, parent in zip(("opened", "synchronize"), heads, (base, heads[0])):
            self.assertEqual(sha(git("rev-parse", head + "^")), parent)
            self.assertEqual(git("diff", "--name-only", base, head), b"publisher-check.md\n")
            self.assertIn(f"[{event}]", (root / "summary").read_text())
        with self.assertRaises(UpdateError):
            probe.publish(BRANCH, "", "opened")
        self.assertEqual(tip(), heads[-1])
