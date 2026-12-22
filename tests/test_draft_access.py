from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import issue_analysis_transport as auth


class DraftAccessTest(unittest.TestCase):
    def test_other_service_accounts_are_never_used_for_drafts(self):
        other = {
            "OPENAI_WIF_AUDIENCE": "https://api.openai.com/v1",
            "OPENAI_IDENTITY_PROVIDER_ID": "idp_example",
            "OPENAI_ISSUE_ANALYSIS_SERVICE_ACCOUNT_ID": "user-incident",
            "OPENAI_REPAIR_SERVICE_ACCOUNT_ID": "user-repair",
            "OPENAI_API_KEY": "unused",
        }
        with patch.dict(auth.os.environ, other, clear=True), patch.object(auth, "_request_json") as send:
            with self.assertRaisesRegex(auth.TransportError, "OPENAI_DEVELOPMENT_DRAFTS_SERVICE_ACCOUNT_ID"):
                auth.check_draft_access()
            send.assert_not_called()

    def test_connect_is_read_only_without_disclosing_metadata(self):
        out = StringIO()
        with (patch.object(auth, "get_draft_access_token", return_value="unused"),
              patch.object(auth, "_request_json", return_value={"object": "list", "data": ["private"]}) as send,
              redirect_stdout(out)):
            auth.check_draft_access()
            self.assertNotIn("private", out.getvalue())
            self.assertEqual([c.args[2] for c in send.call_args_list],
                             ["/v1/batches?limit=1", "/v1/files?purpose=batch&limit=1"])
            for call in send.call_args_list:
                self.assertEqual(call.args[1], "api.openai.com")
                self.assertEqual(call.kwargs, {"bearer": "unused"})

    def test_report_permissions_individually(self):
        out = StringIO()
        with (patch.object(auth, "get_draft_access_token", return_value="unused"),
              patch.object(auth, "_request_json", side_effect=[
                  auth.TransportError("Batch failed with HTTP 403"), {"object": "list", "data": []}]),
              redirect_stdout(out), self.assertRaisesRegex(auth.TransportError, "403")):
            auth.check_draft_access()
        self.assertIn("Files metadata read succeeded", out.getvalue())

    def test_owner_on_main_only(self):
        workflow = (ROOT / ".github/workflows/development-drafts.yml").read_text()
        for check in ("github.ref == 'refs/heads/main'", "github.run_attempt == '1'",
                      "github.triggering_actor == github.actor", "github.actor_id == github.repository_owner_id",
                      "id-token: write", "persist-credentials: false", "vars.DEVELOPMENT_DRAFTS_PAUSED"):
            self.assertIn(check, workflow)
        # The sole non-login value may be used only by the GET-only recovery step.
        read = workflow.split("- name: Recover one previously accepted response", 1)[1].split("- name:", 1)[0]
        self.assertIn("if: inputs.operation == 'receipt'", read)
        self.assertIn("DRAFT_RECEIPT_REFERENCE: ${{ secrets.DRAFT_RECEIPT_REFERENCE }}", read)
        self.assertEqual(workflow.count("secrets."), 1)
        self.assertNotIn("secrets", workflow.replace(read, ""))
        self.assertNotIn("secrets[", read)
        for danger in ("pull_request", "contents: write", "actions: write", "schedule:",
                       "OPENAI_ISSUE_", "OPENAI_REPAIR_", "OPENAI_API_KEY"):
            self.assertNotIn(danger, workflow)
