#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Localhost-only MCP server & browser bridge for Tandem Configurator HIL testing.

Runs a 127.0.0.1-bound HTTP server that serves configurator/ static files while
injecting a token-gated dev bridge (tools/configurator_mcp/bridge.js) into
index.html in memory, keeping the release configurator/ bundle free of MCP code.
Communicates with AI clients over MCP JSON-RPC 2.0 on stdio.
"""

from __future__ import annotations

import argparse
import hmac
import http.server
import json
import mimetypes
import os
import pathlib
import queue
import secrets
import sys
import threading
import time
import urllib.parse
from typing import Any

DEFAULT_PORT = 8765
BRIDGE_PREFIX = "/__tandem_mcp/"
SERVER_INFO = {"name": "tandem-configurator-mcp", "version": "0.1.0"}
DEFAULT_PROTOCOL_VERSION = "2024-11-05"


class BridgeError(RuntimeError):
    """Raised when a browser bridge RPC fails or times out."""


class BridgeHub:
    """Thread-safe coordinator between MCP tool calls and the browser long-poll loop."""

    def __init__(self, token: str | None = None, poll_timeout_s: float = 20.0) -> None:
        self.token: str = token or secrets.token_urlsafe(24)
        self.poll_timeout_s: float = poll_timeout_s
        self._req_queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self._lock = threading.Lock()
        self._pending: dict[str, tuple[threading.Event, dict[str, Any]]] = {}
        self._req_seq = 0
        self._active_polls = 0
        self._last_seen_monotonic: float = 0.0
        self._last_seen_wall: float = 0.0
        self._closed = False

    def verify_token(self, provided: str | None) -> bool:
        return bool(provided) and hmac.compare_digest(provided, self.token)

    def mark_poll_enter(self) -> None:
        with self._lock:
            self._active_polls += 1
            self._last_seen_monotonic = time.monotonic()
            self._last_seen_wall = time.time()

    def mark_poll_exit(self) -> None:
        with self._lock:
            self._active_polls = max(0, self._active_polls - 1)
            self._last_seen_monotonic = time.monotonic()
            self._last_seen_wall = time.time()

    def is_browser_connected(self) -> bool:
        with self._lock:
            if self._active_polls > 0:
                return True
            if self._last_seen_monotonic <= 0:
                return False
            return (time.monotonic() - self._last_seen_monotonic) < 5.0

    def status_dict(self, url: str) -> dict[str, Any]:
        with self._lock:
            connected = self._active_polls > 0 or (
                self._last_seen_monotonic > 0
                and (time.monotonic() - self._last_seen_monotonic) < 5.0
            )
            last_seen_ago_s = (
                round(time.monotonic() - self._last_seen_monotonic, 2)
                if self._last_seen_monotonic > 0
                else None
            )
        return {
            "url": url,
            "browser_connected": connected,
            "last_seen_seconds_ago": last_seen_ago_s,
            "hint": (
                "Browser tab is connected to the MCP bridge."
                if connected
                else f"Open {url} in Chrome/Edge and click Connect WebHID or Connect Serial."
            ),
        }

    def next_request(self, timeout_s: float | None = None) -> dict[str, Any] | None:
        wait = self.poll_timeout_s if timeout_s is None else timeout_s
        self.mark_poll_enter()
        try:
            if self._closed:
                return None
            return self._req_queue.get(timeout=wait)
        except queue.Empty:
            return None
        finally:
            self.mark_poll_exit()

    def submit_reply(self, req_id: str, payload: dict[str, Any]) -> bool:
        with self._lock:
            self._last_seen_monotonic = time.monotonic()
            self._last_seen_wall = time.time()
            entry = self._pending.get(req_id)
            if entry is None:
                return False
            evt, box = entry
            box.update(payload)
            evt.set()
            return True

    def call_browser(
        self, method: str, params: dict[str, Any] | None = None, timeout_s: float = 10.0
    ) -> Any:
        if not self.is_browser_connected():
            raise BridgeError(
                "No Tandem Configurator browser tab is connected to the MCP bridge. "
                "Call get_bridge_status to get the localhost URL and open it in Chrome/Edge."
            )

        with self._lock:
            self._req_seq += 1
            req_id = f"req-{self._req_seq}"
            evt = threading.Event()
            box: dict[str, Any] = {}
            self._pending[req_id] = (evt, box)

        self._req_queue.put({"id": req_id, "method": method, "params": params or {}})
        try:
            if not evt.wait(timeout=timeout_s):
                raise BridgeError(f"Timed out after {timeout_s:.1f}s waiting for browser '{method}'")
            if not box.get("ok"):
                raise BridgeError(str(box.get("error") or f"Browser '{method}' failed"))
            return box.get("result")
        finally:
            with self._lock:
                self._pending.pop(req_id, None)

    def close(self) -> None:
        self._closed = True
        self._req_queue.put({"id": "", "method": "", "params": {}})


def inject_bridge_script(html: str, token: str) -> str:
    """Inject the per-session token and dev bridge script tag into index.html in memory."""
    snippet = (
        f"\n  <script>window.__TANDEM_MCP_TOKEN__ = {json.dumps(token)};</script>\n"
        f'  <script src="{BRIDGE_PREFIX}bridge.js"></script>\n'
    )
    lower = html.lower()
    idx = lower.rfind("</body>")
    if idx >= 0:
        return html[:idx] + snippet + html[idx:]
    return html + snippet


def is_allowed_origin(origin: str | None, port: int) -> bool:
    """Allow absent Origin (same-origin GET) or explicit localhost/127.0.0.1 on the bound port."""
    if not origin:
        return True
    return origin in {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}


class ReusableThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def create_http_server(
    web_dir: pathlib.Path,
    bridge_js_path: pathlib.Path,
    hub: BridgeHub,
    port: int = DEFAULT_PORT,
) -> ReusableThreadingHTTPServer:
    """Create a 127.0.0.1-only HTTP server serving configurator/ plus the MCP bridge."""
    web_dir = web_dir.resolve()
    bridge_js_path = bridge_js_path.resolve()

    class ConfiguratorBridgeHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
            # Keep stdout clean for MCP JSON-RPC and avoid noisy poll logs on stderr.
            return

        def _send_bytes(
            self,
            status: int,
            body: bytes,
            content_type: str,
            cache_control: str = "no-store",
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache_control)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _check_bridge_auth(self) -> bool:
            bound_port = self.server.server_address[1]
            origin = self.headers.get("Origin")
            if not is_allowed_origin(origin, bound_port):
                self._send_bytes(403, b"Forbidden origin", "text/plain; charset=utf-8")
                return False
            token = self.headers.get("X-Tandem-Bridge-Token")
            if not hub.verify_token(token):
                self._send_bytes(403, b"Invalid bridge token", "text/plain; charset=utf-8")
                return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path

            if path == f"{BRIDGE_PREFIX}bridge.js":
                try:
                    data = bridge_js_path.read_bytes()
                except OSError:
                    self._send_bytes(404, b"Bridge script missing", "text/plain; charset=utf-8")
                    return
                self._send_bytes(200, data, "application/javascript; charset=utf-8")
                return

            if path == f"{BRIDGE_PREFIX}poll":
                if not self._check_bridge_auth():
                    return
                req = hub.next_request()
                if not req or not req.get("id"):
                    self.send_response(204)
                    self.send_header("Content-Length", "0")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    return
                payload = json.dumps(req).encode("utf-8")
                self._send_bytes(200, payload, "application/json; charset=utf-8")
                return

            if path in ("/", "/index.html"):
                index_path = web_dir / "index.html"
                try:
                    html = index_path.read_text(encoding="utf-8")
                except OSError:
                    self._send_bytes(404, b"index.html not found", "text/plain; charset=utf-8")
                    return
                injected = inject_bridge_script(html, hub.token).encode("utf-8")
                self._send_bytes(200, injected, "text/html; charset=utf-8")
                return

            rel = urllib.parse.unquote(path).lstrip("/")
            candidate = (web_dir / rel).resolve()
            if not candidate.is_relative_to(web_dir) or not candidate.is_file():
                self._send_bytes(404, b"Not found", "text/plain; charset=utf-8")
                return

            ctype, _ = mimetypes.guess_type(str(candidate))
            if not ctype:
                ctype = "application/octet-stream"
            elif ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype = f"{ctype}; charset=utf-8"
            self._send_bytes(200, candidate.read_bytes(), ctype)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path != f"{BRIDGE_PREFIX}reply":
                self._send_bytes(404, b"Not found", "text/plain; charset=utf-8")
                return
            if not self._check_bridge_auth():
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_bytes(400, b"Bad Content-Length", "text/plain; charset=utf-8")
                return
            if length < 0 or length > 2 * 1024 * 1024:
                self._send_bytes(413, b"Payload too large", "text/plain; charset=utf-8")
                return

            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_bytes(400, b"Invalid JSON", "text/plain; charset=utf-8")
                return

            req_id = str(data.get("id") or "")
            if not req_id:
                self._send_bytes(400, b"Missing request id", "text/plain; charset=utf-8")
                return

            hub.submit_reply(req_id, data)
            self._send_bytes(200, b'{"ok":true}', "application/json; charset=utf-8")

    return ReusableThreadingHTTPServer(("127.0.0.1", port), ConfiguratorBridgeHandler)


TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_bridge_status",
        "description": (
            "Return the localhost URL for the dev Configurator MCP bridge and whether "
            "a Chrome/Edge tab is currently connected."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "get_state",
        "description": (
            "Read the latest Tandem Configurator state: connection status, active transport, "
            "device caps/mode/role/fw, axis configs, telemetry, toast message, and UI flags."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "get_live_snapshot",
        "description": (
            "Read the latest live device inputs (raw & shaped axes, buttons, POV hat, telemetry, "
            "noise/circularity diagnostics) side-by-side with browser navigator.getGamepads() state."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "list_known_devices",
        "description": (
            "List previously browser-authorized WebHID devices and WebSerial ports that can be "
            "connected programmatically without a user-gesture OS picker."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "connect_known",
        "description": (
            "Connect (or reconnect) to a previously authorized WebHID device or WebSerial port "
            "without needing a user gesture. Cleanly disconnects any active session first."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "transport": {
                    "type": "string",
                    "enum": ["hid", "serial"],
                    "description": "Transport type ('hid' or 'serial'). Defaults to first available.",
                },
                "index": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "Zero-based index from list_known_devices (default 0).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "sample_live",
        "description": (
            "Sample live device inputs and OS Gamepad API state over a short window to measure "
            "axis min/max/avg, jitter, button presses, and hat directions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "duration_ms": {
                    "type": "integer",
                    "minimum": 50,
                    "maximum": 5000,
                    "default": 500,
                    "description": "Sampling window in milliseconds (50-5000, default 500).",
                },
                "interval_ms": {
                    "type": "integer",
                    "minimum": 10,
                    "maximum": 250,
                    "default": 25,
                    "description": "Polling interval in milliseconds (10-250, default 25).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_logs",
        "description": (
            "Read captured browser console warnings/errors, unhandled rejections, and recent "
            "RX/TX transport frames (commands, responses, raw serial lines, live frames)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["all", "console", "frames", "live"],
                    "default": "all",
                    "description": "Which log buffer(s) to return.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 50,
                    "description": "Maximum entries per buffer.",
                },
                "clear": {
                    "type": "boolean",
                    "default": False,
                    "description": "Clear the returned buffer(s) after reading.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "send_command",
        "description": (
            "Send a @TANDEM protocol command (without the '$TANDEM ' prefix, e.g. 'caps', 'get', "
            "'status', 'save') through the browser tab's active WebHID or WebSerial transport."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Command string to send, e.g. 'caps', 'status', 'live 1'.",
                },
                "expected_cmd": {
                    "type": "string",
                    "description": "Optional expected JSON 'cmd' response key (defaults to first token).",
                },
                "timeout_ms": {
                    "type": "integer",
                    "minimum": 100,
                    "maximum": 15000,
                    "default": 3000,
                    "description": "Command timeout in milliseconds.",
                },
            },
            "required": ["command"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ui_action",
        "description": (
            "Trigger a safe UI control in Tandem Configurator to test the real browser UI path "
            "(tab switching, save/reset/calibrate buttons, role/mode dropdowns, axis fields)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "switch_tab",
                        "set_live_source",
                        "click_save",
                        "click_reset",
                        "click_disconnect",
                        "click_center_all",
                        "click_sweep_all",
                        "click_apply_all",
                        "click_reset_diag",
                        "set_show_all_axes",
                        "set_show_all_btns",
                        "set_stick_role",
                        "set_stick_mode",
                        "set_base_mode",
                        "set_axis_field",
                        "apply_axis",
                    ],
                },
                "params": {
                    "type": "object",
                    "description": "Action-specific parameters (e.g. {tab: 'calib'}, {axis: 0, field: 'dz', value: 0.05}).",
                },
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "wait_for_condition",
        "description": (
            "Wait inside the browser tab until a HIL condition is met (e.g., reconnect after "
            "reboot, mode change, toast text, button press, or non-zero POV hat)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "condition": {
                    "type": "string",
                    "enum": [
                        "connected",
                        "disconnected",
                        "mode_equals",
                        "toast_contains",
                        "button_pressed",
                        "hat_nonzero",
                    ],
                },
                "value": {
                    "description": "Optional target value (mode string, toast substring, or 0-based button index)."
                },
                "timeout_ms": {
                    "type": "integer",
                    "minimum": 100,
                    "maximum": 30000,
                    "default": 5000,
                },
                "poll_ms": {
                    "type": "integer",
                    "minimum": 20,
                    "maximum": 500,
                    "default": 50,
                },
            },
            "required": ["condition"],
            "additionalProperties": False,
        },
    },
]


class McpServer:
    """Minimal zero-dependency MCP JSON-RPC 2.0 server."""

    def __init__(self, hub: BridgeHub, url: str) -> None:
        self.hub = hub
        self.url = url

    def _call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "get_bridge_status":
            data = self.hub.status_dict(self.url)
            return {"content": [{"type": "text", "text": json.dumps(data, indent=2)}]}

        timeout_s = 10.0
        if name == "sample_live":
            dur = float(arguments.get("duration_ms", 500))
            timeout_s = max(10.0, (dur / 1000.0) + 5.0)
        elif name == "wait_for_condition":
            dur = float(arguments.get("timeout_ms", 5000))
            timeout_s = max(10.0, (dur / 1000.0) + 5.0)
        elif name == "send_command":
            dur = float(arguments.get("timeout_ms", 3000))
            timeout_s = max(10.0, (dur / 1000.0) + 5.0)
        elif name == "connect_known":
            timeout_s = 15.0

        valid_tools = {t["name"] for t in TOOLS}
        if name not in valid_tools:
            return {
                "isError": True,
                "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
            }

        try:
            result = self.hub.call_browser(name, arguments, timeout_s=timeout_s)
            return {"content": [{"type": "text", "text": json.dumps(result, indent=2)}]}
        except BridgeError as exc:
            return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}

        if method == "notifications/initialized":
            return None

        if req_id is None:
            return None

        if method == "initialize":
            client_version = params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": client_version,
                    "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO,
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

        if method == "tools/call":
            name = str(params.get("name") or "")
            arguments = params.get("arguments") or {}
            if not isinstance(arguments, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "Tool arguments must be an object"},
                }
            return {"jsonrpc": "2.0", "id": req_id, "result": self._call_tool(name, arguments)}

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(self, stdin: Any = None, stdout: Any = None) -> None:
        in_stream = stdin if stdin is not None else sys.stdin
        out_stream = stdout if stdout is not None else sys.stdout
        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                out_stream.write(json.dumps(err_resp) + "\n")
                out_stream.flush()
                continue

            response = self.handle_message(msg)
            if response is not None:
                out_stream.write(json.dumps(response) + "\n")
                out_stream.flush()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the Tandem Configurator localhost MCP bridge server."
    )
    parser.add_argument(
        "-p",
        "--port",
        type=int,
        default=int(os.environ.get("TANDEM_MCP_PORT", str(DEFAULT_PORT))),
        help=f"Localhost HTTP port (default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--serve-only",
        action="store_true",
        help="Serve configurator/ + bridge on 127.0.0.1 without MCP stdio loop.",
    )
    args = parser.parse_args()

    here = pathlib.Path(__file__).resolve().parent
    repo_root = here.parent.parent
    web_dir = repo_root / "configurator"
    bridge_js_path = here / "bridge.js"

    hub = BridgeHub()
    httpd = create_http_server(web_dir, bridge_js_path, hub, port=args.port)
    bound_port = httpd.server_address[1]
    url = f"http://127.0.0.1:{bound_port}/"

    http_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    http_thread.start()
    print(f"[tandem-configurator-mcp] Serving {web_dir} at {url}", file=sys.stderr, flush=True)

    try:
        if args.serve_only:
            while True:
                time.sleep(1.0)
        else:
            mcp = McpServer(hub, url)
            mcp.serve_stdio()
    except KeyboardInterrupt:
        pass
    finally:
        hub.close()
        httpd.shutdown()
        httpd.server_close()


if __name__ == "__main__":
    main()
