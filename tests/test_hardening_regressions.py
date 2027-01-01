"""Regression tests for chaos, security, and anti-laziness hardening fixes."""

from __future__ import annotations

import json
import math
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from rich.console import Console

from ctxhud.adapters.base import (
    bound_models_seen,
    bound_tool_events,
    parse_timestamp,
    safe_int,
    safe_json_loads,
    sanitize_terminal_text,
)
from ctxhud.adapters.gemini_cli import GeminiCliAdapter
from ctxhud.adapters.local_llm import (
    _probe_nvidia_smi,
    parse_llamacpp_status,
    parse_ollama_ps,
    parse_vllm_metrics,
    validate_loopback_url,
)
from ctxhud.cli import main
from ctxhud.diff_ci import CiBudgets, evaluate_ci_budgets, format_diff_table
from ctxhud.flamegraph import render_flamegraph_html, render_flamegraph_svg, write_flamegraph
from ctxhud.hooks import apply_hooks, build_hook_command, uninstall_hooks
from ctxhud.mcp_audit import audit_mcp_configs
from ctxhud.models import (
    AgentKind,
    CacheHealth,
    HudSnapshot,
    LocalModelSnapshot,
    LoopAlert,
    McpServerAudit,
    SessionSnapshot,
    SessionStatus,
    TokenBreakdown,
)
from ctxhud.notify import Notifier, build_notification_command
from ctxhud.pricing import estimate_cost
from ctxhud.tailer import SafeFileTailer, read_all_jsonl
from ctxhud.tui import build_hud_renderable


def test_license_is_canonical_apache_2() -> None:
    lic = (Path(__file__).resolve().parent.parent / "LICENSE").read_text(encoding="utf-8")
    assert len(lic.splitlines()) >= 200
    assert len(lic.encode("utf-8")) >= 11000
    for marker in (
        "3. Grant of Patent License.",
        "4. Redistribution.",
        "5. Submission of Contributions.",
        "6. Trademarks.",
        "7. Disclaimer of Warranty.",
        "8. Limitation of Liability.",
        "9. Accepting Warranty or Additional Liability.",
        "APPENDIX: How to apply the Apache License to your work.",
        "Copyright 2027 gorbenborgen-maker",
    ):
        assert marker in lic


def test_safe_int_and_json_recursion_and_overflow() -> None:
    assert safe_int(True) == 0
    assert safe_int(False) == 0
    assert safe_int(float("nan")) == 0
    assert safe_int(float("inf")) == 0
    assert safe_int(float("-inf")) == 0
    assert safe_int(1e309) == 0
    assert safe_int(-42) == 0
    assert safe_int("123") == 123

    deep = "[" * 2000 + "0" + "]" * 2000
    res = safe_json_loads(deep)
    assert res is None or isinstance(res, list)
    with patch("ctxhud.adapters.base.json.loads", side_effect=RecursionError("deep")):
        assert safe_json_loads(deep) is None
    assert safe_json_loads("{bad") is None


def test_parse_timestamp_non_finite() -> None:
    assert parse_timestamp(float("nan"), fallback=42.0) == 42.0
    assert parse_timestamp(float("inf"), fallback=42.0) == 42.0
    assert parse_timestamp("NaN", fallback=42.0) == 42.0
    assert parse_timestamp("Infinity", fallback=42.0) == 42.0
    assert parse_timestamp("1e309", fallback=42.0) == 42.0
    assert parse_timestamp(True, fallback=42.0) == 42.0


