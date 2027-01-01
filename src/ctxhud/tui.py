"""Rich live HUD renderer with ASCII/BMP fallback for legacy Windows conhost.exe."""

from __future__ import annotations

import os
import sys

from rich import box
from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ctxhud.adapters.base import sanitize_terminal_text
from ctxhud.models import HudSnapshot, SessionStatus


def should_use_ascii(force_ascii: bool = False) -> bool:
    """Detect whether ASCII/BMP fallback should be enabled."""
    if force_ascii:
        return True
    if sys.platform != "win32":
        return False
    # Modern Windows Terminal / VS Code / ConEmu support full Unicode box drawing.
    return not (os.environ.get("WT_SESSION") or os.environ.get("TERM_PROGRAM"))


def _bar(pct: float, width: int = 12, ascii_mode: bool = False) -> str:
    clamped = max(0.0, min(100.0, pct))
    filled = int(round((clamped / 100.0) * width))
    empty = max(0, width - filled)
    if ascii_mode:
        return "[" + ("#" * filled) + ("-" * empty) + "]"
    return ("█" * filled) + ("░" * empty)


def _fmt_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def _fmt_ttl(seconds: int, tier: str) -> str:
    if seconds <= 0:
        return f"EXP({tier})"
    m, s = divmod(seconds, 60)
    return f"{m}m{s:02d}s({tier})"


def _status_style(status: SessionStatus) -> str:
    if status == SessionStatus.WAITING_FOR_INPUT:
        return "bold yellow"
    if status == SessionStatus.LOOPING:
        return "bold red"
    if status == SessionStatus.RUNNING:
        return "bold green"
    if status == SessionStatus.ERROR:
        return "bold magenta"
    return "dim"


_COMPACT_AGENT_LABELS = {
    "claude_code": "claude",
    "gemini_cli": "gemini",
    "opencode": "opencd",
    "codex": "codex",
    "cursor": "cursor",
}

_COMPACT_STATUS_LABELS = {
    SessionStatus.WAITING_FOR_INPUT: "WAIT",
    SessionStatus.LOOPING: "LOOP",
    SessionStatus.RUNNING: "RUN",
    SessionStatus.IDLE: "IDLE",
    SessionStatus.ERROR: "ERR",
}


def _attribution_bar(snapshot: HudSnapshot, ascii_mode: bool = False, width: int = 36) -> Text:
    total_sys = sum(s.attribution.system_instructions for s in snapshot.sessions)
    total_mcp = sum(s.attribution.mcp_schemas for s in snapshot.sessions)
    total_tools = sum(s.attribution.tool_outputs for s in snapshot.sessions)
    total_conv = sum(s.attribution.conversation for s in snapshot.sessions)
    total_reason = sum(s.attribution.reasoning for s in snapshot.sessions)
    total = total_sys + total_mcp + total_tools + total_conv + total_reason

    txt = Text("Context Mix: ", style="bold")
    if total <= 0:
        txt.append("no active context tokens", style="dim")
        return txt

    char = "#" if ascii_mode else "█"
    buckets = [
        ("SYS", total_sys, "blue"),
        ("MCP", total_mcp, "yellow"),
        ("TOOL", total_tools, "red"),
        ("CONV", total_conv, "green"),
        ("RSN", total_reason, "magenta"),
    ]
    for _lbl, val, color in buckets:
        seg = max(1, int(round((val / total) * width))) if val > 0 else 0
        if seg > 0:
            txt.append(char * seg, style=color)
    txt.append("  ")
    for lbl, val, color in buckets:
        pct = (val / total) * 100.0
        txt.append(f"{lbl}:{pct:.0f}% ", style=color)
    return txt


