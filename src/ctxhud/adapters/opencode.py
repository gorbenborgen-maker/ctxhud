"""OpenCode read-only SQLite adapter supporting legacy and v2 schemas."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from ctxhud.adapters.base import (
    bound_models_seen,
    estimate_attribution,
    open_sqlite_readonly,
    parse_timestamp,
    safe_int,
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

_safe_int = safe_int


def _parse_opencode_model(raw: Any, fallback_provider: str = "") -> tuple[str, str]:
    """Extract clean (display_model, provider_id) from OpenCode's JSON or string model field."""
    provider = fallback_provider.strip()
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped.startswith("{"):
            parsed = safe_json_loads(stripped)
            if isinstance(parsed, dict):
                raw = parsed
        elif stripped:
            if "/" in stripped and not provider:
                p, m = stripped.split("/", 1)
                return f"{p}/{m}", p
            return (f"{provider}/{stripped}" if provider and "/" not in stripped else stripped), provider
    if isinstance(raw, dict):
        mid = str(raw.get("id") or raw.get("modelID") or raw.get("model") or "").strip()
        prov = str(raw.get("providerID") or raw.get("provider") or provider).strip()
        if mid:
            display = f"{prov}/{mid}" if prov and "/" not in mid else mid
            return display, prov
    return "", provider


