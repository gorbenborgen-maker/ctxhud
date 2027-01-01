# Security Policy

## Local-First, Zero-Telemetry Guarantee

`ctxhud` is designed to operate strictly offline and read-only for agent data:

1. **No outbound network traffic**: `ctxhud` never phones home, reports analytics, or connects to external hosts.
2. **Loopback-only local LLM probes**: `ctxhud.adapters.local_llm.validate_loopback_url()` strictly rejects any endpoint whose host is not `127.0.0.1`, `localhost`, or `::1` by raising `ValueError`.
3. **Read-only database access**: SQLite stores (OpenCode, Cursor) are opened strictly with `mode=ro` URI flags and `PRAGMA query_only = ON`.
4. **Safe subprocess invocations**: OS notifications (`notify.py`) run `subprocess.run()` with explicit argument lists (`shell=False`) inside a timeout-bounded daemon thread (`timeout=5`), and optional `nvidia-smi` queries invoke `subprocess.run()` with `shell=False` and `timeout=1.5`.
5. **XSS-safe flamegraph export**: `flamegraph.py` applies strict `html.escape(..., quote=True)` to all session metadata, tool names, and diagnostic strings embedded in HTML and SVG outputs.
6. **Safe hook installation**: `ctxhud hooks` defaults to `--dry-run` and creates a timestamped backup before modifying any settings JSON file.

## Supported Versions

| Version | Supported |
| :--- | :--- |
| `0.1.x` | Yes |

## Reporting a Vulnerability

Please report security issues privately via GitHub Security Advisories or by contacting the maintainer (`gorbenborgen-maker`) through the repository's security channel before public disclosure. Include:
- Affected `ctxhud` version and OS/Python version
- Minimal reproduction steps
- Potential impact

We aim to acknowledge reports within 72 hours and ship a fix promptly.
