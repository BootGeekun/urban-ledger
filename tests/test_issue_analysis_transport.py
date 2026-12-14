"""Exercise the issue analysis transport without network access."""

from io import BytesIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import issue_analysis_transport as transport


ENV = {
    "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "fake-github-request-token",
    "ACTIONS_ID_TOKEN_REQUEST_URL": (
        "https://pipelines.actions.githubusercontent.com/oidc?api-version=2.0&audience=old"
    ),
    "OPENAI_WIF_AUDIENCE": "https://api.openai.com/v1",
    "OPENAI_IDENTITY_PROVIDER_ID": "idp_example",
    "OPENAI_ISSUE_ANALYSIS_SERVICE_ACCOUNT_ID": "user-example",
    "OPENAI_API_KEY": "unused-fake-api-key",
}


class FakeResponse(BytesIO):
    def __init__(self, status, data):
        super().__init__(data if isinstance(data, bytes) else json.dumps(data).encode())
        self.status = status
        self.read_sizes = []

    def read(self, size=-1):
        self.read_sizes.append(size)
        return super().read(size)


class IssueAnalysisTransportTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(transport.os.environ, ENV, clear=True)
        env.start()
        self.addCleanup(env.stop)
        connections = patch.object(transport, "HTTPSConnection")
        self.connections = connections.start()
        self.addCleanup(connections.stop)

    def connect(self, *responses):
        connections = [Mock() for _ in responses]
        for connection, response in zip(connections, responses):
            connection.getresponse.return_value = response
        self.connections.side_effect = connections
        return connections

    def test_oidc_exchange_and_responses_request(self):
        github, exchange, responses = self.connect(
            FakeResponse(200, {"value": "fake.github.jwt"}),
            FakeResponse(200, {"access_token": "fake.openai.access", "token_type": "Bearer"}),
            FakeResponse(200, {"status": "completed", "output": []}),
        )
        token = transport.get_access_token()
        payload = {"input": "故障の要約", "store": False}
        self.assertEqual(transport.create_response(token, payload), {"status": "completed", "output": []})
        hosts = [call.args[0] for call in self.connections.call_args_list]
        self.assertEqual(hosts, ["pipelines.actions.githubusercontent.com", "auth.openai.com", "api.openai.com"])
        for call in self.connections.call_args_list:
            self.assertGreater(call.kwargs["timeout"], 0)
        for connection in (github, exchange, responses):
            connection.close.assert_called_once()

        method, target = github.request.call_args.args
        self.assertEqual((method, urlsplit(target).path), ("GET", "/oidc"))
        self.assertEqual(parse_qs(urlsplit(target).query), {
            "api-version": ["2.0"], "audience": ["https://api.openai.com/v1"],
        })
        self.assertEqual(github.request.call_args.kwargs["headers"]["Authorization"],
                         "Bearer fake-github-request-token")

        self.assertEqual(exchange.request.call_args.args, ("POST", "/oauth/token"))
        exchange_options = exchange.request.call_args.kwargs
        self.assertEqual(exchange_options["headers"], {"Accept": "application/json", "Content-Type": "application/json"})
        self.assertEqual(json.loads(exchange_options["body"]), {
            "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
            "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
            "subject_token": "fake.github.jwt",
            "identity_provider_id": "idp_example",
            "service_account_id": "user-example",
        })

        self.assertEqual(responses.request.call_args.args, ("POST", "/v1/responses"))
        response_options = responses.request.call_args.kwargs
        self.assertEqual(response_options["headers"]["Authorization"], "Bearer fake.openai.access")
        self.assertEqual(json.loads(response_options["body"]), payload)

    def test_invalid_configuration_stops_before_connecting(self):
        for name, value in (
            ("OPENAI_WIF_AUDIENCE", "https://other.example"),
            ("OPENAI_ISSUE_ANALYSIS_SERVICE_ACCOUNT_ID", ""),
            ("OPENAI_IDENTITY_PROVIDER_ID", "invalid"),
            ("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "token\r\ninjected"),
            ("ACTIONS_ID_TOKEN_REQUEST_URL", "http://pipelines.actions.githubusercontent.com/oidc"),
            ("ACTIONS_ID_TOKEN_REQUEST_URL", "https://pipelines.actions.githubusercontent.com.other.example/oidc"),
            ("ACTIONS_ID_TOKEN_REQUEST_URL", "https://someone@pipelines.actions.githubusercontent.com/oidc"),
        ):
            with self.subTest(name=name, value=value), patch.dict(transport.os.environ, {name: value}):
                with self.assertRaisesRegex(transport.TransportError, f"^Missing or invalid {name}$"):
                    transport.get_access_token()
        self.connections.assert_not_called()

    def test_redirect_is_rejected_without_reading_or_resending(self):
        response = FakeResponse(307, {"location": "https://other.example/oidc"})
        self.connect(response)
        with self.assertRaisesRegex(transport.TransportError, "^GitHub OIDC failed with HTTP 307$"):
            transport.get_access_token()
        self.connections.assert_called_once()
        self.assertEqual(response.read_sizes, [])

    def test_only_recognized_openai_error_types_are_reported(self):
        self.connect(
            FakeResponse(200, {"value": "fake.github.jwt"}),
            FakeResponse(400, {"error": "invalid_grant", "error_description": "private message"}),
            FakeResponse(429, {"error": {"type": "insufficient_quota", "message": "private message"}}),
            FakeResponse(500, {"error": {"type": "private message"}}),
        )
        with self.assertRaisesRegex(transport.TransportError, r"^OpenAI token exchange failed with HTTP 400 \(invalid_grant\)$"):
            transport.get_access_token()
        for message in (r"^OpenAI Responses failed with HTTP 429 \(insufficient_quota\)$",
                        r"^OpenAI Responses failed with HTTP 500$"):
            with self.assertRaisesRegex(transport.TransportError, message):
                transport.create_response("fake-token", {})
        self.assertEqual(self.connections.call_count, 4)

    def test_timeout_and_network_errors_do_not_expose_details(self):
        connection = self.connections.return_value
        connection.request.side_effect = [TimeoutError("private URL"), OSError("private URL")]
        for message in ("OpenAI Responses request timed out", "OpenAI Responses request failed"):
            with self.assertRaisesRegex(transport.TransportError, f"^{message}$") as raised:
                transport.create_response("fake-token", {})
            self.assertTrue(raised.exception.__suppress_context__)
        self.assertEqual(self.connections.call_count, 2)

    def test_oversized_success_and_error_bodies_are_bounded(self):
        success = FakeResponse(200, b"x" * 100)
        error = FakeResponse(400, b"x" * 100)
        self.connect(success, error)
        with patch.object(transport, "_MAX_RESPONSE_BYTES", 20), patch.object(transport, "_MAX_ERROR_BYTES", 10):
            with self.assertRaisesRegex(transport.TransportError, "^OpenAI Responses response exceeded size limit$"):
                transport.create_response("fake-token", {})
            with self.assertRaisesRegex(transport.TransportError, "^OpenAI Responses failed with HTTP 400$"):
                transport.create_response("fake-token", {})
        self.assertEqual(success.read_sizes, [21])
        self.assertEqual(error.read_sizes, [11])

    def test_malformed_json_and_missing_oidc_token_are_safe(self):
        self.connect(FakeResponse(200, b"[private"), FakeResponse(200, {"message": "private"}))
        for message in ("GitHub OIDC returned invalid JSON", "GitHub OIDC returned an invalid token"):
            with self.assertRaisesRegex(transport.TransportError, f"^{message}$"):
                transport.get_access_token()
        self.assertEqual(self.connections.call_count, 2)

    def test_invalid_responses_arguments_stop_before_connecting(self):
        for token, payload, message in (
            ("fake-token", None, "OpenAI Responses payload must be a JSON object"),
            ("fake-token", {"number": float("nan")}, "OpenAI Responses payload is not valid JSON"),
            ("token\r\ninjected", {}, "OpenAI token exchange returned an invalid token"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(transport.TransportError, f"^{message}$"):
                transport.create_response(token, payload)
        self.connections.assert_not_called()


if __name__ == "__main__":
    unittest.main()
