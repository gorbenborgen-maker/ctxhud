"""Tests for Attention Radar, Loop Detector, Cache Doctor, and OS Notifier."""

from __future__ import annotations

import time

from ctxhud.models import (
    AgentKind,
    CacheHealth,
    SessionSnapshot,
    SessionStatus,
    TokenBreakdown,
)
from ctxhud.notify import Notifier, build_notification_command
from ctxhud.radar import detect_loops, diagnose_cache, enrich_sessions_with_radar


def test_detect_loops_identical_failing_and_repeat_reads() -> None:
    s = SessionSnapshot(
        session_id="loop-1",
        agent=AgentKind.CODEX,
        model="gpt-5-codex",
        status=SessionStatus.RUNNING,
        events_meta={
            "tool_events": [
                {"name": "shell", "input": '{"cmd":"pytest"}', "is_error": True},
                {"name": "shell", "input": '{"cmd":"pytest"}', "is_error": True},
                {"name": "shell", "input": '{"cmd":"pytest"}', "is_error": True},
                {"name": "read_file", "input": '{"path":"a.py"}', "is_error": False},
                {"name": "shell", "input": '{"cmd":"echo ok"}', "is_error": False},
                {"name": "read_file", "input": '{"path":"a.py"}', "is_error": False},
                {"name": "read_file", "input": '{"path":"a.py"}', "is_error": False},
            ]
        },
    )
    alerts = detect_loops(s)
    patterns = {a.pattern for a in alerts}
    assert "IDENTICAL_FAILING_CALLS" in patterns
    assert "RAPID_REPEAT_READ" in patterns

    enrich_sessions_with_radar([s])
    assert s.status == SessionStatus.LOOPING


def test_detect_loops_identical_repeat_non_error() -> None:
    s = SessionSnapshot(
        session_id="loop-non-err",
        agent=AgentKind.CLAUDE_CODE,
        model="claude-sonnet-4-5",
        status=SessionStatus.RUNNING,
        events_meta={
            "tool_events": [
                {"name": "Bash", "input": '{"cmd":"git status"}', "is_error": False},
                {"name": "Bash", "input": '{"cmd":"git status"}', "is_error": False},
                {"name": "Bash", "input": '{"cmd":"git status"}', "is_error": False},
            ]
        },
    )
    alerts = detect_loops(s)
    assert len(alerts) == 1
    assert alerts[0].pattern == "IDENTICAL_REPEAT_CALLS"
    assert alerts[0].severity == "WARNING"


def test_cache_doctor_diagnoses() -> None:
    now = time.time()

    s_model = SessionSnapshot(
        session_id="m1",
        agent=AgentKind.CLAUDE_CODE,
        model="claude-opus-4-1",
        status=SessionStatus.RUNNING,
        events_meta={"models_seen": ["claude-sonnet-4-5", "claude-opus-4-1"]},
    )
    diag, hint = diagnose_cache(s_model, now=now)
    assert diag == "MODEL_SWITCH"
    assert hint and "prefixprobe" in hint

    s_compact = SessionSnapshot(
        session_id="c1",
        agent=AgentKind.CLAUDE_CODE,
        model="claude-sonnet-4-5",
        status=SessionStatus.RUNNING,
        events_meta={"compaction_seen": True},
    )
    assert diagnose_cache(s_compact, now=now)[0] == "COMPACTION_RESET"

    s_instr = SessionSnapshot(
        session_id="i1",
        agent=AgentKind.CLAUDE_CODE,
        model="claude-sonnet-4-5",
        status=SessionStatus.RUNNING,
        events_meta={"instruction_edits": 1},
    )
    assert diagnose_cache(s_instr, now=now)[0] == "INSTRUCTION_EDIT"

    s_sub = SessionSnapshot(
        session_id="s1",
        agent=AgentKind.CLAUDE_CODE,
        model="claude-sonnet-4-5",
        status=SessionStatus.RUNNING,
        is_subagent=True,
        cache_health=CacheHealth(hit_ratio=0.4, miss_ratio=0.6),
    )
    assert diagnose_cache(s_sub, now=now)[0] == "SUBAGENT_PREFIX_SHIFT"

    s_ttl = SessionSnapshot(
        session_id="t1",
        agent=AgentKind.CLAUDE_CODE,
        model="claude-sonnet-4-5",
        status=SessionStatus.IDLE,
        last_activity_ts=now - 400,
        tokens=TokenBreakdown(cache_write_5m_tokens=1000),
        cache_health=CacheHealth(ttl_tier="5m", ttl_seconds=300, remaining_seconds=0),
    )
    assert diagnose_cache(s_ttl, now=now)[0] == "TTL_EXPIRED"


def test_notify_command_safe_escaping_and_cooldown() -> None:
    win_cmd = build_notification_command("Title\u2019s\x00", "It's\ndone\rnow", platform="win32")
    assert win_cmd is not None and win_cmd[0] == "powershell"
    assert "Title''s" in win_cmd[-1]
    assert "It''s done now" in win_cmd[-1]
    assert "\x00" not in win_cmd[-1]
    assert "\n" not in win_cmd[-1]
    assert "\r" not in win_cmd[-1]

    mac_cmd = build_notification_command('Say "hi"\n', "body\x00\r", platform="darwin")
    assert mac_cmd is not None and mac_cmd[0] == "osascript"
    assert '\\"hi\\"' in mac_cmd[-1]
    assert "\x00" not in mac_cmd[-1]
    assert "\n" not in mac_cmd[-1]

    lin_cmd = build_notification_command("-u", "msg", platform="linux")
    assert lin_cmd == ["notify-send", "--app-name=ctxhud", "--", "-u", "msg"]

    n = Notifier(enabled=True, cooldown_seconds=60.0)
    assert n.should_notify("s1", "LOOPING", now=100.0) is True
    n._last_sent[("s1", "LOOPING")] = 100.0
    assert n.should_notify("s1", "LOOPING", now=120.0) is False
    assert n.should_notify("s1", "LOOPING", now=161.0) is True


def test_stale_idle_sessions_suppress_ttl_and_loop_noise() -> None:
    now = time.time()
    stale = SessionSnapshot(
        session_id="stale-1",
        agent=AgentKind.OPENCODE,
        model="ollama/qwen38-128k:latest",
        status=SessionStatus.IDLE,
        last_activity_ts=now - 10_000,
        tokens=TokenBreakdown(input_tokens=5000, cache_write_5m_tokens=1000),
        cache_health=CacheHealth(ttl_tier="5m", ttl_seconds=300, remaining_seconds=0, miss_ratio=1.0),
        events_meta={
            "tool_events": [
                {"name": "exec_command", "input": "ls", "is_error": False},
                {"name": "exec_command", "input": "ls", "is_error": False},
                {"name": "exec_command", "input": "ls", "is_error": False},
            ]
        },
    )
    alerts = enrich_sessions_with_radar([stale], now=now)
    assert alerts == []
    assert stale.status == SessionStatus.IDLE
    assert stale.cache_health.diagnosis is None
