# AGENTS.md — Tandem Controls

**Tandem Controls** (*Twin Axes, No Drift, Except Maybe — Calibrated Online, No Trouble, Really, Only Light Soldering*) is an open-source modular controller platform (single-stick, HOTAS, HOSAS, and custom hybrid rigs).

## Source of Truth

- **Requirements live in [docs/requirements.md](docs/requirements.md)** (overview in [README.md](README.md)). Do not duplicate product requirements in this file — `AGENTS.md` defines how to organize, build, test, and evolve the codebase, while `docs/requirements.md` captures target capabilities.
- **Keep this file current:** Update `AGENTS.md` in the same change whenever scaffolding, directory layout, `platformio.ini` environments, build/test commands, or repo conventions are introduced or changed. Do not document nonexistent paths or commands as if they already exist.

---

## Development Approach & Architectural Boundaries

1. **Explore Transport Modes Independently First**
   - Treat connectivity modes (e.g., wired USB HID, BLE HID, custom wireless link + base station, WebHID/WebSerial configuration) as **independent prototypes/modules to explore and validate on their own** before deciding whether or how to unify them.
   - Avoid premature cross-mode state machines or heavy upfront unification unless explicitly requested.
   - When multiple wireless stacks are eventually combined on one MCU, keep radio lifecycle teardown/exclusivity explicit so stacks do not contend.

2. **Stay MCU-Portable (No Early Hardware Lock-In)**
   - Final MCU selection is still open (**ESP32-S3** is a leading candidate, **not yet a committed choice**). Initial prototyping starts on available **ESP32-S2** (native USB + Wi-Fi/ESP-NOW, no BLE) and **ESP32-WROOM** (BLE + Wi-Fi/ESP-NOW, no native USB) dev boards, with board-dependent feature subsets.
   - Keep MCU-, board-, and SDK-specific code (ADC, GPIO, USB, BLE, wireless radios, non-volatile storage, RTOS primitives) isolated behind thin adapters and board-config headers — never leak target-specific APIs or pin numbers into core logic.

3. **Keep Core Logic Pure & Decoupled**
   - Put hardware- and transport-independent logic (input calibration/deadzone/curve shaping, failsafe timeouts, config schema & CRC validation, binary packet codecs, report structures) in **standard, dependency-free C++**.
   - This lets prototypes share core behavior without duplicating math, makes switching MCUs cheap, and enables fast native host unit tests.

4. **Single Source of Truth for Shared Contracts**
   - Whenever prototypes or tools share wire packet layouts, HID report descriptors, or config/GATT schemas, define them once in shared headers/specs with explicit versioning and input validation.
   - Treat changes to established HID report descriptors or persisted config schemas as breaking changes requiring explicit documentation.

---

## Hardware & Portability Guardrails

- **Per-board pin configuration:** Keep pin assignments in target/board-specific headers and check each active MCU's datasheet for reserved pins (native USB, boot/strapping pins, flash/PSRAM, ADC/radio conflicts).
  - *ESP32-WROOM (classic ESP32):* BLE + Wi-Fi/ESP-NOW, **no native USB**; use **ADC1 (`GPIO32`–`GPIO39`, noting `34`–`39` are input-only)** while Wi-Fi/ESP-NOW is active (ADC2 conflicts with Wi-Fi), and avoid SPI flash pins (`GPIO6`–`GPIO11`) and strapping pins (`GPIO0`, `GPIO2`, `GPIO5`, `GPIO12`, `GPIO15`).
  - *ESP32-S2:* Native USB (`GPIO19`/`GPIO20`) + Wi-Fi/ESP-NOW, **no BLE**; prefer **ADC1 (`GPIO1`–`GPIO10`)** over ADC2 when Wi-Fi/ESP-NOW is active, and avoid strapping pins (`GPIO0`, `GPIO45`, `GPIO46`).
  - *ESP32-S3 (candidate):* Native USB (`GPIO19`/`GPIO20`) + Wi-Fi/ESP-NOW + BLE; prefer **ADC1 (`GPIO1`–`GPIO10`)** over ADC2 when Wi-Fi/ESP-NOW is active, and avoid strapping pins (`GPIO0`, `GPIO3`, `GPIO45`, `GPIO46`).
- **Power-path safety:** In any schematics, wiring docs, or hardware notes, require a proper LiPo/Li-ion charging and power-path/protection circuit — **never** wire battery voltage directly to 5V VBUS.
- **Analog & noise hygiene:** Keep ADC sampling deterministic and low-latency, and note analog/power-rail separation from RF and switching noise in hardware docs.

