"""BiBit 网关入口路径：平台固定的 /bibit/v1/invoke 必须可用，/invoke 作为兼容入口保留。"""

from __future__ import annotations

import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdk" / "python" / "src"))

from bianbu_agent_sdk.memory.bibit_adapter import (  # noqa: E402
    ALLOWED_OPERATIONS,
    INVOKE_PATH,
    AdapterServer,
    AdapterState,
    Handler,
    _is_loopback_address,
)


class _StubState:
    def invoke(self, operation: str, params: dict) -> dict:
        return {"operation": operation, "params": params}


class AdapterPathTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = AdapterServer(("127.0.0.1", 0), _StubState(), "*")
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def post(self, path: str) -> tuple[int, dict]:
        body = json.dumps(
            {
                "protocolVersion": 1,
                "requestId": "test-1",
                "serviceId": "memory",
                "operationId": "privacy.settings.get",
                "params": {},
            }
        ).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=body, method="POST"
        )
        request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")

    def test_platform_invoke_path_serves_requests(self) -> None:
        status, payload = self.post(INVOKE_PATH)
        self.assertEqual(status, 200)
        self.assertIs(payload.get("ok"), True)
        self.assertEqual(payload.get("requestId"), "test-1")

    def test_legacy_invoke_path_still_serves_requests(self) -> None:
        status, payload = self.post("/invoke")
        self.assertEqual(status, 200)
        self.assertIs(payload.get("ok"), True)

    def test_unknown_path_is_rejected(self) -> None:
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/missing", data=b"{}", method="POST"
        )
        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(request, timeout=10)
        self.assertEqual(raised.exception.code, 404)

    def test_discovery_advertises_platform_path(self) -> None:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/", timeout=10) as response:
            payload = json.loads(response.read())
        self.assertEqual(payload.get("invokePath"), INVOKE_PATH)


MODEL_STATUS = {
    "schema_version": 1,
    "models": [
        {
            "purpose": "recall",
            "domain": "embed",
            "model_id": "qwen3-embedding-0.6b-q8_0",
            "enabled": True,
            "provider": "gateway",
        },
        {
            "purpose": "summary",
            "domain": "llm",
            "model_id": None,
            "enabled": False,
            "provider": "unconfigured",
        },
    ],
}


def _request(operation: str) -> dict:
    return {
        "protocolVersion": 1,
        "requestId": "model-status-1",
        "serviceId": "memory",
        "operationId": operation,
        "params": {},
    }


class _StubClient:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def model_status(self) -> dict:
        self.calls.append("model_status")
        return MODEL_STATUS


class _RecordingState:
    def __init__(self) -> None:
        self.operations: list[str] = []

    def invoke(self, operation: str, params: dict) -> dict:
        self.operations.append(operation)
        return {"operation": operation}


def _handler_with_peer(peer: str, state: object) -> Handler:
    """A Handler without a socket, enough to exercise `_invoke`'s peer guard."""
    handler = object.__new__(Handler)
    handler.server = SimpleNamespace(state=state)
    handler.client_address = (peer, 12345)
    return handler


class ModelStatusAdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.client = _StubClient()
        self.state = AdapterState(self.client, None)

    def test_model_status_is_allowlisted_and_forwarded(self) -> None:
        self.assertIn("system.model_status", ALLOWED_OPERATIONS)
        self.assertEqual(self.state.invoke("system.model_status", {}), MODEL_STATUS)
        self.assertEqual(self.client.calls, ["model_status"])

    def test_unlisted_operations_stay_rejected(self) -> None:
        for operation in ("system.health", "system.stats", "long_term.search_headers"):
            self.assertNotIn(operation, ALLOWED_OPERATIONS)
            with self.assertRaises(ValueError):
                self.state.invoke(operation, {})

    def test_loopback_peer_detection(self) -> None:
        for host in ("127.0.0.1", "127.0.0.42", "::1", "::ffff:127.0.0.1"):
            self.assertTrue(_is_loopback_address(host), host)
        for host in ("10.0.0.5", "192.168.1.20", "::ffff:10.0.0.5", "example.com", ""):
            self.assertFalse(_is_loopback_address(host), host)

    def test_model_status_is_refused_to_a_non_loopback_peer(self) -> None:
        state = _RecordingState()
        with self.assertRaises(PermissionError):
            _handler_with_peer("10.0.0.5", state)._invoke(_request("system.model_status"))
        self.assertEqual(state.operations, [])

    def test_model_status_is_served_to_a_loopback_peer(self) -> None:
        state = _RecordingState()
        response = _handler_with_peer("127.0.0.1", state)._invoke(
            _request("system.model_status")
        )
        self.assertIs(response["ok"], True)
        self.assertEqual(state.operations, ["system.model_status"])
        # The read boundary remains configuration-only: no address or credential.
        serialized = json.dumps(response)
        self.assertNotIn("127.0.0.1", serialized)
        self.assertNotIn("http://", serialized)


class LegacySettingsAdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        def update_settings(*, retention_days: int) -> dict:
            return {"retention_days": retention_days}

        client = SimpleNamespace(privacy=SimpleNamespace(update_settings=update_settings))
        self.state = AdapterState(client, None)

    def test_retired_backup_fields_do_not_block_active_settings(self) -> None:
        params = {
            "retention_days": 7,
            "cloud_backup_enabled": True,
            "backup_frequency": "monthly",
            "backup_scopes": ["memory"],
            "max_backup_bytes": 1024,
        }
        self.assertEqual(self.state.invoke("privacy.settings.update", params), {"retention_days": 7})

    def test_unrecognized_settings_are_not_silently_discarded(self) -> None:
        with self.assertRaisesRegex(TypeError, "retension_days"):
            self.state.invoke("privacy.settings.update", {"retention_days": 7, "retension_days": 30})


class ModelStatusEndpointTest(unittest.TestCase):
    """The status operation end to end over the real HTTP handler."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.client = _StubClient()
        cls.server = AdapterServer(("127.0.0.1", 0), AdapterState(cls.client, None), "")
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def test_model_status_round_trips_through_the_invoke_path(self) -> None:
        body = json.dumps(_request("system.model_status")).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{INVOKE_PATH}", data=body, method="POST"
        )
        request.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.loads(response.read())
        self.assertEqual(response.status, 200)
        self.assertIs(payload.get("ok"), True)
        self.assertEqual(payload.get("result"), MODEL_STATUS)
        self.assertEqual(self.client.calls, ["model_status"])


if __name__ == "__main__":
    unittest.main()