def test_sanitize_terminal_text_and_tui_rich_markup() -> None:
    dirty = "proj\x1b]52;c;YWJj\x07\x1b[31mred\x1b[0m\r\n[link=https://evil.com]click[/]"
    cleaned = sanitize_terminal_text(dirty)
    assert "\x1b" not in cleaned
    assert "\r" not in cleaned
    assert "\n" not in cleaned
    assert "YWJj" not in cleaned

    snap = HudSnapshot(
        generated_at=100.0,
        sessions=[
            SessionSnapshot(
                session_id="s\x1b[31m1",
                agent=AgentKind.CLAUDE_CODE,
                model="claude-sonnet-4-5\x1b]52;c;ZXY=\x07",
                status=SessionStatus.WAITING_FOR_INPUT,
                project="[link=https://evil.com]bad[/]",
                source_path="/tmp/a",
                context_used_tokens=1000,
                context_window_tokens=10000,
                compaction_threshold_tokens=8000,
                cache_health=CacheHealth(diagnosis="BROKEN\x1b[31m", hint="fix\nnow"),
            )
        ],
        local_models=[
            LocalModelSnapshot(
                backend="ollama\x1b[31m",
                endpoint="http://127.0.0.1:11434",
                model="qwen\x1b]52;c;ZXY=\x07",
                warning="warn\x1b[32m",
            )
        ],
        mcp_audits=[
            McpServerAudit(
                source_agent="claude",
                config_path="/tmp/m",
                server_name="srv\x1b[31m",
                warnings=["bloat\x1b[33m"],
            )
        ],
        radar_alerts=[
            LoopAlert(
                session_id="s\x1b[31m1",
                severity="WARNING",
                pattern="loop",
                tool_name="Bash",
                repeat_count=3,
                signature="sig",
                message="msg\x1b[31m",
            )
        ],
        version="0.1.0",
    )
    console = Console(record=True, width=120, force_terminal=True)
    console.print(build_hud_renderable(snap, ascii_mode=True, width=120))
    rendered = console.export_text()
    assert "\x1b" not in rendered
    assert "[link=https://evil." in rendered
    assert "bad[/]" in rendered
    assert "ZXY=" not in rendered


def test_pricing_negative_tokens_clamped_to_zero() -> None:
    tb = TokenBreakdown(
        input_tokens=-1000,
        output_tokens=-500,
        reasoning_tokens=-200,
        cache_read_tokens=-300,
        cache_write_5m_tokens=-400,
        cache_write_1h_tokens=-500,
    )
    assert estimate_cost("claude-sonnet-4-5", tb) == 0.0


def test_diff_ci_nan_budget_fails() -> None:
    snap = HudSnapshot(
        generated_at=100.0,
        sessions=[
            SessionSnapshot(
                session_id="s1",
                agent=AgentKind.CLAUDE_CODE,
                model="claude-sonnet-4-5",
                status=SessionStatus.IDLE,
                project="p",
                source_path="/tmp/a",
                context_used_tokens=100,
                context_window_tokens=1000,
                compaction_threshold_tokens=800,
                estimated_cost_usd=float("nan"),
                cache_health=CacheHealth(miss_ratio=float("nan")),
            )
        ],
        version="0.1.0",
    )
    res = evaluate_ci_budgets(snap, CiBudgets(max_cost=10.0, max_cache_miss_ratio=1.0))
    assert res.passed is False
    assert any("non-finite" in v for v in res.violations)
    diff_out = format_diff_table(
        {
            "session_a": "a\x1b[31m",
            "session_b": "b",
            "agent_a": "claude",
            "agent_b": "codex",
            "model_a": "m1",
            "model_b": "m2",
            "context_used_delta": 0,
            "context_pct_delta": 0.0,
            "total_tokens_delta": 0,
            "cost_usd_delta": 0.0,
            "cache_hit_ratio_delta": 0.0,
            "loop_alerts_delta": 0,
            "turns_delta": 0,
        }
    )
    assert "\x1b" not in diff_out



def _try_symlink(link: Path, target: Path) -> bool:
    try:
        link.symlink_to(target)
        return True
    except (OSError, NotImplementedError):
        return False


def test_gemini_legacy_binary_toolcalls_int_and_symlink(tmp_path: Path) -> None:
    adapter = GeminiCliAdapter(gemini_home=tmp_path)
    chats = tmp_path / "tmp" / "proj" / "chats"
    chats.mkdir(parents=True)

    # Binary garbage
    bad_bin = chats / "session-bin.json"
    bad_bin.write_bytes(b"\xff\xfe\x00\x01invalid")
    assert adapter.parse_file(bad_bin) is None

    # toolCalls: 42
    tc_int = chats / "session-tc.json"
    tc_int.write_text(
        json.dumps(
            {
                "sessionId": "tc1",
                "messages": [{"id": "m1", "content": "hi", "toolCalls": 42, "tokens": {"input": 10}}],
            }
        ),
        encoding="utf-8",
    )
    snap = adapter.parse_file(tc_int)
    assert snap is not None
    assert snap.events_meta["tool_events"] == []

    # Symlink rejected
    link = chats / "session-link.json"
    if _try_symlink(link, tc_int):
        assert link not in adapter.discover_files()
        assert adapter.parse_file(link) is None


def test_mcp_audit_bool_toolcount_and_symlink(tmp_path: Path) -> None:
    cfg = tmp_path / ".claude.json"
    cfg.write_text(
        json.dumps({"mcpServers": {"srv": {"command": "echo", "toolCount": True}}}),
        encoding="utf-8",
    )
    audits = audit_mcp_configs(home_dir=tmp_path, cwd=tmp_path)
    assert len(audits) == 1
    assert audits[0].tool_count == 0

    sym = tmp_path / ".mcp.json"
    if _try_symlink(sym, cfg):
        audits2 = audit_mcp_configs(home_dir=tmp_path, cwd=tmp_path)
        assert len(audits2) == 1