---

## Build Workflow & Modularity

- **Build tool:** PlatformIO (`pio` via `%USERPROFILE%\.platformio\penv\Scripts`), configured in [firmware/platformio.ini](firmware/platformio.ini).
- **Directory layout & component licenses:**
  - `firmware/` (`GPL-3.0-only`, [firmware/LICENSE](firmware/LICENSE)) — Self-contained PlatformIO project:
    - `firmware/lib/tandem_core/` — Pure, dependency-free C++17 core logic (types, input pipeline, curve/deadzone math, failsafe logic, codecs, config validation), shared across all firmware targets and native tests.
    - `firmware/lib/tandem_hal/` — MCU/board-isolated ADC1/GPIO input scanner, debounced `BootButton`, NVS config & device-settings persistence (`config_nvs`), and `HidConfigEndpoint` RTOS queue/TX adapters (`espressif32`-scoped) into `tandem::RawStickInput` / `tandem::StickInputConfig` / `tandem::DeviceSettings`.
    - `firmware/include/boards/` — Per-board capability flags and pinmaps (`board_config.h`, `esp32_wroom.h`, `esp32_s2.h`, `esp32_s3.h`), selected via `-DTANDEM_BOARD_*` build flags.
    - `firmware/src/apps/<name>/` — Standalone firmware apps (`stick`, `base_station`), selected per environment via `build_src_filter = -<*> +<apps/<name>/>`.
    - `firmware/test/` — Native host Unity unit tests (`test_core/`, `test_axis_shaping/`, `test_config_protocol/`, `test_config_storage/`, `test_device_name/`, `test_hid_config_transport/`, `test_input_pipeline/`, `test_hid_report/`, `test_failsafe/`, `test_espnow_packet/`, `test_stick_combiner/`, `test_synthetic_input/`).
  - `configurator/` (`AGPL-3.0-only`, [configurator/LICENSE](configurator/LICENSE)) — Static zero-build WebHID & WebSerial browser app (**Tandem Configurator**: `index.html`, `style.css`, `app.js`, `serve.py`) for `joy.cpl`-style live testing, Gamepad API inspection, telemetry, calibration, and curve/deadzone tuning.
  - `hardware/` (`CERN-OHL-S-2.0`, [hardware/LICENSE](hardware/LICENSE)) — KiCad schematics, PCB layouts, and BOMs.
  - `mechanical/` (`CC-BY-SA-4.0`, [mechanical/LICENSE](mechanical/LICENSE)) — Parametric CAD sources and 3D-printable enclosures/gimbals/grips.
  - `tools/` (`GPL-3.0-only`) — Repo-level Python utilities:
    - `tools/check_format.py` — Runs `clang-format --dry-run --Werror` (or `--fix`) over C/C++ files under `firmware/{include,lib,src,test}/` using the CI-pinned `clang-format` version.
    - `tools/git_version.py` — PlatformIO `pre:` script (and CLI with `--print-version` / `--print-commit`) injecting `TANDEM_FW_VERSION` (exact Git tag SemVer or `<base>-dev+<sha>` fallback, with optional `TANDEM_FW_VERSION` env override) and `TANDEM_GIT_COMMIT` scoped solely to `firmware/lib/tandem_core/src/core_info.cpp` to preserve build caches.
    - `tools/merge_bin.py` — PlatformIO `post:` script on `[esp32_base]` registering `-t mergebin` to merge bootloader, partition table, `boot_app0`, and `firmware.bin` into a `0x0`-flashable `firmware-merged.bin` via `esptool merge-bin`.
    - `tools/format_coverage_summary.py` — Renders JUnit XML, `gcovr --json`, and PR diff coverage into a Markdown report for GitHub Actions step summaries and sticky PR comments.
    - `tools/configurator_mcp/` — Zero-dependency Python 3 stdlib localhost MCP bridge (`server.py`, `bridge.js`, `test_server.py`) that serves `configurator/` on `127.0.0.1` and injects a token-gated dev bridge into `index.html` in memory for browser HIL testing without shipping MCP code in the release `configurator/` bundle ([docs/configurator_mcp.md](docs/configurator_mcp.md)).
  - `.clang-format` / `.editorconfig` — Authoritative C++17 formatting rules (Google style with 150-column limit) and cross-language editor defaults; detailed guidelines live in [docs/coding_standard.md](docs/coding_standard.md).
