# Tandem Configurator Local MCP Bridge (Browser HIL Testing)

`tools/configurator_mcp/` provides a zero-dependency, localhost-only **Model Context Protocol (MCP)** bridge that lets an AI agent inspect and interact with a live **Tandem Configurator** browser tab during Hardware-in-the-Loop (HIL) testing.

## Architecture (Zero MCP Logic in Release Configurator)

```text
AI Agent <-- MCP (JSON-RPC 2.0 stdio) --> tools/configurator_mcp/server.py (127.0.0.1:8765)
                                                  ^
                                                  | HTTP long-poll + token (127.0.0.1 only)
                                                  v
                                        tools/configurator_mcp/bridge.js (injected in-memory)
                                                  |
                                                  v
                                        window.TandemConfigurator (configurator/app.js)
```

- **Release bundle stays clean:** `configurator/index.html` and GitHub Pages (`.github/workflows/pages.yml`) ship **zero** MCP files and **zero** MCP logic.
- **Clean app API:** `configurator/app.js` exposes only a small general-purpose `window.TandemConfigurator` facade (`getState`, `getLiveSnapshot`, `listKnownDevices`, `connectKnown`, `sendCommand`, `uiAction`, `setTrafficTap`) backed by the app's existing live state and UI controls.
- **On-the-fly dev injection:** `tools/configurator_mcp/server.py` serves `configurator/` on `127.0.0.1` (default port `8765`), injects a per-process random token and `<script src="/__tandem_mcp/bridge.js">` into `index.html` in memory, and validates both `Origin` and `X-Tandem-Bridge-Token` on all bridge endpoints.
- **Zero external dependencies:** Uses Python 3.11+ standard library only (no `pip install`).

## Setup (Any MCP Client)

Register `tools/configurator_mcp/server.py` as a **stdio** MCP server in your MCP client's configuration file (using your local path to this repository and `python` or `python3` as appropriate for your OS):

```json
{
  "mcpServers": {
    "tandem-configurator": {
      "command": "python3",
      "args": ["/path/to/tandem/tools/configurator_mcp/server.py"]
    }
  }
}
```

> Pass `--port <N>` (or set `TANDEM_MCP_PORT`) if port `8765` is already in use. On Windows, use `"command": "python"` if `python3` is not on `PATH`.

## HIL Testing Workflow

1. Start/reload your MCP client so `tandem-configurator` is active.
2. Open **`http://127.0.0.1:8765/`** in Chrome or Edge (confirm the subtle bottom-right **`MCP Bridge: Connected`** pill appears).
3. Click **Connect WebHID** or **Connect Serial** once to grant the browser device picker permission.
4. Ask the agent to inspect live state, compare device telemetry against `navigator.getGamepads()`, check JS console errors and raw frames, send `@TANDEM` commands, or drive UI controls — all sharing your single open connection with zero COM/HID port-lock contention.

## Available MCP Tools

| Tool | Purpose |
| :--- | :--- |
| `get_bridge_status` | Return the localhost URL and whether a browser tab is connected. |
| `get_state` | Connection status, transport, device `caps`, axis configs, telemetry, toast, and UI flags. |
| `get_live_snapshot` | Latest device live axes/buttons/hat/telemetry/diagnostics alongside OS `navigator.getGamepads()`. |
| `list_known_devices` | List previously authorized WebHID devices and WebSerial ports (no user gesture needed). |
| `connect_known` | Programmatically connect/reconnect to an already-authorized WebHID or WebSerial device. |
| `sample_live` | Sample live device + Gamepad API inputs over `50–5000 ms` (min/max/avg, buttons/hats seen). |
| `get_logs` | Captured `console.warn`/`console.error`/uncaught errors + bounded RX/TX transport frame buffers. |
| `send_command` | Send a `@TANDEM` command over the browser tab's active WebHID or WebSerial transport. |
| `ui_action` | Trigger real UI controls (`switch_tab`, `click_save`, `click_reset`, mode/role selects, axis edits). |
| `wait_for_condition` | Poll inside the tab for `connected`, `disconnected`, `mode_equals`, `toast_contains`, `button_pressed`, or `hat_nonzero`. |

## Running Unit Tests

```bash
python -m unittest discover -s tools/configurator_mcp -v
```
