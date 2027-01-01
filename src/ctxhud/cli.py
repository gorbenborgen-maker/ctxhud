"""Unified CLI entrypoint for `ctxhud`."""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.live import Live

from ctxhud import __version__
from ctxhud.adapters import (
    ClaudeCodeAdapter,
    CodexAdapter,
    CursorAdapter,
    GeminiCliAdapter,
    LocalLlmAdapter,
    OpenCodeAdapter,
)
from ctxhud.adapters.base import sanitize_terminal_text
from ctxhud.demo import build_demo_snapshot
from ctxhud.diff_ci import (
    CiBudgets,
    diff_sessions,
    evaluate_ci_budgets,
    find_session,
    format_diff_table,
)
from ctxhud.flamegraph import write_flamegraph
from ctxhud.hooks import apply_hooks, uninstall_hooks
from ctxhud.mcp_audit import audit_mcp_configs
from ctxhud.models import HudSnapshot, SessionStatus
from ctxhud.notify import Notifier
from ctxhud.radar import enrich_sessions_with_radar
from ctxhud.statusline import render_statusline
from ctxhud.tui import build_hud_renderable, render_once, should_use_ascii


def _default_cloud_adapters() -> list[Any]:
    return [
        ClaudeCodeAdapter(),
        CodexAdapter(),
        GeminiCliAdapter(),
        OpenCodeAdapter(),
        CursorAdapter(),
    ]


def collect_snapshot(
    *,
    demo: bool = False,
    tick: int = 0,
    include_local: bool = True,
    include_mcp: bool = True,
    local_adapter: LocalLlmAdapter | None = None,
    cloud_adapters: list[Any] | None = None,
    now: float | None = None,
) -> HudSnapshot:
    """Collect a full HudSnapshot either from live local sources or demo simulation."""
    if demo:
        return build_demo_snapshot(tick=tick, now=now)

    now_ts = time.time() if now is None else now
    adapters = cloud_adapters if cloud_adapters is not None else _default_cloud_adapters()
    sessions = []
    for adapter in adapters:
        sessions.extend(adapter.scan(now=now_ts))

    radar_alerts = enrich_sessions_with_radar(sessions, now=now_ts)
    local_models = (local_adapter or LocalLlmAdapter()).scan() if include_local else []
    mcp_audits = audit_mcp_configs() if include_mcp else []

    return HudSnapshot(
        generated_at=now_ts,
        sessions=sessions,
        local_models=local_models,
        mcp_audits=mcp_audits,
        radar_alerts=radar_alerts,
        demo_mode=False,
        version=__version__,
    )