def build_hud_renderable(
    snapshot: HudSnapshot,
    ascii_mode: bool = False,
    width: int | None = None,
    *,
    show_all: bool = False,
    active_only: bool = False,
    max_idle_rows: int = 8,
) -> Group:
    """Build the full Rich renderable for a HudSnapshot."""
    tbl_box = box.ASCII if ascii_mode else box.SIMPLE_HEAVY
    panel_box = box.ASCII if ascii_mode else box.ROUNDED
    compact = width is not None and width < 100

    # KPI Header
    mode_tag = "DEMO" if snapshot.demo_mode else "LIVE"
    header = Text()
    header.append(f" ctxhud v{snapshot.version} ", style="bold cyan")
    header.append(f"[{mode_tag}]  ", style="bold yellow" if snapshot.demo_mode else "bold green")
    header.append(f"Sessions: {len(snapshot.sessions)}  ")
    header.append(f"Local LLMs: {len(snapshot.local_models)}  ")
    header.append(
        f"Waiting: {snapshot.waiting_count}  ",
        style="bold yellow" if snapshot.waiting_count else "",
    )
    header.append(
        f"Looping: {snapshot.looping_count}  ",
        style="bold red" if snapshot.looping_count else "",
    )
    header.append(f"Cost: ${snapshot.total_cost_usd:.4f}  ", style="bold green")
    header.append(f"MCP Bloat: {_fmt_tokens(snapshot.total_mcp_bloat_tokens)}", style="yellow")
    header_panel = Panel(header, box=panel_box, border_style="cyan")

    # Cloud Agents Table
    cloud_table = Table(
        title="Cloud Coding Agents",
        box=tbl_box,
        expand=True,
        show_header=True,
        header_style="bold",
        padding=(0, 1) if not compact else (0, 0),
    )
    if compact:
        cloud_table.add_column("AGENT", no_wrap=True)
        cloud_table.add_column("PROJECT", overflow="fold")
        cloud_table.add_column("CTX%", no_wrap=True)
        cloud_table.add_column("TTL", no_wrap=True)
        cloud_table.add_column("HIT%", justify="right", no_wrap=True)
        cloud_table.add_column("COST", justify="right", no_wrap=True)
        cloud_table.add_column("STAT", no_wrap=True)
    else:
        cloud_table.add_column("AGENT", no_wrap=True)
        cloud_table.add_column("PROJECT / MODEL", overflow="fold")
        cloud_table.add_column("CTX%", no_wrap=True)
        cloud_table.add_column("TO COMPACT", justify="right", no_wrap=True)
        cloud_table.add_column("CACHE TTL", no_wrap=True)
        cloud_table.add_column("HIT%", justify="right", no_wrap=True)
        cloud_table.add_column("COST", justify="right", no_wrap=True)
        cloud_table.add_column("STATUS", no_wrap=True)

    active_sessions = [s for s in snapshot.sessions if s.status != SessionStatus.IDLE]
    idle_sessions = sorted(
        [s for s in snapshot.sessions if s.status == SessionStatus.IDLE],
        key=lambda s: s.last_activity_ts,
        reverse=True,
    )
    hidden_idle = 0
    if active_only:
        visible_sessions = active_sessions
        hidden_idle = len(idle_sessions)
    elif not show_all and max_idle_rows >= 0 and len(idle_sessions) > max_idle_rows:
        visible_sessions = active_sessions + idle_sessions[:max_idle_rows]
        hidden_idle = len(idle_sessions) - max_idle_rows
    else:
        visible_sessions = active_sessions + idle_sessions

    for s in visible_sessions:
        bar_col = "red" if s.context_pct >= 85 else ("yellow" if s.context_pct >= 65 else "cyan")
        safe_project = sanitize_terminal_text(s.project)
        safe_model = sanitize_terminal_text(s.model)
        if compact:
            ctx_cell: str | Text = Text.assemble((_bar(s.context_pct, 5, ascii_mode), bar_col), f"{s.context_pct:3.0f}%")
            ttl_raw = "EXP" if s.cache_health.is_expired else f"{s.cache_health.remaining_seconds // 60}m{s.cache_health.remaining_seconds % 60:02d}s"
            ttl_cell = Text(ttl_raw, style="red" if s.cache_health.is_expired else "")
            base_lbl = _COMPACT_AGENT_LABELS.get(s.agent.value, s.agent.value[:6])
            agent_lbl = sanitize_terminal_text(base_lbl + ("*" if s.is_subagent else ""))
            stat_txt = Text(_COMPACT_STATUS_LABELS.get(s.status, s.status.value[:4]), style=_status_style(s.status))
            cloud_table.add_row(
                Text(agent_lbl),
                Text(safe_project),
                ctx_cell,
                ttl_cell,
                f"{s.cache_health.hit_ratio * 100:.0f}%",
                f"${s.estimated_cost_usd:.2f}",
                stat_txt,
            )
        else:
            ctx_cell = Text.assemble((_bar(s.context_pct, 10, ascii_mode), bar_col), f" {s.context_pct:4.1f}%")
            ttl_raw = _fmt_ttl(s.cache_health.remaining_seconds, sanitize_terminal_text(s.cache_health.ttl_tier))
            ttl_cell = Text(ttl_raw, style="red" if s.cache_health.is_expired else "")
            agent_lbl = sanitize_terminal_text(f"{s.agent.value}" + ("*" if s.is_subagent else ""))
            cloud_table.add_row(
                Text(agent_lbl),
                Text(f"{safe_project} ({safe_model})"),
                ctx_cell,
                _fmt_tokens(s.tokens_to_compact),
                ttl_cell,
                f"{s.cache_health.hit_ratio * 100:.0f}%",
                f"${s.estimated_cost_usd:.3f}",
                Text(s.status.value, style=_status_style(s.status)),
            )

    if hidden_idle > 0:
        label = "IDLE hidden" if active_only else "older IDLE"
        note_txt = Text(
            f"(+{hidden_idle} {label}; --all)",
            style="dim",
        )
        if compact:
            cloud_table.add_row(Text("...", style="dim"), note_txt, "-", "-", "-", "-", Text("IDLE", style="dim"))
        else:
            cloud_table.add_row(Text("...", style="dim"), note_txt, "-", "-", "-", "-", "-", Text("IDLE", style="dim"))

    if not visible_sessions and hidden_idle == 0:
        if compact:
            cloud_table.add_row("-", "No active sessions", "-", "-", "-", "-", "IDLE")
        else:
            cloud_table.add_row("-", "No active agent sessions discovered", "-", "-", "-", "-", "-", "IDLE")

    # Inline Attribution Bar
    attr_panel = Panel(
        _attribution_bar(snapshot, ascii_mode=ascii_mode, width=18 if compact else 36),
        box=panel_box,
        border_style="blue",
    )

    # Local LLMs Table
    local_table = Table(
        title="Local LLMs (Loopback Only)",
        box=tbl_box,
        expand=True,
        show_header=True,
        header_style="bold",
        padding=(0, 1) if not compact else (0, 0),
    )
    if compact:
        local_table.add_column("BACK", no_wrap=True)
        local_table.add_column("MODEL", overflow="fold")
        local_table.add_column("VRAM", no_wrap=True)
        local_table.add_column("KV%", no_wrap=True)
        local_table.add_column("HIT%", justify="right", no_wrap=True)
        local_table.add_column("SLOT", justify="right", no_wrap=True)
        local_table.add_column("NOTE", overflow="fold")
    else:
        local_table.add_column("BACKEND", no_wrap=True)
        local_table.add_column("MODEL", overflow="fold")
        local_table.add_column("VRAM", no_wrap=True)
        local_table.add_column("KV-CACHE", no_wrap=True)
        local_table.add_column("PREFIX HIT", justify="right", no_wrap=True)
        local_table.add_column("SLOTS", justify="right", no_wrap=True)
        local_table.add_column("NOTE", overflow="fold")

    for m in snapshot.local_models:
        if compact:
            vram_cell = f"{m.vram_used_mb / 1024:.1f}/{m.vram_total_mb / 1024:.0f}G" if m.vram_total_mb > 0 else "n/a"
            kv_cell = f"{m.kv_cache_pct:.0f}%"
        else:
            vram_cell = f"{_bar(m.vram_pct, 8, ascii_mode)} {m.vram_used_mb:.0f}/{m.vram_total_mb:.0f}MB" if m.vram_total_mb > 0 else "n/a"
            kv_cell = f"{_bar(m.kv_cache_pct, 8, ascii_mode)} {m.kv_cache_pct:.1f}%"
        ph_cell = f"{m.prefix_cache_hit_ratio * 100:.0f}%" if m.prefix_cache_hit_ratio is not None else "-"
        slots_cell = f"{m.active_slots}/{m.total_slots}" if m.total_slots > 0 else "-"
        safe_backend = sanitize_terminal_text(m.backend)
        safe_lmodel = sanitize_terminal_text(m.model)
        safe_warning = sanitize_terminal_text(m.warning) if m.warning else ""
        note = Text(safe_warning or "OK", style="yellow" if m.warning else "green")
        local_table.add_row(Text(safe_backend), Text(safe_lmodel), vram_cell, kv_cell, ph_cell, slots_cell, note)

    if not snapshot.local_models:
        local_table.add_row("-", "No loopback Ollama / llama.cpp / vLLM servers active", "-", "-", "-", "-", "-")

    # Attention Radar & Cache Doctor Panel
    radar_lines: list[Text] = []
    for alert in snapshot.radar_alerts:
        t = Text()
        t.append(f"[{sanitize_terminal_text(alert.severity)}] ", style="bold red" if alert.severity == "CRITICAL" else "bold yellow")
        t.append(f"{sanitize_terminal_text(alert.session_id)}: {sanitize_terminal_text(alert.message)}")
        radar_lines.append(t)

    for s in snapshot.sessions:
        if s.cache_health.diagnosis:
            t = Text()
            t.append(f"[CACHE {sanitize_terminal_text(s.cache_health.diagnosis)}] ", style="bold yellow")
            t.append(f"{sanitize_terminal_text(s.session_id)}: {sanitize_terminal_text(s.cache_health.hint or '')}")
            radar_lines.append(t)

    for m in snapshot.mcp_audits:
        if m.warnings:
            t = Text()
            t.append("[MCP] ", style="bold magenta")
            safe_warnings = "; ".join(sanitize_terminal_text(w) for w in m.warnings)
            t.append(f"{sanitize_terminal_text(m.server_name)} ({sanitize_terminal_text(m.source_agent)}): {safe_warnings}")
            radar_lines.append(t)

    max_radar_lines = 6
    if len(radar_lines) > max_radar_lines:
        hidden = len(radar_lines) - max_radar_lines
        radar_lines = radar_lines[:max_radar_lines]
        radar_lines.append(Text(f"(+{hidden} more alerts)", style="dim"))

    if not radar_lines:
        dash = "-" if ascii_mode else "—"
        radar_lines.append(Text(f"All clear {dash} no loops, cache anomalies, or MCP bloat alerts.", style="green"))

    radar_panel = Panel(
        Group(*radar_lines),
        title="Attention Radar & Cache Doctor",
        box=panel_box,
        border_style="yellow" if snapshot.radar_alerts else "green",
    )

    return Group(header_panel, cloud_table, attr_panel, local_table, radar_panel)


def render_once(
    snapshot: HudSnapshot,
    force_ascii: bool = False,
    console: Console | None = None,
    *,
    show_all: bool = False,
    active_only: bool = False,
) -> None:
    """Render a single snapshot to the terminal."""
    ascii_mode = should_use_ascii(force_ascii=force_ascii)
    con = console or Console(safe_box=ascii_mode)
    con.print(
        build_hud_renderable(
            snapshot,
            ascii_mode=ascii_mode,
            width=con.width,
            show_all=show_all,
            active_only=active_only,
        )
    )
