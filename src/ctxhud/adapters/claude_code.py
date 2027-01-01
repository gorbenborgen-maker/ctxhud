"""Claude Code JSONL session & subagent adapter (read-only)."""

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

_MUTATING_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit", "Bash"}
_safe_int = safe_int


class ClaudeCodeAdapter:
    """Discovers and parses Claude Code JSONL transcripts and subagents."""

    def __init__(
        self,
        config_dir: Path | None = None,
        hooks_dir: Path | None = None,
        appdata_dir: Path | None = None,
    ) -> None:
        env_cfg = os.environ.get("CLAUDE_CONFIG_DIR")
        self.config_dir = config_dir or (Path(env_cfg) if env_cfg else Path.home() / ".claude")
        self.hooks_dir = hooks_dir or (Path.home() / ".ctxhud" / "hooks")
        env_appdata = os.environ.get("APPDATA")
        self.appdata_dir = appdata_dir or (Path(env_appdata) if env_appdata else None)

    def discover_files(self) -> list[Path]:
        """Find main project transcripts and subagent JSONL files."""
        files: list[Path] = []
        seen: set[Path] = set()

        projects_dir = self.config_dir / "projects"
        try:
            if projects_dir.exists():
                for pattern in ("*/*.jsonl", "*/subagents/agent-*.jsonl", "*/*/subagents/agent-*.jsonl"):
                    for p in sorted(projects_dir.glob(pattern)):
                        try:
                            if not p.is_symlink() and p.is_file() and p not in seen:
                                seen.add(p)
                                files.append(p)
                        except OSError:
                            continue
        except OSError:
            pass

        # Windows desktop local-agent-mode-sessions support.
        if self.appdata_dir is not None:
            win_root = self.appdata_dir / "Claude" / "local-agent-mode-sessions"
            try:
                if win_root.exists():
                    for pattern in ("projects/*/*.jsonl", "subagents/agent-*.jsonl"):
                        for p in sorted(win_root.rglob(pattern)):
                            try:
                                if not p.is_symlink() and p.is_file() and p not in seen:
                                    seen.add(p)
                                    files.append(p)
                            except OSError:
                                continue
            except OSError:
                pass

        return files

    def _load_hook_override(self, session_id: str) -> dict[str, Any] | None:
        if not self.hooks_dir.exists():
            return None
        if not session_id or "/" in session_id or "\\" in session_id or ".." in session_id:
            return None
        try:
            hooks_root = self.hooks_dir.resolve()
            raw_candidate = hooks_root / f"{session_id}.json"
            if raw_candidate.is_symlink():
                return None
            candidate = raw_candidate.resolve()
            if not candidate.is_relative_to(hooks_root) or not candidate.is_file():
                return None
            data = json.loads(candidate.read_text(encoding="utf-8-sig"))
            return data if isinstance(data, dict) else None
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            return None

    def parse_file(self, path: Path, now: float | None = None) -> SessionSnapshot | None:
        """Parse a single Claude Code JSONL transcript into a SessionSnapshot."""
        try:
            if path.is_symlink() or not path.is_file():
                return None
        except OSError:
            return None
        records = read_all_jsonl(path)
        if not records:
            return None

        now_ts = time.time() if now is None else now
        is_subagent = "subagents" in path.parts or path.name.startswith("agent-")
        parent_session_id = path.parent.parent.name if is_subagent and path.parent.name == "subagents" else None
        session_id = path.stem
        if is_subagent and path.parent.name == "subagents":
            # projects/<proj>/<session>/subagents/agent-*.jsonl -> <proj>
            # projects/<proj>/subagents/agent-*.jsonl -> <proj>
            if path.parent.parent.parent.name != "projects":
                project = path.parent.parent.parent.name
            else:
                project = path.parent.parent.name
        else:
            project = path.parent.name

        model = "claude-sonnet-4-5"
        models_seen: list[str] = []
        try:
            mtime_fallback = path.stat().st_mtime
        except OSError:
            mtime_fallback = now_ts
        last_ts = 0.0
        last_stop_reason: str | None = None
        last_cache_write_tier = "5m"
        compaction_seen = False

        # Deduplicate records sharing message.id before summing usage.
        deduped_usage: dict[str, TokenBreakdown] = {}
        anon_usage: list[TokenBreakdown] = []

        pending_tool_uses: dict[str, str] = {}
        tool_events: list[dict[str, Any]] = []
        sys_chars = 0
        mcp_chars = 0
        tool_output_chars = 0
        conv_chars = 0
        turns = 0
        last_context_tokens = 0
        instruction_edits = 0

        for rec in records:
            rec_sid = rec.get("sessionId") or rec.get("session_id")
            if isinstance(rec_sid, str) and rec_sid and not is_subagent:
                session_id = rec_sid

            ts = parse_timestamp(rec.get("timestamp"), fallback=last_ts)
            if ts > last_ts:
                last_ts = ts

            rec_type = str(rec.get("type") or "")
            if rec_type == "system" or rec.get("subtype") == "compact_boundary":
                if rec.get("subtype") == "compact_boundary":
                    compaction_seen = True
                content = rec.get("content")
                if isinstance(content, str):
                    sys_chars += len(content)

            message = rec.get("message")
            if not isinstance(message, dict):
                continue

            msg_model = message.get("model")
            if isinstance(msg_model, str) and msg_model:
                model = msg_model
                if not models_seen or models_seen[-1] != msg_model:
                    models_seen.append(msg_model)

            stop_reason = message.get("stop_reason")
            if isinstance(stop_reason, str) and stop_reason:
                last_stop_reason = stop_reason

            role = str(message.get("role") or rec_type)
            if role in ("user", "assistant"):
                turns += 1

            content = message.get("content")
            if isinstance(content, str):
                conv_chars += len(content)
            elif isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    btype = str(block.get("type") or "")
                    if btype == "text":
                        conv_chars += len(str(block.get("text") or ""))
                    elif btype == "thinking":
                        conv_chars += len(str(block.get("thinking") or ""))
                    elif btype == "tool_use":
                        tid = str(block.get("id") or "")
                        tname = str(block.get("name") or "tool")
                        if tname.startswith("mcp__"):
                            mcp_chars += len(json.dumps(block.get("input") or {}))
                        if tid:
                            pending_tool_uses[tid] = tname
                        inp_str = json.dumps(block.get("input") or {}, sort_keys=True)
                        if tname in _MUTATING_TOOLS and any(
                            k in inp_str for k in ("CLAUDE.md", "AGENTS.md", "GEMINI.md")
                        ):
                            instruction_edits += 1
                        tool_events.append(
                            {
                                "tool_use_id": tid,
                                "name": tname,
                                "input": inp_str[:300],
                                "is_error": False,
                                "timestamp": ts,
                            }
                        )
                    elif btype == "tool_result":
                        tid = str(block.get("tool_use_id") or "")
                        if tid in pending_tool_uses:
                            pending_tool_uses.pop(tid, None)
                        raw_res = block.get("content")
                        tool_output_chars += len(raw_res if isinstance(raw_res, str) else json.dumps(raw_res or ""))
                        if block.get("is_error"):
                            for ev in reversed(tool_events):
                                if ev.get("tool_use_id") == tid:
                                    ev["is_error"] = True
                                    break

            usage = message.get("usage")
            if isinstance(usage, dict):
                inp = _safe_int(usage.get("input_tokens"))
                out = _safe_int(usage.get("output_tokens"))
                cache_read = _safe_int(usage.get("cache_read_input_tokens"))

                cache_creation = usage.get("cache_creation")
                w5m = 0
                w1h = 0
                if isinstance(cache_creation, dict):
                    w5m = _safe_int(cache_creation.get("ephemeral_5m_input_tokens"))
                    w1h = _safe_int(cache_creation.get("ephemeral_1h_input_tokens"))
                if w5m == 0 and w1h == 0:
                    w5m = _safe_int(usage.get("cache_creation_input_tokens"))

                if w1h > 0:
                    last_cache_write_tier = "1h"
                elif w5m > 0:
                    last_cache_write_tier = "5m"

                tb = TokenBreakdown(
                    input_tokens=inp,
                    output_tokens=out,
                    cache_read_tokens=cache_read,
                    cache_write_5m_tokens=w5m,
                    cache_write_1h_tokens=w1h,
                )
                msg_id = message.get("id")
                if isinstance(msg_id, str) and msg_id:
                    deduped_usage[msg_id] = tb
                else:
                    anon_usage.append(tb)

                ctx_now = inp + cache_read + w5m + w1h
                if ctx_now > 0:
                    last_context_tokens = ctx_now

        totals = TokenBreakdown()
        for tb in list(deduped_usage.values()) + anon_usage:
            totals.input_tokens += tb.input_tokens
            totals.output_tokens += tb.output_tokens
            totals.reasoning_tokens += tb.reasoning_tokens
            totals.cache_read_tokens += tb.cache_read_tokens
            totals.cache_write_5m_tokens += tb.cache_write_5m_tokens
            totals.cache_write_1h_tokens += tb.cache_write_1h_tokens

        if last_ts <= 0.0:
            last_ts = mtime_fallback
        spec = lookup_model(model)
        age = max(0.0, now_ts - last_ts)
        ttl_seconds = 3600 if last_cache_write_tier == "1h" else 300
        remaining_ttl = max(0, int(ttl_seconds - age))

        pending_tool: str | None = None
        status = SessionStatus.IDLE
        status_reason = f"last update {int(age)}s ago"

        if pending_tool_uses and age > 5.0:
            pending_tool = next(iter(pending_tool_uses.values()))
            status = SessionStatus.WAITING_FOR_INPUT
            status_reason = f"pending tool_use ({pending_tool}) > 5s"
        elif last_stop_reason == "tool_use" and age > 5.0:
            pending_tool = tool_events[-1]["name"] if tool_events else "tool_use"
            status = SessionStatus.WAITING_FOR_INPUT
            status_reason = "stop_reason=tool_use > 5s"
        elif age <= 30.0:
            status = SessionStatus.RUNNING
            status_reason = "active transcript"

        hook = self._load_hook_override(session_id)
        if hook is not None:
            hook_status = str(hook.get("status") or "").upper()
            if hook_status in SessionStatus.__members__:
                status = SessionStatus(hook_status)
                status_reason = str(hook.get("reason") or f"hook:{hook.get('event', 'override')}")
            if hook.get("tool"):
                pending_tool = str(hook["tool"])

        hit_ratio = totals.cache_hit_ratio
        cache_health = CacheHealth(
            ttl_tier=last_cache_write_tier,
            ttl_seconds=ttl_seconds,
            remaining_seconds=remaining_ttl,
            hit_ratio=hit_ratio,
            miss_ratio=max(0.0, 1.0 - hit_ratio),
        )

        attribution = estimate_attribution(
            totals,
            system_chars=sys_chars,
            mcp_chars=mcp_chars,
            tool_output_chars=tool_output_chars,
            conversation_chars=conv_chars,
        )

        context_used = last_context_tokens or totals.total_input_effective
        cost_usd = estimate_cost(model, totals)

        return SessionSnapshot(
            session_id=session_id,
            agent=AgentKind.CLAUDE_CODE,
            model=model,
            status=status,
            project=project,
            source_path=str(path),
            parent_session_id=parent_session_id,
            is_subagent=is_subagent,
            context_used_tokens=context_used,
            context_window_tokens=spec.context_window,
            compaction_threshold_tokens=spec.compaction_threshold,
            tokens=totals,
            attribution=attribution,
            cache_health=cache_health,
            estimated_cost_usd=cost_usd,
            turns=turns,
            last_activity_ts=last_ts,
            status_reason=status_reason,
            pending_tool=pending_tool,
            events_meta={
                "tool_events": bound_tool_events(tool_events),
                "models_seen": bound_models_seen(models_seen),
                "compaction_seen": compaction_seen,
                "instruction_edits": instruction_edits,
                "is_subagent": is_subagent,
            },
        )

    def scan(self, now: float | None = None) -> list[SessionSnapshot]:
        """Discover and parse all Claude Code sessions."""
        snapshots: list[SessionSnapshot] = []
        for path in self.discover_files():
            snap = self.parse_file(path, now=now)
            if snap is not None:
                snapshots.append(snap)
        return snapshots
