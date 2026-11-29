// SPDX-License-Identifier: GPL-3.0-only
(() => {
  "use strict";

  const ALLOWED_HOSTS = new Set(["127.0.0.1", "localhost"]);
  const TOKEN = window.__TANDEM_MCP_TOKEN__;
  if (!ALLOWED_HOSTS.has(window.location.hostname) || typeof TOKEN !== "string" || !TOKEN) {
    return;
  }

  const MAX_CONSOLE_LOGS = 200;
  const MAX_PROTOCOL_FRAMES = 200;
  const MAX_LIVE_FRAMES = 60;

  const consoleLogs = [];
  const protocolFrames = [];
  const liveFrames = [];

  function pushBounded(arr, item, maxLen) {
    arr.push(item);
    if (arr.length > maxLen) {
      arr.splice(0, arr.length - maxLen);
    }
  }

  function safeSerializeArg(arg) {
    if (arg instanceof Error) {
      return arg.stack || `${arg.name}: ${arg.message}`;
    }
    if (typeof arg === "string") return arg;
    try {
      return JSON.stringify(arg);
    } catch (_) {
      return String(arg);
    }
  }

  const origWarn = console.warn.bind(console);
  const origError = console.error.bind(console);
  console.warn = (...args) => {
    pushBounded(
      consoleLogs,
      { ts: Date.now(), level: "warn", message: args.map(safeSerializeArg).join(" ") },
      MAX_CONSOLE_LOGS
    );
    origWarn(...args);
  };
  console.error = (...args) => {
    pushBounded(
      consoleLogs,
      { ts: Date.now(), level: "error", message: args.map(safeSerializeArg).join(" ") },
      MAX_CONSOLE_LOGS
    );
    origError(...args);
  };

  window.addEventListener("error", (event) => {
    pushBounded(
      consoleLogs,
      {
        ts: Date.now(),
        level: "uncaught",
        message: event.message || "Uncaught error",
        source: event.filename || "",
        line: event.lineno || 0,
      },
      MAX_CONSOLE_LOGS
    );
  });

  window.addEventListener("unhandledrejection", (event) => {
    pushBounded(
      consoleLogs,
      {
        ts: Date.now(),
        level: "unhandledrejection",
        message: safeSerializeArg(event.reason),
      },
      MAX_CONSOLE_LOGS
    );
  });

  function attachTrafficTap() {
    const api = window.TandemConfigurator;
    if (!api || typeof api.setTrafficTap !== "function") {
      return false;
    }
    api.setTrafficTap((entry) => {
      if (entry.kind === "live" || entry.kind === "live_bin") {
        pushBounded(liveFrames, entry, MAX_LIVE_FRAMES);
      } else {
        pushBounded(protocolFrames, entry, MAX_PROTOCOL_FRAMES);
      }
    });
    return true;
  }

  function createStatusBadge() {
    const badge = document.createElement("div");
    badge.id = "tandem-mcp-bridge-badge";
    badge.textContent = "MCP Bridge: Connecting...";
    Object.assign(badge.style, {
      position: "fixed",
      right: "12px",
      bottom: "12px",
      zIndex: "9999",
      padding: "4px 10px",
      borderRadius: "999px",
      fontFamily: "monospace",
      fontSize: "12px",
      background: "rgba(20, 26, 36, 0.9)",
      color: "#cbd5e1",
      border: "1px solid #334155",
      pointerEvents: "none",
      boxShadow: "0 2px 8px rgba(0, 0, 0, 0.35)",
    });
    document.body.appendChild(badge);
    return badge;
  }

  function setBadgeState(badge, status) {
    if (!badge) return;
    if (status === "connected") {
      badge.textContent = "MCP Bridge: Connected";
      badge.style.color = "#86efac";
      badge.style.borderColor = "#16a34a";
    } else if (status === "reconnecting") {
      badge.textContent = "MCP Bridge: Reconnecting...";
      badge.style.color = "#fde047";
      badge.style.borderColor = "#ca8a04";
    } else {
      badge.textContent = `MCP Bridge: ${status}`;
    }
  }

  function getApi() {
    const api = window.TandemConfigurator;
    if (!api) {
      throw new Error("window.TandemConfigurator is not available");
    }
    return api;
  }

  async function sampleLive(params = {}) {
    const api = getApi();
    const durationMs = Math.max(50, Math.min(5000, Number(params.duration_ms ?? 500)));
    const intervalMs = Math.max(10, Math.min(250, Number(params.interval_ms ?? 25)));
    const deadline = Date.now() + durationMs;

    let samples = 0;
    const rawMin = new Array(8).fill(Infinity);
    const rawMax = new Array(8).fill(-Infinity);
    const rawSum = new Array(8).fill(0);
    const outMin = new Array(8).fill(Infinity);
    const outMax = new Array(8).fill(-Infinity);
    const outSum = new Array(8).fill(0);
    let buttonsMaskUnion = 0;
    const hatValuesSeen = new Set();
    const gpSummary = new Map();
    let lastSnapshot = null;

    while (true) {
      const snap = api.getLiveSnapshot();
      lastSnapshot = snap;
      samples += 1;
      for (let i = 0; i < 8; i++) {
        const r = Number(snap.live.raw[i] ?? 0);
        const o = Number(snap.live.out[i] ?? 0);
        if (r < rawMin[i]) rawMin[i] = r;
        if (r > rawMax[i]) rawMax[i] = r;
        rawSum[i] += r;
        if (o < outMin[i]) outMin[i] = o;
        if (o > outMax[i]) outMax[i] = o;
        outSum[i] += o;
      }
      buttonsMaskUnion = (buttonsMaskUnion | (snap.live.btns >>> 0)) >>> 0;
      hatValuesSeen.add(snap.live.hat);

      for (const gp of snap.gamepads || []) {
        let rec = gpSummary.get(gp.index);
        if (!rec) {
          rec = {
            index: gp.index,
            id: gp.id,
            axesMin: gp.axes.slice(),
            axesMax: gp.axes.slice(),
            buttonsSeen: new Set(),
            hatsSeen: new Set(),
          };
          gpSummary.set(gp.index, rec);
        }
        for (let a = 0; a < gp.axes.length; a++) {
          if (gp.axes[a] < rec.axesMin[a]) rec.axesMin[a] = gp.axes[a];
          if (gp.axes[a] > rec.axesMax[a]) rec.axesMax[a] = gp.axes[a];
        }
        for (const b of gp.buttonsPressed) {
          rec.buttonsSeen.add(b);
        }
        rec.hatsSeen.add(gp.hat);
      }

      if (Date.now() >= deadline) break;
      await new Promise((r) => setTimeout(r, intervalMs));
    }

    const axes = [];
    for (let i = 0; i < 8; i++) {
      axes.push({
        axis: i,
        rawMin: rawMin[i],
        rawMax: rawMax[i],
        rawAvg: Number((rawSum[i] / samples).toFixed(2)),
        outMin: outMin[i],
        outMax: outMax[i],
        outAvg: Number((outSum[i] / samples).toFixed(2)),
      });
    }

    return {
      durationMs,
      samples,
      connected: lastSnapshot?.connected ?? false,
      transport: lastSnapshot?.transport ?? null,
      streamHz: lastSnapshot?.streamHz ?? 0,
      buttonsMaskUnion,
      hatValuesSeen: Array.from(hatValuesSeen),
      axes,
      tlm: lastSnapshot?.tlm ?? null,
      gamepads: Array.from(gpSummary.values()).map((rec) => ({
        index: rec.index,
        id: rec.id,
        axesMin: rec.axesMin,
        axesMax: rec.axesMax,
        buttonsSeen: Array.from(rec.buttonsSeen).sort((a, b) => a - b),
        hatsSeen: Array.from(rec.hatsSeen),
      })),
    };
  }

  function getLogs(params = {}) {
    const kind = String(params.kind || "all");
    const limit = Math.max(1, Math.min(200, Number(params.limit ?? 50)));
    const clear = Boolean(params.clear);

    const out = {};
    if (kind === "all" || kind === "console") {
      out.console = consoleLogs.slice(-limit);
    }
    if (kind === "all" || kind === "frames") {
      out.frames = protocolFrames.slice(-limit);
    }
    if (kind === "all" || kind === "live") {
      out.liveFrames = liveFrames.slice(-limit);
    }
    if (clear) {
      if (kind === "all" || kind === "console") consoleLogs.length = 0;
      if (kind === "all" || kind === "frames") protocolFrames.length = 0;
      if (kind === "all" || kind === "live") liveFrames.length = 0;
    }
    return out;
  }

  async function waitForCondition(params = {}) {
    const api = getApi();
    const condition = String(params.condition || "");
    const value = params.value;
    const timeoutMs = Math.max(100, Math.min(30000, Number(params.timeout_ms ?? 5000)));
    const pollMs = Math.max(20, Math.min(500, Number(params.poll_ms ?? 50)));
    const started = Date.now();
    const deadline = started + timeoutMs;

    while (Date.now() <= deadline) {
      const st = api.getState();
      const liveSnap = api.getLiveSnapshot();
      let matched = false;

      switch (condition) {
        case "connected":
          matched = Boolean(st.connected);
          break;
        case "disconnected":
          matched = !st.connected;
          break;
        case "mode_equals":
          matched = Boolean(st.connected && st.caps && st.caps.mode === String(value || ""));
          break;
        case "toast_contains":
          matched = Boolean(
            st.toast &&
              st.toast.visible &&
              st.toast.text.toLowerCase().includes(String(value || "").toLowerCase())
          );
          break;
        case "button_pressed": {
          const btnIdx = value !== undefined && value !== null ? Number(value) : null;
          if (btnIdx !== null && Number.isInteger(btnIdx) && btnIdx >= 0 && btnIdx < 32) {
            const devPressed = ((liveSnap.live.btns >>> btnIdx) & 1) === 1;
            const gpPressed = (liveSnap.gamepads || []).some((gp) =>
              gp.buttonsPressed.includes(btnIdx)
            );
            matched = devPressed || gpPressed;
          } else {
            const devAny = (liveSnap.live.btns >>> 0) !== 0;
            const gpAny = (liveSnap.gamepads || []).some((gp) => gp.buttonsPressed.length > 0);
            matched = devAny || gpAny;
          }
          break;
        }
        case "hat_nonzero": {
          const devHat = Number(liveSnap.live.hat || 0) !== 0;
          const gpHat = (liveSnap.gamepads || []).some((gp) => Number(gp.hat || 0) !== 0);
          matched = devHat || gpHat;
          break;
        }
        default:
          throw new Error(`Unknown condition '${condition}'`);
      }

      if (matched) {
        return {
          matched: true,
          condition,
          elapsedMs: Date.now() - started,
          state: st,
          live: liveSnap.live,
          gamepads: liveSnap.gamepads,
        };
      }
      await new Promise((r) => setTimeout(r, pollMs));
    }

    return {
      matched: false,
      condition,
      elapsedMs: Date.now() - started,
      state: api.getState(),
      live: api.getLiveSnapshot().live,
    };
  }

  async function dispatchRpc(method, params) {
    const api = getApi();
    switch (method) {
      case "get_state":
        return api.getState();
      case "get_live_snapshot":
        return api.getLiveSnapshot();
      case "list_known_devices":
        return api.listKnownDevices();
      case "connect_known":
        return api.connectKnown(params || {});
      case "sample_live":
        return sampleLive(params);
      case "get_logs":
        return getLogs(params);
      case "send_command":
        return api.sendCommand(params?.command, params?.expected_cmd, params?.timeout_ms);
      case "ui_action":
        return api.uiAction(params?.action, params?.params || {});
      case "wait_for_condition":
        return waitForCondition(params);
      default:
        throw new Error(`Unknown bridge RPC method '${method}'`);
    }
  }

  async function sendReply(id, ok, payload) {
    const body = ok ? { id, ok: true, result: payload } : { id, ok: false, error: String(payload) };
    await fetch("/__tandem_mcp/reply", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Tandem-Bridge-Token": TOKEN,
      },
      body: JSON.stringify(body),
    });
  }

  async function runPollLoop(badge) {
    while (true) {
      try {
        const res = await fetch("/__tandem_mcp/poll", {
          method: "GET",
          headers: { "X-Tandem-Bridge-Token": TOKEN },
          cache: "no-store",
        });
        if (res.status === 403) {
          setBadgeState(badge, "Token Expired (Reload)");
          return;
        }
        if (res.status === 204) {
          setBadgeState(badge, "connected");
          continue;
        }
        if (!res.ok) {
          throw new Error(`Poll HTTP ${res.status}`);
        }
        setBadgeState(badge, "connected");
        const req = await res.json();
        if (req && req.id && req.method) {
          try {
            const result = await dispatchRpc(req.method, req.params || {});
            await sendReply(req.id, true, result);
          } catch (err) {
            await sendReply(req.id, false, err?.message || String(err));
          }
        }
      } catch (_) {
        setBadgeState(badge, "reconnecting");
        await new Promise((r) => setTimeout(r, 1000));
      }
    }
  }

  attachTrafficTap();
  const badge = createStatusBadge();
  runPollLoop(badge);
})();
