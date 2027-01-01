"""Cursor agent transcripts JSONL + read-only store.db adapter (skips state.vscdb)."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import time
from pathlib import Path

from ctxhud.adapters.base import (
    estimate_attribution,
    estimate_text_tokens,
    open_sqlite_readonly,
    parse_timestamp,
    safe_json_loads,
)
from ctxhud.models import (
    AgentKind,
    CacheHealth,
    SessionSnapshot,
    SessionStatus,
    TokenBreakdown,
)
from ctxhud.pricing import estimate_cost, lookup_model
from ctxhud.tailer import read_all_jsonl


class CursorAdapter:
    """Discovers Cursor JSONL agent-transcripts and read-only chat store.db files.

    Intentionally skips ``state.vscdb`` by default.
    """

    def __init__(self, cursor_home: Path | None = None) -> None:
        self.cursor_home = cursor_home or (Path.home() / ".cursor")

    def discover_transcripts(self) -> list[Path]:
        projects_dir = self.cursor_home / "projects"
        files: list[Path] = []
        try:
            if not projects_dir.exists():
                return []
            for p in sorted(projects_dir.glob("*/agent-transcripts/*.jsonl")):
                try:
                    if not p.is_symlink() and p.is_file():
                        files.append(p)
                except OSError:
                    continue
        except OSError:
            return files
        return files

    def discover_store_dbs(self) -> list[Path]:
        chats_dir = self.cursor_home / "chats"
        files: list[Path] = []
        try:
            if not chats_dir.exists():
                return []
            for p in sorted(chats_dir.glob("*/*/store.db")):
                try:
                    if not p.is_symlink() and p.is_file():
                        files.append(p)
                except OSError:
                    continue
        except OSError:
            return files
        return files

    def parse_transcript(self, path: Path, now: float | None = None) -> SessionSnapshot | None:
        try:
            if path.is_symlink() or not path.is_file():
                return None
            last_ts = path.stat().st_mtime
        except OSError:
            return None
        records = read_all_jsonl(path)
        if not records:
            return None

        now_ts = time.time() if now is None else now
        session_id = path.stem
        project = path.parent.parent.name
        model = "claude-sonnet-4-5"

        totals = TokenBreakdown()
        turns = 0
        conv_chars = 0
        tool_chars = 0

        for rec in records:
            turns += 1
            ts = parse_timestamp(rec.get("timestamp"), fallback=last_ts)
            if ts > last_ts:
                last_ts = ts
            m = rec.get("model")
            if isinstance(m, str) and m:
                model = m
            role = str(rec.get("role") or "")
            msg = rec.get("message")
            text = ""
            if isinstance(msg, dict):
                content = msg.get("content")
                if isinstance(content, str):
                    text = content
                elif isinstance(content, list):
                    text = json.dumps(content)
            elif isinstance(rec.get("text"), str):
                text = rec["text"]

            tok = estimate_text_tokens(text)
            if role == "assistant":
                totals.output_tokens += tok
                conv_chars += len(text)
            elif role == "tool":
                totals.input_tokens += tok
                tool_chars += len(text)
            else:
                totals.input_tokens += tok
                conv_chars += len(text)

        spec = lookup_model(model)
        age = max(0.0, now_ts - last_ts)
        status = SessionStatus.RUNNING if age <= 30.0 else SessionStatus.IDLE

        return SessionSnapshot(
            session_id=session_id,
            agent=AgentKind.CURSOR,
            model=model,
            status=status,
            project=project,
            source_path=str(path),
            context_used_tokens=totals.total_input_effective,
            context_window_tokens=spec.context_window,
            compaction_threshold_tokens=spec.compaction_threshold,
            tokens=totals,
            attribution=estimate_attribution(totals, tool_output_chars=tool_chars, conversation_chars=conv_chars),
            cache_health=CacheHealth(
                ttl_tier="5m",
                ttl_seconds=300,
                remaining_seconds=max(0, int(300 - age)),
                hit_ratio=totals.cache_hit_ratio,
                miss_ratio=max(0.0, 1.0 - totals.cache_hit_ratio),
            ),
            estimated_cost_usd=estimate_cost(model, totals),
            turns=turns,
            last_activity_ts=last_ts,
            status_reason="agent-transcript",
            events_meta={"tool_events": [], "models_seen": [model], "compaction_seen": False, "instruction_edits": 0},
        )

    def parse_store_db(self, db_path: Path, now: float | None = None) -> SessionSnapshot | None:
        try:
            if db_path.is_symlink() or not db_path.is_file():
                return None
            db_mtime = db_path.stat().st_mtime
        except OSError:
            return None
        now_ts = time.time() if now is None else now
        try:
            conn = open_sqlite_readonly(db_path)
        except sqlite3.Error:
            return None

        try:
            meta: dict[str, str] = {}
            try:
                for row in conn.execute("SELECT key, value FROM meta"):
                    meta[str(row["key"])] = str(row["value"])
            except sqlite3.Error:
                pass

            session_id = meta.get("agentId") or meta.get("sessionId") or db_path.parent.name
            project = meta.get("name") or db_path.parent.parent.name
            model = meta.get("model") or "claude-sonnet-4-5"
            last_ts = parse_timestamp(meta.get("createdAt"), fallback=db_mtime)

            totals = TokenBreakdown()
            conv_chars = 0
            turns = 0
            with contextlib.suppress(sqlite3.Error):
                cursor = conn.execute("SELECT data FROM blobs")
                for brow in cursor:
                    turns += 1
                    raw = brow["data"]
                    if isinstance(raw, bytes):
                        text = raw.decode("utf-8", errors="replace")
                    else:
                        text = str(raw or "")
                    parsed = safe_json_loads(text)
                    if isinstance(parsed, dict) and str(parsed.get("role") or "") == "assistant":
                        totals.output_tokens += estimate_text_tokens(text)
                    else:
                        totals.input_tokens += estimate_text_tokens(text)
                    conv_chars += len(text)

            spec = lookup_model(model)
            age = max(0.0, now_ts - last_ts)
            status = SessionStatus.RUNNING if age <= 30.0 else SessionStatus.IDLE

            return SessionSnapshot(
                session_id=session_id,
                agent=AgentKind.CURSOR,
                model=model,
                status=status,
                project=project,
                source_path=str(db_path),
                context_used_tokens=totals.total_input_effective,
                context_window_tokens=spec.context_window,
                compaction_threshold_tokens=spec.compaction_threshold,
                tokens=totals,
                attribution=estimate_attribution(totals, conversation_chars=conv_chars),
                cache_health=CacheHealth(
                    ttl_tier="5m",
                    ttl_seconds=300,
                    remaining_seconds=max(0, int(300 - age)),
                    hit_ratio=totals.cache_hit_ratio,
                    miss_ratio=max(0.0, 1.0 - totals.cache_hit_ratio),
                ),
                estimated_cost_usd=estimate_cost(model, totals),
                turns=turns,
                last_activity_ts=last_ts,
                status_reason="store.db (ro)",
                events_meta={"tool_events": [], "models_seen": [model], "compaction_seen": False, "instruction_edits": 0},
            )
        except sqlite3.Error:
            return None
        finally:
            conn.close()

    def scan(self, now: float | None = None) -> list[SessionSnapshot]:
        snapshots: list[SessionSnapshot] = []
        for path in self.discover_transcripts():
            snap = self.parse_transcript(path, now=now)
            if snap is not None:
                snapshots.append(snap)
        for db in self.discover_store_dbs():
            snap = self.parse_store_db(db, now=now)
            if snap is not None:
                snapshots.append(snap)
        return snapshots
