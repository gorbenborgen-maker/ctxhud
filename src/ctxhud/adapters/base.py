"""Shared base helpers for agent adapters: attribution, timestamps, cost."""

from __future__ import annotations

import json
import math
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ctxhud.models import ContextAttribution, TokenBreakdown

_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ANSI_DCS_APC_RE = re.compile(r"\x1b[PX^_][^\x07\x1b]*(?:\x07|\x1b\\)")
_ANSI_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ANSI_SINGLE_RE = re.compile(r"\x1b[@-Z\\-_]")
_CTRL_WS_RE = re.compile(r"[\r\n\t]+")
_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def sanitize_terminal_text(value: Any) -> str:
    """Strip ANSI escape sequences (CSI/OSC/DCS/APC/ST) and C0/C1 control characters."""
    text = "" if value is None else str(value)
    text = _ANSI_OSC_RE.sub("", text)
    text = _ANSI_DCS_APC_RE.sub("", text)
    text = _ANSI_CSI_RE.sub("", text)
    text = _ANSI_SINGLE_RE.sub("", text)
    text = _CTRL_WS_RE.sub(" ", text)
    text = _CTRL_CHARS_RE.sub("", text)
    return text


def safe_int(val: Any) -> int:
    """Convert numeric-like input to a non-negative finite int, rejecting booleans."""
    if val is None or isinstance(val, bool):
        return 0
    try:
        fval = float(val)
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(fval):
        return 0
    try:
        return max(0, int(fval))
    except (TypeError, ValueError, OverflowError):
        return 0


def bound_tool_events(events: list[dict[str, Any]], max_items: int = 200) -> list[dict[str, Any]]:
    """Keep only the most recent ``max_items`` tool events."""
    if len(events) <= max_items:
        return events
    return events[-max_items:]


def bound_models_seen(models: list[str], max_items: int = 16) -> list[str]:
    """Keep at most ``max_items`` unique model names, preserving first and last."""
    unique: list[str] = []
    seen: set[str] = set()
    for m in models:
        if m not in seen:
            seen.add(m)
            unique.append(m)
    if len(unique) <= max_items:
        return unique
    if max_items <= 1:
        return unique[-1:]
    head = unique[: max_items - 1]
    if unique[-1] not in head:
        return head + [unique[-1]]
    return unique[:max_items]


def estimate_text_tokens(text: str | None) -> int:
    """Fast offline token estimator (~4 chars/token)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def parse_timestamp(value: Any, fallback: float = 0.0) -> float:
    """Parse ISO-8601 strings or numeric epoch timestamps to float seconds."""
    if value is None or isinstance(value, bool):
        return fallback
    if isinstance(value, (int, float)):
        try:
            ts = float(value)
        except (TypeError, ValueError, OverflowError):
            return fallback
        if not math.isfinite(ts):
            return fallback
        # Convert milliseconds to seconds when value looks like epoch ms.
        if ts > 1_000_000_000_000:
            return ts / 1000.0
        return ts
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return fallback
        try:
            num = float(raw)
            if not math.isfinite(num):
                return fallback
            if num > 1_000_000_000_000:
                return num / 1000.0
            return num
        except (ValueError, OverflowError):
            pass
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            ts = dt.timestamp()
            return ts if math.isfinite(ts) else fallback
        except (ValueError, OverflowError, OSError):
            return fallback
    return fallback


def estimate_attribution(
    tokens: TokenBreakdown,
    *,
    system_chars: int = 0,
    mcp_chars: int = 0,
    tool_output_chars: int = 0,
    conversation_chars: int = 0,
) -> ContextAttribution:
    """Estimate ContextAttribution buckets reconciled with total context tokens."""
    est_sys = system_chars // 4 if system_chars > 0 else 0
    est_mcp = mcp_chars // 4 if mcp_chars > 0 else 0
    est_tools = tool_output_chars // 4 if tool_output_chars > 0 else 0
    est_conv = conversation_chars // 4 if conversation_chars > 0 else 0
    reasoning = tokens.reasoning_tokens
    cache_reuse = tokens.cache_read_tokens

    total_effective = max(tokens.total_input_effective, est_sys + est_mcp + est_tools + est_conv)
    if est_sys == 0 and est_mcp == 0 and est_tools == 0 and est_conv == 0 and total_effective > 0:
        est_sys = int(total_effective * 0.14)
        est_mcp = int(total_effective * 0.12)
        est_tools = int(total_effective * 0.36)
        est_conv = max(0, total_effective - est_sys - est_mcp - est_tools)

    return ContextAttribution(
        system_instructions=est_sys,
        mcp_schemas=est_mcp,
        tool_outputs=est_tools,
        conversation=est_conv,
        reasoning=reasoning,
        cache_reuse=cache_reuse,
    )


def open_sqlite_readonly(db_path: Path, timeout: float = 0.2) -> sqlite3.Connection:
    """Open a SQLite database strictly read-only with ``PRAGMA query_only = ON``."""
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=timeout)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA busy_timeout = 200")
    return conn


def safe_json_loads(raw: Any) -> Any:
    """Parse a JSON string safely, returning None on invalid input."""
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, RecursionError, TypeError, ValueError):
        return None
