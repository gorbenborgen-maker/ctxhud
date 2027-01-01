"""Codex CLI session adapter supporting token_count and Codex 0.154+ token_usage_record."""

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


class CodexAdapter:
    """Discovers and parses Codex CLI rollout JSONL logs."""

    def __init__(self, codex_home: Path | None = None) -> None:
        env_home = os.environ.get("CODEX_HOME")
        self.codex_home = codex_home or (Path(env_home) if env_home else Path.home() / ".codex")

    def discover_files(self) -> list[Path]:
        sessions_dir = self.codex_home / "sessions"
        files: list[Path] = []
        try:
            if not sessions_dir.exists():
                return []
            for p in sorted(sessions_dir.rglob("rollout-*.jsonl")):
                try:
                    if not p.is_symlink() and p.is_file():
                        files.append(p)
                except OSError:
                    continue
        except OSError:
            return files
        return files

    def parse_file(self, path: Path, now: float | None = None) -> SessionSnapshot | None:
        try:
            if path.is_symlink() or not path.is_file():
                return None
        except OSError:
            return None
        records = read_all_jsonl(path)
        if not records:
            return None

        now_ts = time.time() if now is None else now
        session_id = path.stem
        model = "gpt-5-codex"
        models_seen: list[str] = []
        project = path.parent.name
        try:
            last_ts = path.stat().st_mtime
        except OSError:
            last_ts = now_ts

        # Dedupe Codex 0.154+ token_usage_record by (session_id, response_id).
        deduped_usage: dict[tuple[str, str], TokenBreakdown] = {}
        fallback_usage: TokenBreakdown | None = None
        last_context_tokens = 0
        turns = 0
        tool_events: list[dict[str, Any]] = []
        sys_chars = 0
        tool_output_chars = 0
        conv_chars = 0

        for rec in records:
            ts = parse_timestamp(rec.get("timestamp"), fallback=last_ts)
            if ts > last_ts:
                last_ts = ts

            rec_type = str(rec.get("type") or "")
            payload = rec.get("payload") if isinstance(rec.get("payload"), dict) else rec

            if rec_type == "session_meta" and isinstance(payload, dict):
                sid = payload.get("id") or payload.get("session_id")
                if isinstance(sid, str) and sid:
                    session_id = sid
                cwd = payload.get("cwd")
                if isinstance(cwd, str) and cwd:
                    project = Path(cwd).name or cwd
                m = payload.get("model")
                if isinstance(m, str) and m:
                    model = m
                    if not models_seen or models_seen[-1] != m:
                        models_seen.append(m)
                instr = payload.get("instructions")
                if isinstance(instr, str):
                    sys_chars += len(instr)
                continue

            if rec_type == "response_item" and isinstance(payload, dict):
                ptype = str(payload.get("type") or "")
                if ptype == "function_call":
                    turns += 1
                    tname = str(payload.get("name") or "shell")
                    args_str = str(payload.get("arguments") or "")
                    tool_events.append(
                        {
                            "tool_use_id": str(payload.get("call_id") or ""),
                            "name": tname,
                            "input": args_str[:300],
                            "is_error": False,
                            "timestamp": ts,
                        }
                    )
                elif ptype == "function_call_output":
                    out_str = str(payload.get("output") or "")
                    tool_output_chars += len(out_str)
                    if "error" in out_str.lower() or "exit code 1" in out_str.lower():
                        cid = str(payload.get("call_id") or "")
                        for ev in reversed(tool_events):
                            if not cid or ev.get("tool_use_id") == cid:
                                ev["is_error"] = True
                                break
                elif ptype == "message":
                    turns += 1
                    conv_chars += len(json.dumps(payload.get("content") or ""))
                continue

            # Codex 0.154+ token_usage_record format.
            if rec_type == "token_usage_record" or (
                isinstance(payload, dict) and payload.get("type") == "token_usage_record"
            ):
                usage_obj = payload.get("usage") if isinstance(payload.get("usage"), dict) else payload
                rec_sid = str(payload.get("session_id") or session_id)
                resp_id = str(payload.get("response_id") or rec.get("response_id") or "")
                m = payload.get("model")
                if isinstance(m, str) and m:
                    model = m
                    if not models_seen or models_seen[-1] != m:
                        models_seen.append(m)

                raw_inp = _safe_int(usage_obj.get("input_tokens"))
                cached = _safe_int(usage_obj.get("cached_input_tokens"))
                raw_out = _safe_int(usage_obj.get("output_tokens"))
                reasoning = _safe_int(usage_obj.get("reasoning_output_tokens"))

                # Reasoning tokens are reported inside output_tokens; avoid double-counting.
                non_reasoning_out = max(0, raw_out - reasoning)
                uncached_inp = max(0, raw_inp - cached) if raw_inp >= cached else raw_inp

                tb = TokenBreakdown(
                    input_tokens=uncached_inp,
                    output_tokens=non_reasoning_out,
                    reasoning_tokens=reasoning,
                    cache_read_tokens=cached,
                )
                key = (rec_sid, resp_id or f"anon_{len(deduped_usage)}")
                deduped_usage[key] = tb
                last_context_tokens = uncached_inp + cached
                continue

            # Legacy/standard event_msg with payload.type == "token_count".
            if rec_type == "event_msg" and isinstance(payload, dict) and payload.get("type") == "token_count":
                info = payload.get("info")
                if not isinstance(info, dict):
                    continue
                total_u = info.get("total_token_usage")
                last_u = info.get("last_token_usage")
                if isinstance(total_u, dict):
                    raw_inp = _safe_int(total_u.get("input_tokens"))
                    cached = _safe_int(total_u.get("cached_input_tokens"))
                    raw_out = _safe_int(total_u.get("output_tokens"))
                    reasoning = _safe_int(total_u.get("reasoning_output_tokens"))
                    non_reasoning_out = max(0, raw_out - reasoning)
                    uncached_inp = max(0, raw_inp - cached) if raw_inp >= cached else raw_inp
                    fallback_usage = TokenBreakdown(
                        input_tokens=uncached_inp,
                        output_tokens=non_reasoning_out,
                        reasoning_tokens=reasoning,
                        cache_read_tokens=cached,
                    )
                if isinstance(last_u, dict):
                    l_inp = _safe_int(last_u.get("input_tokens"))
                    l_cached = _safe_int(last_u.get("cached_input_tokens"))
                    l_uncached = max(0, l_inp - l_cached) if l_inp >= l_cached else l_inp
                    if l_uncached + l_cached > 0:
                        last_context_tokens = l_uncached + l_cached

        totals = TokenBreakdown()
        if deduped_usage:
            for tb in deduped_usage.values():
                totals.input_tokens += tb.input_tokens
                totals.output_tokens += tb.output_tokens
                totals.reasoning_tokens += tb.reasoning_tokens
                totals.cache_read_tokens += tb.cache_read_tokens
        elif fallback_usage is not None:
            totals = fallback_usage

        spec = lookup_model(model)
        age = max(0.0, now_ts - last_ts)
        status = SessionStatus.RUNNING if age <= 30.0 else SessionStatus.IDLE
        ttl_seconds = 300
        remaining_ttl = max(0, int(ttl_seconds - age))
        hit_ratio = totals.cache_hit_ratio

        return SessionSnapshot(
            session_id=session_id,
            agent=AgentKind.CODEX,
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
                system_chars=sys_chars,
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
            status_reason="active rollout" if status == SessionStatus.RUNNING else f"idle {int(age)}s",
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