def test_local_llm_nvidia_smi_nan_inf_and_vllm_overflow() -> None:
    fake_proc = subprocess.CompletedProcess(args=["nvidia-smi"], returncode=0, stdout="NaN, inf\n", stderr="")
    with patch("ctxhud.adapters.local_llm.subprocess.run", return_value=fake_proc):
        assert _probe_nvidia_smi() is None

    metrics = "\n".join(
        [
            "vllm:kv_cache_usage_perc 0.5",
            "vllm:prefix_cache_hits -5",
            "vllm:prefix_cache_queries 10",
            "vllm:num_requests_running 1e400",
            "vllm:num_requests_waiting 1e400",
        ]
    )
    snaps, _ = parse_vllm_metrics(metrics)
    assert len(snaps) == 1
    assert snaps[0].prefix_cache_hit_ratio == 0.0
    assert snaps[0].active_slots == 0
    assert snaps[0].total_slots == 0

    assert parse_ollama_ps(["not-a-dict"]) == []
    assert parse_llamacpp_status([{"n_ctx": 100, "n_past": None, "next_token": "bad"}], props_payload={"default_generation_settings": 123})


def test_local_llm_localhost_dns_check() -> None:
    fake_bad = [(2, 1, 6, "", ("93.184.216.34", 80))]
    with (
        patch("ctxhud.adapters.local_llm.socket.getaddrinfo", return_value=fake_bad),
        pytest.raises(ValueError),
    ):
        validate_loopback_url("http://localhost:11434")

    with (
        patch("ctxhud.adapters.local_llm.socket.getaddrinfo", side_effect=OSError("dns fail")),
        pytest.raises(ValueError),
    ):
        validate_loopback_url("http://localhost:11434")


def test_tailer_max_line_bytes_initial_tail_and_symlink(tmp_path: Path) -> None:
    log = tmp_path / "giant.jsonl"
    oversized = json.dumps({"msg": "x" * 200}) + "\n"
    good = json.dumps({"ok": True}) + "\n"
    log.write_text(oversized + good, encoding="utf-8")

    tailer = SafeFileTailer(log, max_line_bytes=64)
    recs = tailer.read_new_records()
    assert recs == [{"ok": True}]
    assert tailer.malformed_lines == 1

    # Tail from end
    log2 = tmp_path / "tail.jsonl"
    content = "".join(json.dumps({"i": i}) + "\n" for i in range(20))
    log2.write_text(content, encoding="utf-8")
    recs2 = read_all_jsonl(log2, max_bytes=60)
    assert recs2
    assert recs2[-1]["i"] == 19
    assert len(recs2) < 20

    # Symlink rejected on POSIX
    if os.name == "posix":
        link = tmp_path / "link.jsonl"
        link.symlink_to(log)
        t_link = SafeFileTailer(link)
        assert t_link.read_new_lines() == []


def test_hooks_injection_safety_and_symlink_rejection(tmp_path: Path) -> None:
    evil_dir = tmp_path / "dir$(touch pwned)"
    cmd = build_hook_command("Stop", hooks_dir=evil_dir)
    assert "$(" not in cmd
    pwned = tmp_path / "pwned"
    if os.name == "nt":
        proc = subprocess.run(cmd, shell=True, input="{}", text=True, capture_output=True, check=False)
    else:
        proc = subprocess.run(["sh", "-c", cmd], input="{}", text=True, capture_output=True, check=False)
    assert proc.returncode == 0
    assert not pwned.exists()
    assert any(evil_dir.glob("*.json"))

    # Control chars rejected
    with pytest.raises(ValueError):
        build_hook_command("Stop", hooks_dir=Path("/tmp/bad\npath"))

    # Symlink rejected
    real = tmp_path / "real.json"
    real.write_text("{}", encoding="utf-8")
    link = tmp_path / "settings.json"
    if _try_symlink(link, real):
        with pytest.raises(ValueError):
            apply_hooks(settings_path=link, hooks_dir=tmp_path / "h", dry_run=False)
        with pytest.raises(ValueError):
            uninstall_hooks(settings_path=link, dry_run=False)