class OpenCodeAdapter:
    """Reads OpenCode SQLite databases strictly read-only."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.explicit_db = db_path

    def discover_db_paths(self) -> list[Path]:
        if self.explicit_db is not None:
            try:
                return [self.explicit_db] if (not self.explicit_db.is_symlink() and self.explicit_db.is_file()) else []
            except OSError:
                return []

        candidates: list[Path] = []
        env_data = os.environ.get("OPENCODE_DATA")
        if env_data:
            p = Path(env_data)
            with contextlib.suppress(OSError):
                candidates.append(p / "opencode.db" if p.is_dir() else p)

        candidates.append(Path.home() / ".local" / "share" / "opencode" / "opencode.db")
        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata:
            candidates.append(Path(local_appdata) / "opencode" / "opencode.db")

        seen: set[Path] = set()
        found: list[Path] = []
        for c in candidates:
            try:
                if not c.is_symlink() and c.is_file() and c not in seen:
                    seen.add(c)
                    found.append(c)
            except OSError:
                continue
        return found

    def _detect_schema(self, conn: sqlite3.Connection) -> tuple[str, str, str] | None:
        """Auto-detect legacy vs v2 OpenCode schema via PRAGMA table_info."""
        def _has_cols(table: str) -> bool:
            rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
            return len(rows) > 0

        if _has_cols("session_v2") and _has_cols("session_message"):
            part_tbl = "session_part" if _has_cols("session_part") else ""
            return ("session_v2", "session_message", part_tbl)
        if _has_cols("session") and _has_cols("message"):
            part_tbl = "part" if _has_cols("part") else ""
            return ("session", "message", part_tbl)
        return None

    def _is_synthetic_compaction(self, data: dict[str, Any]) -> bool:
        if data.get("synthetic") is True or data.get("isCompaction") is True:
            return True
        text = str(data.get("text") or data.get("content") or "")
        return text.startswith("Continue if you have next steps") or "CONVERSATION COMPACTED" in text

    def parse_db(self, db_path: Path, now: float | None = None) -> list[SessionSnapshot]:
        try:
            if db_path.is_symlink() or not db_path.is_file():
                return []
            db_mtime = db_path.stat().st_mtime
        except OSError:
            return []

        now_ts = time.time() if now is None else now
        snapshots: list[SessionSnapshot] = []
        try:
            conn = open_sqlite_readonly(db_path)
        except sqlite3.Error:
            return []

        try:
            schema = self._detect_schema(conn)
            if schema is None:
                return []
            session_tbl, msg_tbl, _part_tbl = schema

            session_rows = conn.execute(f"SELECT * FROM {session_tbl}").fetchall()
            for srow in session_rows:
                sdict = dict(srow)
                sid = str(sdict.get("id") or "")
                if not sid:
                    continue
                project = Path(str(sdict.get("directory") or sdict.get("title") or "opencode")).name
                last_ts = parse_timestamp(
                    sdict.get("time_updated") or sdict.get("updated_at") or sdict.get("time_created"),
                    fallback=db_mtime,
                )

                msgs = conn.execute(
                    f"SELECT * FROM {msg_tbl} WHERE session_id = ?",
                    (sid,),
                ).fetchall()

                totals = TokenBreakdown()
                parsed_model, provider_id = _parse_opencode_model(
                    sdict.get("model"), str(sdict.get("providerID") or "")
                )
                model = parsed_model or "claude-sonnet-4-5"
                models_seen: list[str] = []
                turns = 0
                last_context_tokens = 0
                conv_chars = 0
                compaction_seen = False

                for mrow in msgs:
                    mdict = dict(mrow)
                    data = safe_json_loads(mdict.get("data"))
                    if not isinstance(data, dict):
                        data = mdict

                    role = str(data.get("role") or mdict.get("role") or "")
                    if role == "user" and self._is_synthetic_compaction(data):
                        compaction_seen = True
                        continue

                    turns += 1
                    mts = parse_timestamp(
                        mdict.get("time_created") or data.get("time_created"),
                        fallback=last_ts,
                    )
                    if mts > last_ts:
                        last_ts = mts

                    m_raw = data.get("modelID") or data.get("model")
                    m_prov = str(data.get("providerID") or provider_id or "")
                    m_model, m_prov_parsed = _parse_opencode_model(m_raw, m_prov)
                    if m_model:
                        model = m_model
                        provider_id = m_prov_parsed or provider_id
                        if not models_seen or models_seen[-1] != m_model:
                            models_seen.append(m_model)

                    tokens_obj = data.get("tokens")
                    if isinstance(tokens_obj, dict):
                        inp = _safe_int(tokens_obj.get("input"))
                        out = _safe_int(tokens_obj.get("output"))
                        reasoning = _safe_int(tokens_obj.get("reasoning"))
                        cache = tokens_obj.get("cache") if isinstance(tokens_obj.get("cache"), dict) else {}
                        cache_read = _safe_int(cache.get("read"))
                        cache_write = _safe_int(cache.get("write"))

                        totals.input_tokens += inp
                        totals.output_tokens += out
                        totals.reasoning_tokens += reasoning
                        totals.cache_read_tokens += cache_read
                        totals.cache_write_5m_tokens += cache_write
                        ctx_now = inp + cache_read + cache_write
                        if ctx_now > 0:
                            last_context_tokens = ctx_now

                    conv_chars += len(str(data.get("content") or data.get("text") or ""))

                spec = lookup_model(model)
                age = max(0.0, now_ts - last_ts)
                status = SessionStatus.RUNNING if age <= 30.0 else SessionStatus.IDLE
                hit_ratio = totals.cache_hit_ratio

                snapshots.append(
                    SessionSnapshot(
                        session_id=sid,
                        agent=AgentKind.OPENCODE,
                        model=model,
                        status=status,
                        project=project,
                        source_path=str(db_path),
                        context_used_tokens=last_context_tokens or totals.total_input_effective,
                        context_window_tokens=spec.context_window,
                        compaction_threshold_tokens=spec.compaction_threshold,
                        tokens=totals,
                        attribution=estimate_attribution(totals, conversation_chars=conv_chars),
                        cache_health=CacheHealth(
                            ttl_tier="5m",
                            ttl_seconds=300,
                            remaining_seconds=max(0, int(300 - age)),
                            hit_ratio=hit_ratio,
                            miss_ratio=max(0.0, 1.0 - hit_ratio),
                        ),
                        estimated_cost_usd=estimate_cost(model, totals, provider=provider_id),
                        turns=turns,
                        last_activity_ts=last_ts,
                        status_reason=f"schema={session_tbl}",
                        events_meta={
                            "tool_events": [],
                            "models_seen": bound_models_seen(models_seen),
                            "compaction_seen": compaction_seen,
                            "instruction_edits": 0,
                            "schema": session_tbl,
                        },
                    )
                )
        except sqlite3.Error:
            return snapshots
        finally:
            conn.close()

        return snapshots

    def scan(self, now: float | None = None) -> list[SessionSnapshot]:
        snapshots: list[SessionSnapshot] = []
        for db in self.discover_db_paths():
            snapshots.extend(self.parse_db(db, now=now))
        return snapshots
