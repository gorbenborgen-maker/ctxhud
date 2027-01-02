# ctxhud

> **`nvtop` + `htop` for your AI coding agents.**  
> Watch context window pressure, prompt-cache TTL countdowns, runaway tool loops, MCP schema bloat, and local LLM KV-cache / VRAM usage in one zero-telemetry terminal HUD.

```bash
uvx ctxhud --demo
```

[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.10–3.13](https://img.shields.io/badge/python-3.10%E2%80%933.13-3776ab.svg)](pyproject.toml)
[![Zero Telemetry](https://img.shields.io/badge/network-zero%20outbound-brightgreen.svg)](SECURITY.md)

Created and maintained by **[gorbenborgen-maker](https://github.com/gorbenborgen-maker)**.

![ctxhud live terminal HUD](docs/live-hud.png)

---

## Why `ctxhud`?

Modern AI coding agents fail quietly:
- You hit **auto-compaction** mid-refactor and lose critical architectural context.
- Your **prompt cache TTL (5m / 1h)** expires silently while you answer a Slack message, multiplying token spend by 10x.
- A subagent gets stuck in a **tool-call loop** burning tokens on identical failing commands.
- **MCP servers** quietly inject 18k+ tokens of tool schemas into every single turn before you type a word.
- A local **Ollama / llama.cpp / vLLM** model silently spills layers onto CPU RAM or fills KV-cache slots.

`ctxhud` surfaces all of it live, read-only, offline, and with **zero outbound network access**.

---

## Feature Matrix

| Capability | Details |
| :--- | :--- |
| **Cloud Agents (5)** | Claude Code (incl. subagents & Windows AppData), Codex CLI (`token_count` + `token_usage_record`), Gemini CLI (`$set`/`$patch`/`$rewindTo`), OpenCode (SQLite RO, legacy + v2 schemas), Cursor (JSONL transcripts + `store.db` RO) |
| **Local LLMs (3)** | Ollama (`/api/ps` + optional `nvidia-smi` VRAM/offload check), `llama.cpp` (`/slots` + `/props`), vLLM (`/metrics` KV-cache & prefix-cache hit delta). Strictly loopback-only (`127.0.0.1`, `localhost`, `::1`). |
| **Context Attribution** | Per-session breakdown: System/Instructions, MCP Schemas, Tool Outputs, Conversation, Reasoning, Cache Reuse |
| **Attention Radar** | Live `WAITING_FOR_INPUT` heuristic + optional Claude Code hook state override, runaway **Loop Detector** (3+ identical/failing calls or rapid repeat reads) |
| **Cache TTL & Doctor** | Live 5m/1h prompt-cache countdown + root-cause diagnosis: `TTL_EXPIRED`, `MODEL_SWITCH`, `INSTRUCTION_EDIT`, `SUBAGENT_PREFIX_SHIFT`, `COMPACTION_RESET` |
| **MCP Schema Audit** | Scans Claude Code, Codex, Gemini, Cursor, and OpenCode configs; flags >10k token bloat and >100-tool limits |
| **Context Flamegraph** | Self-contained 1-file interactive HTML+SVG+JS flamegraph (zero CDN, strict XSS escaping) + standalone `.svg` card |
| **CI Budget Gate** | `ctxhud diff <a> <b>` & `ctxhud ci` enforcing max context %, cost, cache-miss ratio, MCP bloat, and loop counts |
| **Statusline** | Ultra-fast (`<50ms`) single-line prompt output: `CTX% \| TTL \| STATUS \| $cost` (ANSI or `--plain`) |
| **OS Notifications** | Opt-in (`--notify`) non-blocking alerts on Windows (WinRT/balloon), macOS (`osascript`), and Linux (`notify-send`) |
| **Windows Safe Tailer** | Uses Win32 `CreateFileW` with `FILE_SHARE_READ \| FILE_SHARE_WRITE \| FILE_SHARE_DELETE` so active `.jsonl` logs never trigger `EBUSY` |

---

## Quickstart & Installation

### Instant demo (no install)
```bash
uvx ctxhud --demo
```

### macOS / Linux
```bash
# With uv (recommended)
uv tool install ctxhud

# With pip
pip install ctxhud
```

### Windows 11 (PowerShell)
```powershell
# With uv (recommended)
uv tool install ctxhud

# With pip
py -m pip install ctxhud

# If running in legacy conhost.exe, force ASCII-safe bars:
ctxhud --ascii
```

### Optional system metrics extra
```bash
pip install "ctxhud[system]"
```

---

## How `ctxhud` Compares

| Tool | Multi-Agent (5+) | Local LLM KV/VRAM | Live Cache TTL + Doctor | Loop Detector | Zero-CDN Flamegraph | Windows Share-Safe Tailer |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **`ctxhud`** | **Yes** | **Yes** | **Yes** | **Yes** | **Yes** | **Yes** |
| Single-agent status bars | No | No | Partial | No | No | No |
| Cloud telemetry dashboards | Partial | No | No | No | No | No (sends data out) |
| Generic `htop` / `nvtop` | No | VRAM only | No | No | No | N/A |

---

## CLI Reference

```text
ctxhud                              # Live Rich HUD (cloud agents + local LLMs)
ctxhud --demo                       # Live simulated dashboard (5 cloud + 2 local)
ctxhud --once                       # Render a single snapshot and exit
ctxhud --active-only                # Hide IDLE sessions in TUI output
ctxhud --all                        # Show all IDLE sessions without collapsing
ctxhud --once --json                # Emit structured JSON snapshot
ctxhud --ascii                      # ASCII/BMP fallback for legacy Windows conhost.exe
ctxhud --notify                     # Enable opt-in OS notifications for alerts
ctxhud --interval 1.5               # Refresh interval in seconds
ctxhud --no-local                   # Skip loopback Ollama / llama.cpp / vLLM probes

ctxhud statusline                   # Fast single-line status (ANSI)
ctxhud statusline --plain           # Plain text statusline (tmux / starship / prompt)
ctxhud mcp-audit                    # Scan MCP configs for schema token bloat & tool limits
ctxhud flamegraph -o report.html    # Export interactive 1-file HTML context flamegraph
ctxhud flamegraph -o card.svg --format svg  # Export shareable SVG card
ctxhud diff <session_a> <session_b> # Compare two sessions (tokens, cost, cache, loops)
ctxhud ci --max-ctx-pct 85          # Enforce CI/session budgets (exit 0 pass / 1 fail)
ctxhud hooks                        # Dry-run Claude Code hook config for ~/.ctxhud/hooks/
ctxhud hooks --apply                # Safely merge hooks into ~/.claude/settings.json (with backup)
ctxhud hooks --uninstall            # Remove ctxhud-managed hooks cleanly
```

## Part of the Local-First AI Agent Stack

Built and maintained by **[gorbenborgen-maker](https://github.com/gorbenborgen-maker)** — all 7 tools are **Apache-2.0**, offline-first, zero-telemetry, and verified together in a single Python 3.10–3.13 environment with **zero dependency conflicts**.

<p align="center">
  <a href="https://github.com/gorbenborgen-maker">
    <img src="https://raw.githubusercontent.com/gorbenborgen-maker/gorbenborgen-maker/main/stack-architecture.svg" alt="Local-First AI Agent Stack Architecture" width="100%">
  </a>
</p>

### Why connect `ctxhud` with the rest of the stack?

- **Cache Doctor → `prefixbrace` deep-dive:** When `ctxhud` flags `SUBAGENT_PREFIX_SHIFT`, `INSTRUCTION_EDIT`, or `MODEL_SWITCH`, hand the trace to `prefixbrace` to diff exact prompt-prefix byte/token boundaries and locate the exact line that caused a cold recompute.
- **MCP bloat audit → `CallBrace` + `mcpbrace` hardening:** When `ctxhud mcp-audit` surfaces oversized MCP tool schemas eating your context window, trim them dynamically through `CallBrace` (`:8787`) and sandbox the underlying MCP server with `mcpbrace`.
- **Live local GPU/VRAM companion:** Keep `ctxhud` open in a split pane while running `converse-local` (`:8788`) agent workflows or `quantbrace` GGUF quantization benchmarks against Ollama/llama.cpp/vLLM.

```bash
# Install the entire stack in one clean venv (zero dependency conflicts)
pip install callbrace converse-local prefixbrace ctxhud sigdiff mcpbrace quantbrace

# 1. Watch live context saturation, KV-cache health & local Ollama VRAM
ctxhud

# 2. Spot bloated MCP schemas, then sandbox the server with mcpbrace
ctxhud mcp-audit
mcpbrace run --config mcpbrace.toml -- npx -y @modelcontextprotocol/server-filesystem ./workspace
```

| Project | Latest | Port / Mode | Role in the Stack |
| :--- | :---: | :---: | :--- |
| **[CallBrace](https://github.com/gorbenborgen-maker/callbrace)** | `v2.4.8` | `:8787` | OpenAI/Anthropic/Responses tool-call repair proxy, MCP schema diet & loop guard |
| **[converse-local](https://github.com/gorbenborgen-maker/converse-local)** | `v0.3.6` | `:8788` | Local AWS Bedrock Converse / ConverseStream emulator, guardrails & VCR cassettes |
| **[prefixbrace](https://github.com/gorbenborgen-maker/prefixbrace)** | `v0.3.0` | `:8790 / CLI` | Runtime & CI prompt/KV-cache drift auditor (`PP001`–`PP012`, SARIF/JUnit) |
| **[ctxhud](https://github.com/gorbenborgen-maker/ctxhud)** *(this repo)* | `v0.1.1` | `TUI / CLI` | Live terminal HUD, cache doctor, MCP bloat audit & HTML/SVG flamegraph |
| **[mcpbrace](https://github.com/gorbenborgen-maker/mcpbrace)** | `v1.0.0` | `stdio / CLI` | Zero-dependency sandbox, schema lockfile & policy firewall for local MCP servers |
| **[quantbrace](https://github.com/gorbenborgen-maker/quantbrace)** | `v1.0.0` | `CLI / CI` | Zero-dependency GGUF inspector & quantization-drift CI gate (JSON/tool/KL) |
| **[sigdiff](https://github.com/gorbenborgen-maker/sigdiff)** | `v1.0.0` | `CLI / CI` | Zero-dependency statistical CI regression gate (Wilson CI, McNemar, Bootstrap, SPRT) |

## Attribution & License

- Author: **gorbenborgen-maker**
- License: **Apache License 2.0** — see [LICENSE](LICENSE) and [NOTICE](NOTICE).
- Security & privacy posture: see [SECURITY.md](SECURITY.md).
- Contributions: see [CONTRIBUTING.md](CONTRIBUTING.md).
