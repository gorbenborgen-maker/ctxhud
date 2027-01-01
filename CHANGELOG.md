# Changelog

All notable changes to `ctxhud` are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Project author and maintainer: **gorbenborgen-maker**.

## [0.1.1] - 2027-01-01

UX & documentation polish release by **gorbenborgen-maker**.

### Added
- **Smart TUI IDLE session collapsing**: By default, `ctxhud` keeps all active (`RUNNING` / `WAITING_FOR_INPUT` / `LOOPING` / `ERROR`) sessions visible and shows the 8 most recent `IDLE` sessions with a compact summary row so `Local LLMs` and `Attention Radar` stay visible on one terminal screen.
- **New TUI filter flags**: `--active-only` (hide `IDLE` sessions) and `--all` (expand all `IDLE` sessions without collapsing).
- **Live HUD screenshot**: Added `docs/live-hud.png` to `README.md`.

### Fixed
- **Cross-platform regression tests**: Made symlink and hook shell regression checks Windows-safe (`WinError 1314` / `os.name == "nt"`) and Python 3.12+ recursion-limit safe.

## [0.1.0] - 2027-01-01

Initial production release of `ctxhud` (Stage 1 + Stage 2 + Stage 3 complete) by **gorbenborgen-maker**.

### Added
- **Data models (`ctxhud.models`)**: Typed dataclasses with `.to_dict()` serialization for `AgentKind`, `SessionStatus`, `TokenBreakdown`, `ContextAttribution`, `CacheHealth`, `LoopAlert`, `SessionSnapshot`, `LocalModelSnapshot`, `McpServerAudit`, and `HudSnapshot`.
- **SafeFileTailer (`ctxhud.tailer`)**: Cross-platform tailing using Win32 `CreateFileW` (`FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE`) on Windows and incremental `st_ino`/`st_size` byte-offset reads on POSIX. Supports incomplete-line buffering, truncation reset, UTF-8 BOM stripping, and malformed JSON tolerance.
- **Offline pricing catalog (`ctxhud.pricing`)**: Built-in context windows, compaction thresholds, and input/output/cache-read/cache-write-5m/cache-write-1h pricing for Claude 4/3.7/3.5, GPT-5/o3/o4/4.1/Codex, Gemini 2.5/3.0, DeepSeek, and Qwen.
- **Cloud agent adapters**:
  - Claude Code (`claude_code.py`): JSONL + subagents, `CLAUDE_CONFIG_DIR`, Windows AppData path, `message.id` dedupe, 5m vs 1h cache write separation, read-only `WAITING_FOR_INPUT` heuristic, optional `~/.ctxhud/hooks/` state override.
  - Codex CLI (`codex.py`): `event_msg/token_count` and Codex 0.154+ `token_usage_record` with `(session_id, response_id)` dedupe and non-double-counted `reasoning_output_tokens`.
  - Gemini CLI (`gemini_cli.py`): JSONL + legacy JSON, `$set`/`$patch`/`$rewindTo`, last-wins per message `id`, `tokens.cached` subtraction from `tokens.input`, `thoughts` counted as output.
  - OpenCode (`opencode.py`): Read-only SQLite (`mode=ro`, `PRAGMA query_only = ON`) with auto-detected legacy vs v2 schemas and synthetic compaction message filtering.
  - Cursor (`cursor.py`): JSONL transcripts via `SafeFileTailer` + read-only `store.db` (`meta` + `blobs`), skipping `state.vscdb` by default.
- **Local LLM adapter (`local_llm.py`)**: Strict loopback-only URL guard (`127.0.0.1`, `localhost`, `::1`), Ollama `/api/ps` (+ optional `nvidia-smi` VRAM/offload check), `llama.cpp` `/slots` + `/props`, and vLLM `/metrics` (both current and deprecated KV-cache metric names + prefix-cache hit delta).
- **Attention Radar, Loop Detector & Cache Doctor (`radar.py`)**: Consecutive/identical failing tool call detection, rapid repeat file read detection, 5m/1h TTL countdown, and actionable diagnoses (`TTL_EXPIRED`, `MODEL_SWITCH`, `INSTRUCTION_EDIT`, `SUBAGENT_PREFIX_SHIFT`, `COMPACTION_RESET`) with `prefixprobe` hints.
- **OS Notifications (`notify.py`)**: Non-blocking opt-in (`--notify`) alerts with per-session+event cooldown across Windows, macOS, and Linux using safe argv-list `subprocess.run`.
- **MCP Schema Audit (`mcp_audit.py`)**: Cross-agent MCP config scanner estimating schema token bloat and flagging >10k token bloat and >100-tool limits.
- **Context Flamegraph (`flamegraph.py`)**: Self-contained single-file interactive HTML+SVG+JS flamegraph (zero CDN, strict XSS escaping) and standalone `.svg` card export.
- **Live Demo (`demo.py`) & Rich TUI (`tui.py`)**: Dynamic 5-cloud + 2-local simulation, KPI header, inline context breakdown bar, Cache TTL bars, and automatic `--ascii` / BMP fallback for Windows `conhost.exe`.
- **Statusline (`statusline.py`)**: Fast single-line output (`CTX% | TTL | STATUS | $cost`) in ANSI and `--plain` modes.
- **Diff & CI Gate (`diff_ci.py`)**: Session-to-session comparison and budget enforcement (`max-ctx-pct`, `max-cost`, `max-cache-miss-ratio`, `max-mcp-bloat`, `max-loops`).
- **Hooks Manager (`hooks.py`)**: Safe dry-run-default installer/uninstaller for Claude Code hooks (`PermissionRequest`, `Notification`, `Stop`, `PreCompact`) with backup and JSON merge.
- **CLI (`cli.py`)**: Unified `argparse` entrypoint for all commands and flags.
- **CI/CD & Container**: GitHub Actions workflows for multi-OS/Python CI, PyPI Trusted Publishing (PEP 740), multi-arch GHCR container with SBOM, and non-root `Dockerfile`.
