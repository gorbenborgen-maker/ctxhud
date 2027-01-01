"""Gemini CLI session adapter supporting JSONL patches ($set/$patch/$rewindTo) and legacy JSON."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from ctxhud.adapters.base import (
    bound_models_seen,
    bound_tool_events,
    estimate_attribution,
    parse_timestamp,
    safe_int,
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

_safe_int = safe_int
MAX_LEGACY_JSON_BYTES = 16 * 1024 * 1024


class GeminiCliAdapter:
    """Discovers and parses Gemini CLI session JSONL and legacy JSON transcripts."""

    def __init__(self, gemini_home: Path | None = None) -> None:
        env_home = os.environ.get("GEMINI_CLI_HOME") or os.environ.get("GEMINI_DATA_DIR")
        self.gemini_home = gemini_home or (Path(env_home) if env_home else Path.home() / ".gemini")

    def discover_files(self) -> list[Path]:
        tmp_dir = self.gemini_home / "tmp"
        files: list[Path] = []
        try:
            if not tmp_dir.exists():
                return []
            for pattern in ("*/chats/session-*.jsonl", "*/chats/session-*.json"):
                for p in sorted(tmp_dir.glob(pattern)):
                    try:
                        if not p.is_symlink() and p.is_file():
                            files.append(p)
                    except OSError:
                        continue
        except OSError:
            return files
        return files

    def _apply_records(self, records: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        """Fold Gemini JSONL records including $set, $patch, and $rewindTo."""
        meta: dict[str, Any] = {}
        messages_by_id: dict[str, dict[str, Any]] = {}
        order: list[str] = []

        for rec in records:
            if "$set" in rec and isinstance(rec["$set"], dict):
                meta.update(rec["$set"])
                continue

            if "$patch" in rec and isinstance(rec["$patch"], dict):
                patch = rec["$patch"]
                msg_id = str(patch.get("id") or "")
                if msg_id and msg_id in messages_by_id:
                    messages_by_id[msg_id].update(patch)
                else:
                    meta.update(patch)
                continue

            if "$rewindTo" in rec:
                target = str(rec["$rewindTo"] or "")
                if target in order:
                    idx = order.index(target)
                    for dropped in order[idx + 1 :]:
                        messages_by_id.pop(dropped, None)
                    order = order[: idx + 1]
                continue

            # Regular message record (last-wins per message id).
            if "id" in rec and ("tokens" in rec or "type" in rec or "content" in rec):
                msg_id = str(rec["id"])
                if msg_id not in messages_by_id:
                    order.append(msg_id)
                messages_by_id[msg_id] = dict(rec)
            elif "messages" in rec and isinstance(rec["messages"], list):
                for k, v in rec.items():
                    if k != "messages":
                        meta[k] = v
                for m in rec["messages"]:
                    if isinstance(m, dict):
                        mid = str(m.get("id") or f"msg_{len(order)}")
                        if mid not in messages_by_id:
                            order.append(mid)
                        messages_by_id[mid] = dict(m)

        return meta, messages_by_id

    def parse_file(self, path: Path, now: float | None = None) -> SessionSnapshot | None:
        try:
            if path.is_symlink() or not path.is_file():
                return None
            st = path.stat()
        except OSError:
            return None

        if path.suffix.lower() == ".jsonl":
            records = read_all_jsonl(path)
        else:
            if st.st_size > MAX_LEGACY_JSON_BYTES:
                return None
            try:
                raw_text = path.read_text(encoding="utf-8-sig", errors="replace")
                raw = json.loads(raw_text)
            except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError):
                return None
            records = [raw] if isinstance(raw, dict) else []

        if not records:
            return None

        meta, messages_by_id = self._apply_records(records)
        if not messages_by_id and not meta:
            return None

        now_ts = time.time() if now is None else now
        session_id = str(meta.get("sessionId") or path.stem)
        project = str(meta.get("projectHash") or path.parent.parent.name)
        model = str(meta.get("model") or "gemini-2.5-pro")
        models_seen: list[str] = [model]
        last_ts = parse_timestamp(meta.get("lastUpdated"), fallback=st.st_mtime)

        totals = TokenBreakdown()
        last_context_tokens = 0
        tool_events: list[dict[str, Any]] = []
        tool_output_chars = 0
        conv_chars = 0
        turns = 0

        for msg in messages_by_id.values():
            turns += 1
            mts = parse_timestamp(msg.get("timestamp"), fallback=last_ts)
            if mts > last_ts:
                last_ts = mts
            m_model = msg.get("model")
            if isinstance(m_model, str) and m_model:
                model = m_model
                if models_seen[-1] != m_model:
                    models_seen.append(m_model)

            content = msg.get("content")
            if isinstance(content, str):
                conv_chars += len(content)
            elif content is not None:
                conv_chars += len(json.dumps(content))

            tc_list = msg.get("toolCalls")
            if isinstance(tc_list, list):
                for tc in tc_list:
                    if isinstance(tc, dict):
                        tool_events.append(
                            {
                                "tool_use_id": str(tc.get("id") or ""),
                                "name": str(tc.get("name") or "tool"),
                                "input": json.dumps(tc.get("args") or {}, sort_keys=True)[:300],
                                "is_error": str(tc.get("status") or "").lower() == "error",
                                "timestamp": mts,
                            }
                        )
                        res = tc.get("result")
                        if res is not None:
                            tool_output_chars += len(res if isinstance(res, str) else json.dumps(res))

            tokens = msg.get("tokens")
            if isinstance(tokens, dict):
                raw_input = _safe_int(tokens.get("input"))
                cached = _safe_int(tokens.get("cached"))
                output = _safe_int(tokens.get("output"))
                thoughts = _safe_int(tokens.get("thoughts"))
                tool_tok = _safe_int(tokens.get("tool"))

                # Subtract cached from input to avoid double counting; count thoughts as output.
                uncached_input = max(0, raw_input - cached)
                totals.input_tokens += uncached_input + tool_tok
                totals.cache_read_tokens += cached
                totals.output_tokens += output
                totals.reasoning_tokens += thoughts

                ctx_now = uncached_input + cached + tool_tok
                if ctx_now > 0:
                    last_context_tokens = ctx_now

        spec = lookup_model(model)
        age = max(0.0, now_ts - last_ts)
        status = SessionStatus.RUNNING if age <= 30.0 else SessionStatus.IDLE
        ttl_seconds = 300
        remaining_ttl = max(0, int(ttl_seconds - age))
        hit_ratio = totals.cache_hit_ratio

        return SessionSnapshot(
            session_id=session_id,
            agent=AgentKind.GEMINI_CLI,
            model=model,
            status=status,
            project=project,
            source_path=str(path),
            context_used_tokens=last_context_tokens or totals.total_input_effective,
            context_window_tokens=spec.context_window,
            compaction_threshold_tokens=spec.compaction_threshold,
            tokens=totals,
            attribution=estimate_attribution(
                totals,
                tool_output_chars=tool_output_chars,
                conversation_chars=conv_chars,
            ),
            cache_health=CacheHealth(
                ttl_tier="5m",
                ttl_seconds=ttl_seconds,
                remaining_seconds=remaining_ttl,
                hit_ratio=hit_ratio,
                miss_ratio=max(0.0, 1.0 - hit_ratio),
            ),
            estimated_cost_usd=estimate_cost(model, totals),
            turns=turns,
            last_activity_ts=last_ts,
            status_reason="active chat" if status == SessionStatus.RUNNING else f"idle {int(age)}s",
            events_meta={
                "tool_events": bound_tool_events(tool_events),
                "models_seen": bound_models_seen(models_seen),
                "compaction_seen": False,
                "instruction_edits": 0,
            },
        )

    def scan(self, now: float | None = None) -> list[SessionSnapshot]:
        snapshots: list[SessionSnapshot] = []
        for path in self.discover_files():
            snap = self.parse_file(path, now=now)
            if snap is not None:
                snapshots.append(snap)
        return snapshots