- **Binary-bloat hygiene (Hardware & Mechanical):** Keep lightweight KiCad schematics/PCB sources (`hardware/`) and parametric CAD sources (`mechanical/`) in Git; publish compiled `.stl` mesh packs and manufacturing Gerber `.zip` archives as **GitHub Releases** assets rather than committing binary packs to Git.
- **Defined environments & commands:**
  - C++ format check / auto-fix: `python tools/check_format.py` (`--fix` to format in-place, `--strict-version` to enforce the CI-pinned binary)
  - Configurator MCP bridge unit tests: `python -m unittest discover -s tools/configurator_mcp -v`
  - Native unit tests: `pio test -d firmware -e native`
  - Native unit tests with coverage: `pio test -d firmware -e native_cov`
  - Unified capability-gated stick firmware (`firmware/src/apps/stick/` — USB HID, BLE HID with WebHID-over-HOGP config, and ESP-NOW TX with mutually exclusive radio teardown; optional `-DTANDEM_DEFAULT_TRANSPORT_MODE=0|1|2`, `-DTANDEM_STICK_SYNTHETIC_DEFAULT`): `pio run -d firmware -e esp32_s3_stick`, `pio run -d firmware -e esp32_wroom_stick` (Left) / `esp32_wroom_stick_right` (Right), `pio run -d firmware -e esp32_s2_stick`
  - USB Base Station (`ESP32-S2` / `ESP32-S3`, Dual or Combined USB HID + failsafe): `pio run -d firmware -e esp32_s2_base_station` (Dual) / `esp32_s2_base_station_combined` (Combined), `pio run -d firmware -e esp32_s3_base_station`
  - Merged flashable binary (`0x0`): `pio run -d firmware -e <env> -t mergebin`
  - Serial console: `pio device monitor -d firmware -b 115200` (add `-p <PORT>` if multiple boards are connected; on ESP32-S2 native USB CDC, press `RST` after attaching if you want to see the boot banner)
  - All default firmware targets: `pio run -d firmware`
- **CI, Releases & Pages:** GitHub Actions uses shared reusable workflow [.github/workflows/_checks.yml](.github/workflows/_checks.yml) and composite action [.github/actions/setup-platformio/action.yml](.github/actions/setup-platformio/action.yml):
  - [.github/workflows/ci.yml](.github/workflows/ci.yml) runs `_checks.yml` (`C++ Format Check` via `python tools/check_format.py --strict-version`, `pio test -d firmware -e native -v` publishing JUnit XML results via `dorny/test-reporter`, and `pio test -d firmware -e native_cov` publishing `firmware/lib/tandem_core/` `gcovr` + PR diff coverage to the step summary, sticky same-repo PR comment, and HTML artifact) alongside cached `pio run -d firmware` firmware builds on pushes to `main` and pull requests.
  - [.github/workflows/release.yml](.github/workflows/release.yml) triggers on `v*` SemVer tags and `workflow_dispatch`, runs `_checks.yml` (without coverage), compiles and merges all 7 firmware targets cleanly from source (no compiled build-object cache) + `SHA256SUMS.txt`, uploads workflow artifacts, and publishes GitHub Releases on `v*` tags (automatically marking `-alpha`/`-beta`/`-rc` tags as prereleases).
  - [.github/workflows/pages.yml](.github/workflows/pages.yml) deploys `configurator/` (**Tandem Configurator**) to GitHub Pages (`https://tandem-controls.github.io/tandem/`).

---

## Embedded C++ Coding Guidelines