def _dispatch_notifications(snapshot: HudSnapshot, notifier: Notifier) -> None:
    if not notifier.enabled:
        return
    for s in snapshot.sessions:
        if s.status == SessionStatus.WAITING_FOR_INPUT:
            notifier.notify(
                s.session_id,
                "WAITING_FOR_INPUT",
                "ctxhud: Agent waiting",
                f"{s.agent.value} ({s.project}) needs input",
            )
        elif s.status == SessionStatus.LOOPING:
            notifier.notify(
                s.session_id,
                "LOOPING",
                "ctxhud: Loop detected",
                s.status_reason or f"{s.agent.value} ({s.project}) is looping",
            )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ctxhud",
        description="Local-first terminal HUD for AI coding agents.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--demo", action="store_true", help="Run live simulated dashboard (5 cloud + 2 local).")
    parser.add_argument("--once", action="store_true", help="Render a single snapshot and exit.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output instead of Rich TUI.")
    parser.add_argument("--ascii", action="store_true", help="Use ASCII/BMP box and bar glyphs.")
    parser.add_argument("--notify", action="store_true", help="Enable opt-in OS notifications.")
    parser.add_argument("--interval", type=float, default=1.5, help="Refresh interval in seconds (default: 1.5).")
    parser.add_argument("--no-local", action="store_true", help="Skip loopback local LLM probes.")
    view_grp = parser.add_mutually_exclusive_group()
    view_grp.add_argument("--active-only", action="store_true", help="Hide IDLE sessions in TUI output.")
    view_grp.add_argument("--all", dest="show_all", action="store_true", help="Show all IDLE sessions without collapsing.")

    sub = parser.add_subparsers(dest="command")

    p_fg = sub.add_parser("flamegraph", help="Export self-contained HTML or SVG context flamegraph.")
    p_fg.add_argument("-o", "--output", default="ctxhud-flamegraph.html", help="Output file path.")
    p_fg.add_argument("--format", choices=["html", "svg"], default="html", help="Output format (html or svg).")
    p_fg.add_argument("--demo", action="store_true", help="Use simulated demo snapshot.")
    p_fg.add_argument("--no-local", action="store_true", help="Skip local LLM probes.")

    p_mcp = sub.add_parser("mcp-audit", help="Scan MCP configs for schema token bloat and tool limits.")
    p_mcp.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_sl = sub.add_parser("statusline", help="Render ultra-fast single-line status.")
    p_sl.add_argument("--plain", action="store_true", help="Disable ANSI color codes.")
    p_sl.add_argument("--demo", action="store_true", help="Use simulated demo snapshot.")
    p_sl.add_argument("--no-local", action="store_true", help="Skip local LLM probes.")

    p_diff = sub.add_parser("diff", help="Compare two sessions.")
    p_diff.add_argument("session_a", help="First session ID, prefix, or project name.")
    p_diff.add_argument("session_b", help="Second session ID, prefix, or project name.")
    p_diff.add_argument("--demo", action="store_true", help="Use simulated demo snapshot.")
    p_diff.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_ci = sub.add_parser("ci", help="Enforce context/cost/cache/MCP/loop budgets (exit 0/1).")
    p_ci.add_argument("--demo", action="store_true", help="Use simulated demo snapshot.")
    p_ci.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_ci.add_argument("--max-ctx-pct", type=float, default=None, help="Maximum allowed context percentage.")
    p_ci.add_argument("--max-cost", type=float, default=None, help="Maximum allowed total cost in USD.")
    p_ci.add_argument("--max-cache-miss-ratio", type=float, default=None, help="Maximum allowed cache miss ratio (0.0-1.0).")
    p_ci.add_argument("--max-mcp-bloat", type=int, default=None, help="Maximum allowed total MCP schema tokens.")
    p_ci.add_argument("--max-loops", type=int, default=None, help="Maximum allowed loop alerts.")

    p_hooks = sub.add_parser("hooks", help="Generate or install Claude Code hooks for ~/.ctxhud/hooks/.")
    p_hooks.add_argument("--dry-run", action="store_true", help="Preview hook changes without writing (default).")
    p_hooks.add_argument("--apply", action="store_true", help="Write changes to settings.json (with backup).")
    p_hooks.add_argument("--uninstall", action="store_true", help="Remove ctxhud-managed hooks.")
    p_hooks.add_argument("--settings", type=Path, default=None, help="Custom Claude Code settings.json path.")
    p_hooks.add_argument("--hooks-dir", type=Path, default=None, help="Custom ctxhud hooks state directory.")

    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        parser = _build_parser()
        args = parser.parse_args(argv)

        if not math.isfinite(args.interval) or args.interval <= 0:
            parser.error("--interval must be a positive finite number")

        if args.command == "flamegraph":
            snap = collect_snapshot(demo=args.demo, include_local=not args.no_local)
            out = write_flamegraph(snap, Path(args.output), fmt=args.format)
            print(f"Wrote {args.format.upper()} flamegraph to {sanitize_terminal_text(out)}")
            return 0

        if args.command == "mcp-audit":
            audits = audit_mcp_configs()
            if args.json:
                print(json.dumps([a.to_dict() for a in audits], indent=2))
            elif not audits:
                print("No MCP servers discovered.")
            else:
                for a in audits:
                    flag = " [WARN]" if (a.bloat_warning or a.tool_limit_warning) else ""
                    src = sanitize_terminal_text(a.source_agent)
                    name = sanitize_terminal_text(a.server_name)
                    print(
                        f"{src:12s} {name:24s} "
                        f"~{a.estimated_schema_tokens:6,} tok  tools={a.tool_count:3d}{flag}"
                    )
            return 0

        if args.command == "statusline":
            snap = collect_snapshot(demo=args.demo, include_local=False, include_mcp=False)
            print(render_statusline(snap, plain=args.plain))
            return 0

        if args.command == "diff":
            snap = collect_snapshot(demo=args.demo, include_local=False)
            sa = find_session(snap, args.session_a)
            sb = find_session(snap, args.session_b)
            if sa is None or sb is None:
                missing_parts = []
                if sa is None:
                    missing_parts.append(sanitize_terminal_text(args.session_a))
                if sb is None:
                    missing_parts.append(sanitize_terminal_text(args.session_b))
                print(f"Session not found: {', '.join(missing_parts)}", file=sys.stderr)
                return 1
            d = diff_sessions(sa, sb)
            if args.json:
                print(json.dumps(d, indent=2))
            else:
                print(format_diff_table(d))
            return 0

        if args.command == "ci":
            snap = collect_snapshot(demo=args.demo, include_local=False)
            budgets = CiBudgets(
                max_ctx_pct=args.max_ctx_pct,
                max_cost=args.max_cost,
                max_cache_miss_ratio=args.max_cache_miss_ratio,
                max_mcp_bloat=args.max_mcp_bloat,
                max_loops=args.max_loops,
            )
            res = evaluate_ci_budgets(snap, budgets)
            if args.json:
                print(json.dumps(res.to_dict(), indent=2))
            elif res.passed:
                print(f"PASS: all budgets satisfied ({res.metrics})")
            else:
                print("FAIL: budget violations detected:", file=sys.stderr)
                for v in res.violations:
                    print(f"  - {sanitize_terminal_text(v)}", file=sys.stderr)
            return 0 if res.passed else 1

        if args.command == "hooks":
            dry_run = args.dry_run or not args.apply
            if args.uninstall:
                res = uninstall_hooks(settings_path=args.settings, dry_run=dry_run)
            else:
                res = apply_hooks(
                    settings_path=args.settings,
                    hooks_dir=args.hooks_dir,
                    dry_run=dry_run,
                )
            print(json.dumps(res, indent=2))
            return 0

        # Default HUD command
        notifier = Notifier(enabled=args.notify)
        local_adapter = LocalLlmAdapter() if not args.no_local else None
        cloud_adapters = _default_cloud_adapters() if not args.demo else None
        ascii_mode = should_use_ascii(force_ascii=args.ascii)

        if args.once or args.json:
            snap = collect_snapshot(
                demo=args.demo,
                tick=0,
                include_local=not args.no_local,
                local_adapter=local_adapter,
                cloud_adapters=cloud_adapters,
            )
            _dispatch_notifications(snap, notifier)
            if args.json:
                print(json.dumps(snap.to_dict(), indent=2))
            else:
                render_once(snap, force_ascii=args.ascii, show_all=args.show_all, active_only=args.active_only)
            return 0

        console = Console(safe_box=ascii_mode)
        tick = 0
        interval = max(0.25, float(args.interval))
        with Live(console=console, refresh_per_second=4, screen=True) as live:
            while True:
                snap = collect_snapshot(
                    demo=args.demo,
                    tick=tick,
                    include_local=not args.no_local,
                    local_adapter=local_adapter,
                    cloud_adapters=cloud_adapters,
                )
                _dispatch_notifications(snap, notifier)
                live.update(build_hud_renderable(snap, ascii_mode=ascii_mode, width=console.width, show_all=args.show_all, active_only=args.active_only))
                tick += 1
                time.sleep(interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