def test_flamegraph_xml_controls_csp_and_symlink(tmp_path: Path) -> None:
    snap = HudSnapshot(
        generated_at=100.0,
        sessions=[
            SessionSnapshot(
                session_id="s1",
                agent=AgentKind.CLAUDE_CODE,
                model="m\x00\x07\x0b\x0c",
                status=SessionStatus.IDLE,
                project="proj\x01\x1f",
                source_path="/tmp/a",
                context_used_tokens=100,
                context_window_tokens=1000,
                compaction_threshold_tokens=800,
            )
        ],
        version="0.1.0",
    )
    html_out = render_flamegraph_html(snap)
    assert "Content-Security-Policy" in html_out
    svg_out = render_flamegraph_svg(snap)
    for bad in ("\x00", "\x01", "\x07", "\x0b", "\x0c", "\x1f"):
        assert bad not in svg_out

    real = tmp_path / "real.html"
    real.write_text("x", encoding="utf-8")
    sym = tmp_path / "out.html"
    if _try_symlink(sym, real):
        with pytest.raises(ValueError):
            write_flamegraph(snap, sym, fmt="html")


def test_notifier_pruning_and_caps() -> None:
    cmd = build_notification_command("T" * 300, "M" * 600 + "\x1b\x07", platform="linux")
    assert cmd is not None
    assert len(cmd[-2]) == 120
    assert len(cmd[-1]) == 400
    assert "\x1b" not in cmd[-1]

    notifier = Notifier(enabled=True, cooldown_seconds=10.0)
    notifier._last_sent[("old", "WAITING_FOR_INPUT")] = 1.0
    with patch("ctxhud.notify.build_notification_command", return_value=None):
        notifier.notify("new", "WAITING_FOR_INPUT", "t", "m", now=100.0)
    assert ("old", "WAITING_FOR_INPUT") not in notifier._last_sent


def test_cli_invalid_interval_and_diff_both_missing(capsys) -> None:
    for bad in ("0", "-1", "nan", "inf"):
        with pytest.raises(SystemExit) as exc:
            main(["--interval", bad, "--demo", "--once"])
        assert exc.value.code == 2

    rc = main(["diff", "missing-a", "missing-b", "--demo"])
    assert rc == 1
    err = capsys.readouterr().err
    assert "missing-a" in err and "missing-b" in err


def test_bound_helpers() -> None:
    assert len(bound_tool_events([{"i": i} for i in range(250)])) == 200
    models = [f"m{i}" for i in range(30)]
    bounded = bound_models_seen(models)
    assert len(bounded) == 16
    assert bounded[0] == "m0"
    assert bounded[-1] == "m29"


def test_math_finite_sanity() -> None:
    assert math.isfinite(estimate_cost("gpt-5", TokenBreakdown(input_tokens=1000)))


def test_tui_collapses_older_idle_sessions_and_respects_flags() -> None:
    from io import StringIO

    from rich.console import Console

    from ctxhud.tui import build_hud_renderable

    sessions = [
        SessionSnapshot(
            session_id="active-1",
            agent=AgentKind.CLAUDE_CODE,
            model="claude-sonnet-4-5",
            status=SessionStatus.RUNNING,
            project="active-proj",
            source_path="/tmp/a",
            context_used_tokens=500,
            context_window_tokens=1000,
            compaction_threshold_tokens=800,
            last_activity_ts=1000.0,
        )
    ]
    for i in range(12):
        sessions.append(
            SessionSnapshot(
                session_id=f"idle-{i}",
                agent=AgentKind.OPENCODE,
                model="ollama/qwen3:8b",
                status=SessionStatus.IDLE,
                project=f"idle-proj-{i}",
                source_path=f"/tmp/i{i}",
                context_used_tokens=100,
                context_window_tokens=1000,
                compaction_threshold_tokens=800,
                last_activity_ts=100.0 + i,
            )
        )
    snap = HudSnapshot(generated_at=1000.0, sessions=sessions, version="0.1.1")

    def _render(**kwargs) -> str:
        buf = StringIO()
        con = Console(file=buf, width=120, force_terminal=False)
        con.print(build_hud_renderable(snap, ascii_mode=True, width=120, **kwargs))
        return buf.getvalue()

    default_out = _render()
    assert "active-proj" in default_out
    assert "+4 older IDLE; --all" in default_out
    assert "idle-proj-11" in default_out
    assert "idle-proj-0" not in default_out

    all_out = _render(show_all=True)
    assert "idle-proj-0" in all_out
    assert "older IDLE; --all" not in all_out

    active_out = _render(active_only=True)
    assert "active-proj" in active_out
    assert "+12 IDLE hidden; --all" in active_out
    assert "idle-proj-11" not in active_out