- **Formatting & style standard:** Follow [docs/coding_standard.md](docs/coding_standard.md) (`.clang-format` based on Google C++17 with a 150-column limit, `.editorconfig` LF/2-space defaults, `SPDX-License-Identifier` headers matching each directory's license, `#pragma once`, `PascalCase` types, `snake_case` functions/variables, `snake_case_` class members, `kCamelCase` constants, `g_` globals, and `noexcept` on core/HAL APIs).
- **Real-time hot-path discipline:** Avoid dynamic heap allocation (`new`, `malloc`, growing containers, dynamic string churn) and blocking delays inside input sampling, radio TX/RX, or HID reporting loops.
- **Concurrency & ISR/callback safety:** Radio, USB, and BLE callbacks often run in interrupt or separate RTOS task contexts. Keep them short and non-blocking; hand data to the main loop via explicit synchronization (queues, mutexes, atomics, or double-buffered snapshots).
- **Explicit binary layouts:** Use fixed-width integer types (`uint8_t`, `int16_t`, `uint32_t`), explicit endianness/packing, versioning, and `static_assert` size checks for wire packets, HID reports, and persisted config structs.
- **Defensive math & timing:**
  - Guard against degenerate calibration bounds (`min >= center`, `center >= max`, zero spans), deadzones `>= 1.0`, `NaN`/`Inf`, and signed integer asymmetry (`-32768` vs `+32767`).
  - Handle unsigned timer wraparound via subtraction (`(uint32_t)(now - prev) >= interval`).
- **Compiler hygiene:** Fix compiler warnings rather than suppressing them; minimize global mutable state.

---

## Verification & Quality Gates

1. **Native Host Unit Tests (for Pure Logic)**
   - Unit test code whenever possible. Changes to input shaping (calibration, deadzone rescaling, curves), failsafe timeouts, packet codecs, config schema/CRC validation, or any other host-testable logic must include native host unit tests covering nominal behavior and edge cases (boundaries, sign preservation, degenerate bounds, corrupt CRC, version mismatch, timeouts).
2. **Affected-Target Builds & Formatting**
   - Verify that formatting passes (`python tools/check_format.py`) and all affected environments compile and pass cleanly (`pio test -d firmware -e native` and `pio run -d firmware` / affected `-e <env>` targets) before finishing.
3. **Hardware-in-the-Loop (HIL) Honesty & Pre-PR Gate**
   - Never claim on-hardware behavior (ADC jitter/centering, wireless reliability/drop rates, USB/BLE HID smoothness or polling rate, power-cycle persistence) is verified based solely on compilation or host unit tests. Clearly list remaining hardware checks for the active target board and mode.
   - Code involving modifications only testable on hardware **must be verified on physical hardware before a PR can be opened**, unless the human explicitly specifies otherwise.

---

## Git, Issues & Workflow Conventions

- **Human-controlled workflow phases (HARD GATE):** Transitions between workflow phases are strictly human-controlled. AI agents **MUST STOP and ask explicit permission before committing, pushing, or opening a PR** — **after** the final edits and verification checks are complete. Never infer permission to commit, push, or open a PR from an earlier approval (e.g., "do the code change" or an earlier "you can open a PR" prior to additional edits).
- **Issue hierarchy:** Track work in GitHub Issues (`tandem-controls/tandem`) using native **Feature** issues as top-level parents, broken into PR-sized **Task** sub-issues only when ready to implement them (and **Bug** issues for defects).
- **Release milestones & Project tracking:**
  - Use native **GitHub Milestones** as the single source of truth for release/feature targeting; GitHub Projects v2 exposes Milestones natively for board/roadmap views (do not create redundant `release:*` labels). Pre-1.0 and `v1.0.0` use SemVer release milestones (`v0.1.0-alpha`, `v0.2.0-alpha`, `v0.3.0-beta`, `v1.0.0`), while post-1.0 work uses unversioned feature milestones (e.g., `Output Device Profiles`, `Node Graph & Dual-Stick Engine`) until release ordering is decided.
  - Assign Milestones to **Tasks** and **Bugs**, not to multi-release umbrella **Features** (`#2`, `#6`, `#7`, `#8`) or Features whose child Tasks already carry the Milestone (`#92`, `#98`, `#99`). For unsplit future **Features** (`#51`, `#64`, `#72`, `#73`), assign the Feature to its target Milestone as a roadmap placeholder until split into Tasks, then move the Milestone onto those Tasks.
  - Align SemVer release Milestone names 1-to-1 with Git tags and GitHub Releases; archive completed milestones (such as `v0.0.0-prototype`) as closed.
- **Assignment:** Assign active issues (tasks being worked on, and their parent feature when active) to `Bibi2424` when starting work on them.
- **Branching:** Do not work or commit directly on `main`; create a topic branch (e.g., `feat/<name>`, `fix/<name>`, `docs/<name>`, `chore/<name>`) for all new changes.
- **Commits:** Use Conventional Commits (`feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`) and reference relevant issue numbers (e.g., `(#9)`), matching existing repo history.
- **Pull Requests & closing issues:**
  - Open PRs against `main` for review and CI verification; do not merge PRs unless explicitly requested.
  - Use `Closes #<N>` for the specific **Task** or **Bug** issues completed by the PR.
  - Use `Part of #<N>` for ongoing umbrella **Feature** issues (such as DevOps `#8`) — only close a parent **Feature** when its full planned scope is actually complete.
- **Keep repo clean:** Never commit build outputs (`.pio/`, `build/`, `*.bin`, `*.elf`), IDE clutter, or secrets/credentials (`.env`, `*.key`, `*.pem`).
- **Sync docs with code:** Update `docs/`, protocol/schema specs, and this `AGENTS.md` whenever layouts, contracts, pinouts, or build commands change.
