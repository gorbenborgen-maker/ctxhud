"""Cross-agent MCP configuration scanner and schema token bloat auditor."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from ctxhud.models import McpServerAudit

if sys.version_info >= (3, 11):
    import tomllib
else:
    try:
        import tomli as tomllib  # type: ignore[import-not-found,no-redef]
    except ImportError:
        tomllib = None  # type: ignore[assignment]

BLOAT_TOKEN_THRESHOLD = 10_000
TOOL_COUNT_THRESHOLD = 100
DEFAULT_TOKENS_PER_TOOL = 320
DEFAULT_BASE_SERVER_TOKENS = 1_200
MAX_MCP_CONFIG_BYTES = 5 * 1024 * 1024


def _safe_read_config(path: Path) -> str | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        if path.stat().st_size > MAX_MCP_CONFIG_BYTES:
            return None
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None


def _estimate_server_tokens(cfg: dict[str, Any]) -> tuple[int, int]:
    """Estimate (tool_count, schema_tokens) for one MCP server configuration."""
    tools = cfg.get("tools")
    if isinstance(tools, list) and tools:
        schema_chars = len(json.dumps(tools))
        return len(tools), max(len(tools) * 180, schema_chars // 4)
    if isinstance(tools, dict) and tools:
        schema_chars = len(json.dumps(tools))
        return len(tools), max(len(tools) * 180, schema_chars // 4)

    explicit_count = cfg.get("toolCount") if "toolCount" in cfg else cfg.get("tool_count")
    if isinstance(explicit_count, int) and not isinstance(explicit_count, bool) and explicit_count > 0:
        return explicit_count, explicit_count * DEFAULT_TOKENS_PER_TOOL

    raw_chars = len(json.dumps(cfg))
    est_tokens = max(DEFAULT_BASE_SERVER_TOKENS, raw_chars // 4)
    return 0, est_tokens


def _parse_json_mcp(path: Path, source_agent: str) -> list[McpServerAudit]:
    raw_text = _safe_read_config(path)
    if raw_text is None:
        return []
    try:
        data = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        return []
    if not isinstance(data, dict):
        return []

    servers = data.get("mcpServers") or data.get("mcp") or {}
    if not isinstance(servers, dict):
        return []

    audits: list[McpServerAudit] = []
    for name, cfg in servers.items():
        if not isinstance(cfg, dict):
            continue
        cmd = str(cfg.get("command") or cfg.get("url") or "")
        args = cfg.get("args")
        if isinstance(args, list) and args:
            cmd = f"{cmd} {' '.join(str(a) for a in args[:3])}".strip()
        tool_count, est_tokens = _estimate_server_tokens(cfg)
        warnings: list[str] = []
        bloat = est_tokens > BLOAT_TOKEN_THRESHOLD
        limit = tool_count > TOOL_COUNT_THRESHOLD
        if bloat:
            warnings.append(f"Schema bloat: ~{est_tokens:,} tokens (> {BLOAT_TOKEN_THRESHOLD:,})")
        if limit:
            warnings.append(f"Tool count limit: {tool_count} tools (> {TOOL_COUNT_THRESHOLD})")
        audits.append(
            McpServerAudit(
                source_agent=source_agent,
                config_path=str(path),
                server_name=str(name),
                command=cmd,
                tool_count=tool_count,
                estimated_schema_tokens=est_tokens,
                bloat_warning=bloat,
                tool_limit_warning=limit,
                warnings=warnings,
            )
        )
    return audits


def _parse_toml_mcp(path: Path, source_agent: str) -> list[McpServerAudit]:
    if tomllib is None:
        return []
    raw_text = _safe_read_config(path)
    if raw_text is None:
        return []
    try:
        data = tomllib.loads(raw_text)
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return []
    servers = data.get("mcp_servers") or data.get("mcpServers") or {}
    if not isinstance(servers, dict):
        return []

    audits: list[McpServerAudit] = []
    for name, cfg in servers.items():
        if not isinstance(cfg, dict):
            continue
        cmd = str(cfg.get("command") or cfg.get("url") or "")
        args = cfg.get("args")
        if isinstance(args, list) and args:
            cmd = f"{cmd} {' '.join(str(a) for a in args[:3])}".strip()
        tool_count, est_tokens = _estimate_server_tokens(cfg)
        warnings: list[str] = []
        bloat = est_tokens > BLOAT_TOKEN_THRESHOLD
        limit = tool_count > TOOL_COUNT_THRESHOLD
        if bloat:
            warnings.append(f"Schema bloat: ~{est_tokens:,} tokens (> {BLOAT_TOKEN_THRESHOLD:,})")
        if limit:
            warnings.append(f"Tool count limit: {tool_count} tools (> {TOOL_COUNT_THRESHOLD})")
        audits.append(
            McpServerAudit(
                source_agent=source_agent,
                config_path=str(path),
                server_name=str(name),
                command=cmd,
                tool_count=tool_count,
                estimated_schema_tokens=est_tokens,
                bloat_warning=bloat,
                tool_limit_warning=limit,
                warnings=warnings,
            )
        )
    return audits


def audit_mcp_configs(
    home_dir: Path | None = None,
    cwd: Path | None = None,
) -> list[McpServerAudit]:
    """Scan MCP configuration files across Claude Code, Codex, Gemini, Cursor, and OpenCode."""
    home = home_dir or Path.home()
    try:
        work = cwd or Path.cwd()
    except OSError:
        work = None

    json_targets: list[tuple[Path, str]] = [
        (home / ".claude.json", "claude_code"),
        (home / ".gemini" / "settings.json", "gemini_cli"),
        (home / ".cursor" / "mcp.json", "cursor"),
        (home / ".config" / "opencode" / "opencode.json", "opencode"),
        (home / ".local" / "share" / "opencode" / "mcp.json", "opencode"),
    ]
    if work is not None:
        json_targets.insert(1, (work / ".mcp.json", "claude_code"))
    toml_targets: list[tuple[Path, str]] = [
        (home / ".codex" / "config.toml", "codex"),
    ]

    audits: list[McpServerAudit] = []
    seen_paths: set[Path] = set()

    for path, agent in json_targets:
        try:
            is_valid = not path.is_symlink() and path.is_file()
        except OSError:
            continue
        if is_valid and path not in seen_paths:
            seen_paths.add(path)
            audits.extend(_parse_json_mcp(path, agent))

    for path, agent in toml_targets:
        try:
            is_valid = not path.is_symlink() and path.is_file()
        except OSError:
            continue
        if is_valid and path not in seen_paths:
            seen_paths.add(path)
            audits.extend(_parse_toml_mcp(path, agent))

    return audits
