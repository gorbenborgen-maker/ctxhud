"""Tests for CLI, statusline, diff, CI budget gate, and hooks manager."""

from __future__ import annotations

import json
from pathlib import Path

from ctxhud.cli import main
from ctxhud.demo import build_demo_snapshot
from ctxhud.diff_ci import CiBudgets, diff_sessions, evaluate_ci_budgets
from ctxhud.hooks import apply_hooks, uninstall_hooks
from ctxhud.statusline import render_statusline


def test_cli_demo_once_json(capsys) -> None:
    rc = main(["--demo", "--once", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["demo_mode"] is True
    assert len(data["sessions"]) == 5
    assert len(data["local_models"]) == 2


def test_cli_demo_once_ascii(capsys) -> None:
    rc = main(["--demo", "--once", "--ascii"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Cloud Coding Agents" in out
    assert "Local LLMs" in out


def test_statusline_plain_and_ansi() -> None:
    snap = build_demo_snapshot()
    plain = render_statusline(snap, plain=True)
    assert "CTX " in plain and "TTL " in plain and "LOOPING" in plain and "$" in plain
    ansi = render_statusline(snap, plain=False)
    assert "\x1b[" in ansi


def test_diff_and_ci_budgets() -> None:
    snap = build_demo_snapshot()
    d = diff_sessions(snap.sessions[0], snap.sessions[1])
    assert d["session_a"] == "claude-payments-api"
    assert d["session_b"] == "codex-auth-refactor"

    res_fail = evaluate_ci_budgets(snap, CiBudgets(max_loops=0, max_cost=0.1))
    assert res_fail.passed is False
    assert len(res_fail.violations) == 2

    res_pass = evaluate_ci_budgets(snap, CiBudgets(max_ctx_pct=99.0, max_loops=5, max_cost=10.0))
    assert res_pass.passed is True


def test_hooks_dry_run_apply_and_uninstall(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    hooks_dir = tmp_path / "hooks"
    settings.write_text(
        json.dumps({"theme": "dark", "hooks": {"Stop": [{"matcher": "*", "hooks": [{"type": "command", "command": "echo user"}]}]}}),
        encoding="utf-8",
    )

    dry = apply_hooks(settings_path=settings, hooks_dir=hooks_dir, dry_run=True)
    assert dry["dry_run"] is True
    assert dry["backup_path"] is None
    assert "PermissionRequest" not in json.loads(settings.read_text(encoding="utf-8"))["hooks"]

    applied = apply_hooks(settings_path=settings, hooks_dir=hooks_dir, dry_run=False)
    assert applied["backup_path"] is not None
    assert Path(applied["backup_path"]).is_file()
    saved = json.loads(settings.read_text(encoding="utf-8"))
    assert saved["theme"] == "dark"
    assert len(saved["hooks"]["Stop"]) == 2

    removed = uninstall_hooks(settings_path=settings, dry_run=False)
    assert removed["removed"] is True
    cleaned = json.loads(settings.read_text(encoding="utf-8"))
    assert len(cleaned["hooks"]["Stop"]) == 1
    assert "PermissionRequest" not in cleaned["hooks"]


def test_hooks_cli_dry_run_and_command_safety(tmp_path: Path, capsys) -> None:
    import subprocess

    from ctxhud.hooks import HOOK_MARKER, build_hook_command

    settings = tmp_path / "settings.json"
    hooks_dir = tmp_path / "hooks dir"
    rc = main(["hooks", "--dry-run", "--settings", str(settings), "--hooks-dir", str(hooks_dir)])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is True
    assert not settings.exists()

    cmd = build_hook_command("Stop", hooks_dir=hooks_dir)
    assert HOOK_MARKER in cmd
    assert not cmd.rstrip().endswith(f"# {HOOK_MARKER}")

    # Verify traversal session_id is sanitized inside the generated hook command.
    proc = subprocess.run(
        cmd,
        input=json.dumps({"session_id": "../../escape"}),
        text=True,
        shell=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    written = list(hooks_dir.glob("*.json"))
    assert len(written) == 1
    assert ".." not in written[0].name


def test_cli_ci_exit_1_and_diff_exit_1(capsys) -> None:
    rc_ci = main(["ci", "--demo", "--max-loops", "0"])
    assert rc_ci == 1
    err = capsys.readouterr().err
    assert "FAIL" in err

    rc_diff = main(["diff", "--demo", "claude-payments-api", "does-not-exist"])
    assert rc_diff == 1
    assert "Session not found" in capsys.readouterr().err


def test_tui_width_80_unicode_and_pure_ascii() -> None:
    import io

    from rich.console import Console

    from ctxhud.tui import render_once

    snap = build_demo_snapshot()

    buf_uni = io.StringIO()
    con_uni = Console(file=buf_uni, width=80, force_terminal=False, color_system=None)
    render_once(snap, force_ascii=False, console=con_uni)
    uni_out = buf_uni.getvalue()
    assert "CTX%" in uni_out and "COST" in uni_out and "HIT%" in uni_out
    assert "MODEL" in uni_out and "NOTE" in uni_out

    buf_ascii = io.StringIO()
    con_ascii = Console(file=buf_ascii, width=80, force_terminal=False, color_system=None, safe_box=True)
    render_once(snap, force_ascii=True, console=con_ascii)
    ascii_out = buf_ascii.getvalue()
    assert all(ord(ch) < 128 for ch in ascii_out), "Found non-ASCII character in --ascii output"
