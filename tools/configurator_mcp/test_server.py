#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Unit tests for tools/configurator_mcp/server.py."""

from __future__ import annotations

import http.client
import io
import json
import pathlib
import threading
import time
import unittest

import server as mcp_mod

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
WEB_DIR = REPO_ROOT / "configurator"
BRIDGE_JS = pathlib.Path(__file__).resolve().parent / "bridge.js"


class TestConfiguratorMcpServer(unittest.TestCase):
    def setUp(self) -> None:
        self.hub = mcp_mod.BridgeHub(token="test-secret-token-123", poll_timeout_s=1.0)
        self.httpd = mcp_mod.create_http_server(WEB_DIR, BRIDGE_JS, self.hub, port=0)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.mcp = mcp_mod.McpServer(self.hub, self.url)

    def tearDown(self) -> None:
        self.hub.close()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2.0)

    def _http_request(
        self,
        method: str,
        path: str,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3.0)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, dict(resp.getheaders()), data
        finally:
            conn.close()

    def test_index_html_injects_bridge_and_keeps_disk_file_clean(self) -> None:
        status, headers, body = self._http_request("GET", "/")
        self.assertEqual(status, 200)
        html = body.decode("utf-8")
        self.assertIn('window.__TANDEM_MCP_TOKEN__ = "test-secret-token-123";', html)
        self.assertIn('<script src="/__tandem_mcp/bridge.js"></script>', html)
        self.assertIn("no-store", headers.get("Cache-Control", ""))

        disk_html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("__TANDEM_MCP_TOKEN__", disk_html)
        self.assertNotIn("bridge.js", disk_html)

    def test_bridge_js_and_static_assets_served(self) -> None:
        status, _, body = self._http_request("GET", "/__tandem_mcp/bridge.js")
        self.assertEqual(status, 200)
        self.assertIn(b"TandemConfigurator", body)

        status_app, _, body_app = self._http_request("GET", "/app.js")
        self.assertEqual(status_app, 200)
        self.assertIn(b"window.TandemConfigurator", body_app)

    def test_poll_and_reply_reject_missing_or_wrong_token_and_bad_origin(self) -> None:
        status, _, _ = self._http_request("GET", "/__tandem_mcp/poll")
        self.assertEqual(status, 403)

        status, _, _ = self._http_request(
            "GET", "/__tandem_mcp/poll", headers={"X-Tandem-Bridge-Token": "wrong-token"}
        )
        self.assertEqual(status, 403)

        status, _, _ = self._http_request(
            "POST",
            "/__tandem_mcp/reply",
            headers={
                "X-Tandem-Bridge-Token": "test-secret-token-123",
                "Origin": "https://evil.example",
                "Content-Type": "application/json",
            },
            body=b'{"id":"req-1","ok":true}',
        )
        self.assertEqual(status, 403)

    def test_mcp_lifecycle_and_disconnected_error(self) -> None:
        init_resp = self.mcp.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}
        )
        assert init_resp is not None
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "tandem-configurator-mcp")

        self.assertIsNone(
            self.mcp.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"})
        )

        ping_resp = self.mcp.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        assert ping_resp is not None
        self.assertEqual(ping_resp["result"], {})

        list_resp = self.mcp.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        assert list_resp is not None
        tool_names = {t["name"] for t in list_resp["result"]["tools"]}
        self.assertIn("get_bridge_status", tool_names)
        self.assertIn("get_live_snapshot", tool_names)
        self.assertIn("list_known_devices", tool_names)
        self.assertIn("connect_known", tool_names)
        self.assertIn("send_command", tool_names)

        status_resp = self.mcp.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "get_bridge_status", "arguments": {}},
            }
        )
        assert status_resp is not None
        status_payload = json.loads(status_resp["result"]["content"][0]["text"])
        self.assertFalse(status_payload["browser_connected"])
        self.assertEqual(status_payload["url"], self.url)

        err_resp = self.mcp.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "get_state", "arguments": {}},
            }
        )
        assert err_resp is not None
        self.assertTrue(err_resp["result"]["isError"])

    def test_end_to_end_long_poll_rpc_round_trip(self) -> None:
        headers = {
            "X-Tandem-Bridge-Token": "test-secret-token-123",
            "Origin": f"http://127.0.0.1:{self.port}",
        }
        poll_started = threading.Event()
        browser_errors: list[Exception] = []

        def fake_browser() -> None:
            try:
                poll_started.set()
                status, _, body = self._http_request("GET", "/__tandem_mcp/poll", headers=headers)
                if status != 200:
                    raise AssertionError(f"Expected 200 from poll, got {status}")
                req = json.loads(body.decode("utf-8"))
                reply_payload = json.dumps(
                    {
                        "id": req["id"],
                        "ok": True,
                        "result": {"connected": True, "transport": "Serial", "method": req["method"]},
                    }
                ).encode("utf-8")
                r_status, _, _ = self._http_request(
                    "POST",
                    "/__tandem_mcp/reply",
                    headers={**headers, "Content-Type": "application/json"},
                    body=reply_payload,
                )
                if r_status != 200:
                    raise AssertionError(f"Expected 200 from reply, got {r_status}")
            except Exception as exc:  # pragma: no cover
                browser_errors.append(exc)

        t = threading.Thread(target=fake_browser, daemon=True)
        t.start()
        poll_started.wait(timeout=1.0)
        # Wait briefly for the server to register the active poll.
        deadline = time.monotonic() + 2.0
        while not self.hub.is_browser_connected() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(self.hub.is_browser_connected())

        resp = self.mcp.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 42,
                "method": "tools/call",
                "params": {"name": "get_state", "arguments": {}},
            }
        )
        t.join(timeout=2.0)
        self.assertEqual(browser_errors, [])
        assert resp is not None
        self.assertNotIn("isError", resp["result"])
        parsed = json.loads(resp["result"]["content"][0]["text"])
        self.assertTrue(parsed["connected"])
        self.assertEqual(parsed["transport"], "Serial")
        self.assertEqual(parsed["method"], "get_state")

    def test_stdio_loop_handles_invalid_json_and_ping(self) -> None:
        stdin = io.StringIO("not-json\n" + json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}) + "\n")
        stdout = io.StringIO()
        self.mcp.serve_stdio(stdin=stdin, stdout=stdout)
        lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["error"]["code"], -32700)
        self.assertEqual(lines[1]["id"], 7)
        self.assertEqual(lines[1]["result"], {})


if __name__ == "__main__":
    unittest.main()
