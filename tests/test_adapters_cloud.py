"""Tests for all 5 cloud agent adapters with realistic fixtures."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from ctxhud.adapters import (
    ClaudeCodeAdapter,
    CodexAdapter,
    CursorAdapter,
    GeminiCliAdapter,
    OpenCodeAdapter,
)
from ctxhud.models import SessionStatus


def test_claude_code_dedupe_5m_1h_and_waiting_for_input(tmp_path: Path) -> None:
    now = time.time()
    proj = tmp_path / ".claude" / "projects" / "my-proj"
    proj.mkdir(parents=True)
    log = proj / "sess-1.jsonl"
    # Duplicate message.id should be deduped; last wins.
    records = [
        {
            "sessionId": "sess-1",
            "timestamp": now - 20,
            "type": "assistant",
            "message": {
                "id": "msg_1",
                "model": "claude-sonnet-4-5",
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "tu_1", "name": "Bash", "input": {"cmd": "ls"}}],
                "stop_reason": "tool_use",
                "usage": {
                    "input_tokens": 1000,
                    "output_tokens": 50,
                    "cache_read_input_tokens": 500,
                    "cache_creation": {
                        "ephemeral_5m_input_tokens": 200,
                        "ephemeral_1h_input_tokens": 300,
                    },
                },
            },
        },
        {
            "sessionId": "sess-1",
            "timestamp": now - 15,
            "type": "assistant",
            "message": {
                "id": "msg_1",
                "model": "claude-sonnet-4-5",
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "tu_1", "name": "Bash", "input": {"cmd": "ls"}}],
                "stop_reason": "tool_use",
                "usage": {
                    "input_tokens": 1000,
                    "output_tokens": 80,
                    "cache_read_input_tokens": 500,
                    "cache_creation": {
                        "ephemeral_5m_input_tokens": 200,
                        "ephemeral_1h_input_tokens": 400,
                    },
                },
            },
        },
    ]
    log.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

    adapter = ClaudeCodeAdapter(config_dir=tmp_path / ".claude", hooks_dir=tmp_path / "hooks")
    snaps = adapter.scan(now=now)
    assert len(snaps) == 1
    s = snaps[0]
    assert s.tokens.output_tokens == 80
    assert s.tokens.cache_write_5m_tokens == 200
    assert s.tokens.cache_write_1h_tokens == 400
    assert s.cache_health.ttl_tier == "1h"
    assert s.status == SessionStatus.WAITING_FOR_INPUT
    assert s.pending_tool == "Bash"

    # Hook override takes precedence.
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir(parents=True)
    (hooks_dir / "sess-1.json").write_text(
        json.dumps({"event": "Stop", "status": "IDLE", "reason": "hook:Stop"}),
        encoding="utf-8",
    )
    snaps2 = adapter.scan(now=now)
    assert snaps2[0].status == SessionStatus.IDLE
    assert snaps2[0].status_reason == "hook:Stop"


def test_codex_dedupe_and_reasoning_not_double_counted(tmp_path: Path) -> None:
    now = time.time()
    sess_dir = tmp_path / ".codex" / "sessions" / "2027"
    sess_dir.mkdir(parents=True)
    rollout = sess_dir / "rollout-001.jsonl"
    records = [
        {"type": "session_meta", "timestamp": now - 10, "payload": {"id": "cx-1", "cwd": "/repo/app", "model": "gpt-5-codex"}},
        {
            "type": "token_usage_record",
            "timestamp": now - 8,
            "payload": {
                "session_id": "cx-1",
                "response_id": "resp-1",
                "usage": {
                    "input_tokens": 1000,
                    "cached_input_tokens": 600,
                    "output_tokens": 300,
                    "reasoning_output_tokens": 120,
                },
            },
        },
        # Duplicate (session_id, response_id)
        {
            "type": "token_usage_record",
            "timestamp": now - 7,
            "payload": {
                "session_id": "cx-1",
                "response_id": "resp-1",
                "usage": {
                    "input_tokens": 1000,
                    "cached_input_tokens": 600,
                    "output_tokens": 300,
                    "reasoning_output_tokens": 120,
                },
            },
        },
    ]
    rollout.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

    snaps = CodexAdapter(codex_home=tmp_path / ".codex").scan(now=now)
    assert len(snaps) == 1
    tb = snaps[0].tokens
    assert tb.input_tokens == 400
    assert tb.cache_read_tokens == 600
    assert tb.reasoning_tokens == 120
    assert tb.output_tokens == 180  # 300 - 120, not double-counted


def test_gemini_cli_patches_rewind_and_cached_subtraction(tmp_path: Path) -> None:
    now = time.time()
    chats = tmp_path / ".gemini" / "tmp" / "projhash" / "chats"
    chats.mkdir(parents=True)
    log = chats / "session-1.jsonl"
    records = [
        {"$set": {"sessionId": "gem-1", "model": "gemini-2.5-pro", "lastUpdated": now - 5}},
        {"id": "m1", "type": "gemini", "content": "hi", "tokens": {"input": 1000, "cached": 400, "output": 100, "thoughts": 50}},
        {"id": "m2", "type": "gemini", "content": "rewound", "tokens": {"input": 9999, "cached": 0, "output": 999}},
        {"$rewindTo": "m1"},
    ]
    log.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

    snaps = GeminiCliAdapter(gemini_home=tmp_path / ".gemini").scan(now=now)
    assert len(snaps) == 1
    tb = snaps[0].tokens
    assert tb.input_tokens == 600  # 1000 - 400
    assert tb.cache_read_tokens == 400
    assert tb.output_tokens == 100
    assert tb.reasoning_tokens == 50


def test_opencode_v2_schema_and_compaction_filter(tmp_path: Path) -> None:
    db = tmp_path / "opencode.db"
    now = time.time()
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE session_v2 (id TEXT, directory TEXT, model TEXT, time_updated REAL)")
    conn.execute("CREATE TABLE session_message (id TEXT, session_id TEXT, time_created REAL, data TEXT)")
    conn.execute("INSERT INTO session_v2 VALUES (?, ?, ?, ?)", ("oc-1", "/work/infra", "claude-opus-4-1", now - 4))
    conn.execute(
        "INSERT INTO session_message VALUES (?, ?, ?, ?)",
        ("m1", "oc-1", now - 5, json.dumps({"role": "user", "synthetic": True, "text": "Continue if you have next steps"})),
    )
    conn.execute(
        "INSERT INTO session_message VALUES (?, ?, ?, ?)",
        (
            "m2",
            "oc-1",
            now - 4,
            json.dumps({
                "role": "assistant",
                "modelID": "claude-opus-4-1",
                "tokens": {"input": 500, "output": 200, "reasoning": 50, "cache": {"read": 1500, "write": 300}},
            }),
        ),
    )
    conn.commit()
    conn.close()

    snaps = OpenCodeAdapter(db_path=db).scan(now=now)
    assert len(snaps) == 1
    s = snaps[0]
    assert s.turns == 1  # synthetic compaction user message filtered
    assert s.tokens.cache_read_tokens == 1500
    assert s.tokens.cache_write_5m_tokens == 300
    assert s.events_meta["schema"] == "session_v2"


def test_cursor_transcript_and_store_db_skips_state_vscdb(tmp_path: Path) -> None:
    now = time.time()
    ch = tmp_path / ".cursor"
    tr_dir = ch / "projects" / "my-app" / "agent-transcripts"
    tr_dir.mkdir(parents=True)
    (tr_dir / "t1.jsonl").write_text(
        json.dumps({"role": "user", "text": "Hello world", "timestamp": now - 5}) + "\n",
        encoding="utf-8",
    )

    chat_dir = ch / "chats" / "ws1" / "c1"
    chat_dir.mkdir(parents=True)
    db = chat_dir / "store.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE meta (key TEXT, value TEXT)")
    conn.execute("CREATE TABLE blobs (id TEXT, data TEXT)")
    conn.execute("INSERT INTO meta VALUES ('agentId', 'cur-db-1')")
    conn.execute("INSERT INTO meta VALUES ('name', 'cursor-chat')")
    conn.execute("INSERT INTO blobs VALUES ('b1', ?)", (json.dumps({"role": "assistant", "text": "Done!"}),))
    conn.commit()
    conn.close()

    # state.vscdb should be ignored.
    (ch / "state.vscdb").write_bytes(b"not-a-db")

    snaps = CursorAdapter(cursor_home=ch).scan(now=now)
    ids = {s.session_id for s in snaps}
    assert ids == {"t1", "cur-db-1"}


def test_claude_code_instruction_edits_and_subagent_project(tmp_path: Path) -> None:
    now = time.time()
    proj_dir = tmp_path / ".claude" / "projects" / "real-project"
    sub_dir = proj_dir / "parent-session-123" / "subagents"
    sub_dir.mkdir(parents=True)

    main_log = proj_dir / "main.jsonl"
    main_records = [
        {
            "sessionId": "main-1",
            "timestamp": now - 10,
            "type": "assistant",
            "message": {
                "id": "m1",
                "model": "claude-sonnet-4-5",
                "role": "assistant",
                "content": [
                    {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "CLAUDE.md"}},
                    {"type": "tool_use", "id": "t2", "name": "Grep", "input": {"pattern": "AGENTS.md"}},
                ],
                "usage": {"input_tokens": 100, "output_tokens": 20},
            },
        },
    ]
    main_log.write_text("\n".join(json.dumps(r) for r in main_records) + "\n", encoding="utf-8")

    adapter = ClaudeCodeAdapter(config_dir=tmp_path / ".claude", hooks_dir=tmp_path / "hooks")
    main_snap = adapter.parse_file(main_log, now=now)
    assert main_snap is not None
    assert main_snap.events_meta["instruction_edits"] == 0

    # Adding an Edit on CLAUDE.md increments instruction_edits.
    edit_record = {
        "sessionId": "main-1",
        "timestamp": now - 5,
        "type": "assistant",
        "message": {
            "id": "m2",
            "model": "claude-sonnet-4-5",
            "role": "assistant",
            "content": [
                {"type": "tool_use", "id": "t3", "name": "Edit", "input": {"file_path": "CLAUDE.md"}},
            ],
            "usage": {"input_tokens": 120, "output_tokens": 25},
        },
    }
    main_log.write_text(
        "\n".join(json.dumps(r) for r in [*main_records, edit_record]) + "\n",
        encoding="utf-8",
    )
    main_snap2 = adapter.parse_file(main_log, now=now)
    assert main_snap2 is not None
    assert main_snap2.events_meta["instruction_edits"] == 1

    # Hook override traversal rejected.
    assert adapter._load_hook_override("../secret") is None
    assert adapter._load_hook_override("a/b") is None

    # Subagent project resolves to parent project name, not parent session ID.
    sub_log = sub_dir / "agent-abc.jsonl"
    sub_log.write_text(
        json.dumps(
            {
                "timestamp": now - 5,
                "type": "assistant",
                "message": {
                    "id": "sm1",
                    "model": "claude-sonnet-4-5",
                    "role": "assistant",
                    "content": [{"type": "text", "text": "sub"}],
                    "usage": {"input_tokens": 50, "output_tokens": 10},
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    sub_snap = adapter.parse_file(sub_log, now=now)
    assert sub_snap is not None
    assert sub_snap.is_subagent is True
    assert sub_snap.project == "real-project"
    assert sub_snap.parent_session_id == "parent-session-123"


def test_opencode_json_model_string_and_zero_local_cost(tmp_path: Path) -> None:
    import sqlite3

    db = tmp_path / "opencode_json_model.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE session (id TEXT, directory TEXT, model TEXT, time_updated REAL)")
    conn.execute("CREATE TABLE message (id TEXT, session_id TEXT, role TEXT, data TEXT, time_created REAL)")
    now = time.time()
    conn.execute(
        "INSERT INTO session VALUES (?, ?, ?, ?)",
        ("s-oc", "/work/demo", '{"id":"qwen38-128k:latest","providerID":"ollama"}', now - 10),
    )
    conn.execute(
        "INSERT INTO message VALUES (?, ?, ?, ?, ?)",
        (
            "m1",
            "s-oc",
            "assistant",
            json.dumps({
                "role": "assistant",
                "model": '{"id":"gemma3:12b","providerID":"callbrace"}',
                "tokens": {"input": 5000, "output": 1200, "cache": {"read": 1000, "write": 500}},
            }),
            now - 5,
        ),
    )
    conn.commit()
    conn.close()

    snaps = OpenCodeAdapter(db_path=db).scan(now=now)
    assert len(snaps) == 1
    assert snaps[0].model == "callbrace/gemma3:12b"
    assert snaps[0].estimated_cost_usd == 0.0
