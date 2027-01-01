"""Attention Radar, Loop Detector, Cache TTL countdown, and Cache Doctor."""

from __future__ import annotations

import hashlib
import time
from collections import Counter
from typing import Any

from ctxhud.models import LoopAlert, SessionSnapshot, SessionStatus

_READ_TOOL_NAMES = {"read", "read_file", "view_file", "cat", "open_file", "get_file"}
_STALE_IDLE_SECONDS = 7200.0


def _event_signature(name: str, tool_input: str) -> str:
    raw = f"{name.lower()}::{tool_input.strip()}"
    return hashlib.sha1(raw.encode("utf-8", errors="replace")).hexdigest()[:10]


def detect_loops(session: SessionSnapshot, min_repeats: int = 3) -> list[LoopAlert]:
    """Flag 3+ identical/consecutive failing tool calls or rapid repeat file reads."""
    events: list[dict[str, Any]] = list(session.events_meta.get("tool_events") or [])
    if not events:
        return []

    alerts: list[LoopAlert] = []
    seen_sigs: set[str] = set()

    # 1. Consecutive identical tool calls (especially failing ones).
    run_sig = ""
    run_name = ""
    run_count = 0
    run_errors = 0
    for ev in events:
        name = str(ev.get("name") or "tool")
        inp = str(ev.get("input") or "")
        is_err = bool(ev.get("is_error"))
        sig = _event_signature(name, inp)
        if sig == run_sig:
            run_count += 1
            if is_err:
                run_errors += 1
        else:
            if run_count >= min_repeats and run_sig not in seen_sigs:
                seen_sigs.add(run_sig)
                pattern = "IDENTICAL_FAILING_CALLS" if run_errors >= min_repeats else "IDENTICAL_REPEAT_CALLS"
                severity = "CRITICAL" if run_errors >= min_repeats else "WARNING"
                alerts.append(
                    LoopAlert(
                        session_id=session.session_id,
                        pattern=pattern,
                        tool_name=run_name,
                        repeat_count=run_count,
                        signature=run_sig,
                        severity=severity,
                        message=f"{run_name} repeated {run_count}x consecutively ({run_errors} errors)",
                    )
                )
            run_sig = sig
            run_name = name
            run_count = 1
            run_errors = 1 if is_err else 0

    if run_count >= min_repeats and run_sig not in seen_sigs:
        seen_sigs.add(run_sig)
        pattern = "IDENTICAL_FAILING_CALLS" if run_errors >= min_repeats else "IDENTICAL_REPEAT_CALLS"
        severity = "CRITICAL" if run_errors >= min_repeats else "WARNING"
        alerts.append(
            LoopAlert(
                session_id=session.session_id,
                pattern=pattern,
                tool_name=run_name,
                repeat_count=run_count,
                signature=run_sig,
                severity=severity,
                message=f"{run_name} repeated {run_count}x consecutively ({run_errors} errors)",
            )
        )

    # 2. Rapid repeat file reads (even if non-consecutive within recent window).
    recent = events[-12:]
    read_counts: Counter[tuple[str, str]] = Counter()
    for ev in recent:
        name = str(ev.get("name") or "")
        if name.lower() in _READ_TOOL_NAMES or "read" in name.lower():
            sig = _event_signature(name, str(ev.get("input") or ""))
            read_counts[(sig, name)] += 1

    for (sig, name), count in read_counts.items():
        if count >= min_repeats and sig not in seen_sigs:
            seen_sigs.add(sig)
            alerts.append(
                LoopAlert(
                    session_id=session.session_id,
                    pattern="RAPID_REPEAT_READ",
                    tool_name=name,
                    repeat_count=count,
                    signature=sig,
                    severity="WARNING",
                    message=f"{name} read the same target {count}x in last {len(recent)} calls",
                )
            )

    return alerts


def diagnose_cache(session: SessionSnapshot, now: float | None = None) -> tuple[str | None, str | None]:
    """Diagnose prompt-cache misses and return ``(diagnosis, actionable_hint)``."""
    now_ts = time.time() if now is None else now
    age = max(0.0, now_ts - session.last_activity_ts) if session.last_activity_ts > 0 else 0.0
    models_seen: list[str] = list(session.events_meta.get("models_seen") or [])
    compaction_seen = bool(session.events_meta.get("compaction_seen"))
    instruction_edits = int(session.events_meta.get("instruction_edits") or 0)
    is_subagent = session.is_subagent or bool(session.events_meta.get("is_subagent"))
    cache = session.cache_health

    if len(set(models_seen)) >= 2:
        return (
            "MODEL_SWITCH",
            f"Switched model ({models_seen[0]} -> {models_seen[-1]}); prompt cache is per-model. Run prefixprobe to verify shared prefix boundaries.",
        )

    if compaction_seen:
        return (
            "COMPACTION_RESET",
            "Context compaction boundary reset the cached prefix. Check prefix stability with prefixprobe.",
        )

    if instruction_edits > 0:
        return (
            "INSTRUCTION_EDIT",
            "CLAUDE.md / AGENTS.md edited mid-session, invalidating cached prefix. Diff prefix via prefixprobe.",
        )

    if is_subagent and cache.miss_ratio > 0.35:
        return (
            "SUBAGENT_PREFIX_SHIFT",
            "Subagent system prompt diverged from parent prefix. Use prefixprobe to align shared system headers.",
        )

    is_stale_idle = session.status == SessionStatus.IDLE and age > _STALE_IDLE_SECONDS
    if not is_stale_idle:
        if cache.ttl_seconds > 0 and age >= cache.ttl_seconds and session.tokens.cache_write_tokens > 0:
            return (
                "TTL_EXPIRED",
                f"Prompt cache ({cache.ttl_tier}) expired after {int(age)}s idle. Resume sooner or switch to 1h cache tier.",
            )

        if cache.remaining_seconds == 0 and cache.miss_ratio > 0.5 and session.tokens.total_input_effective > 0:
            return (
                "TTL_EXPIRED",
                f"High cache miss ratio ({cache.miss_ratio * 100:.0f}%) with expired TTL. Inspect prefix with prefixprobe.",
            )

    return None, None


def enrich_sessions_with_radar(
    sessions: list[SessionSnapshot],
    now: float | None = None,
) -> list[LoopAlert]:
    """Attach LoopAlert detections and Cache Doctor diagnostics to each session."""
    now_ts = time.time() if now is None else now
    all_alerts: list[LoopAlert] = []
    for session in sessions:
        age = max(0.0, now_ts - session.last_activity_ts) if session.last_activity_ts > 0 else 0.0
        is_stale_idle = session.status == SessionStatus.IDLE and age > _STALE_IDLE_SECONDS
        alerts = [] if is_stale_idle else detect_loops(session)
        session.loop_alerts = alerts
        if alerts:
            all_alerts.extend(alerts)
            if session.status != SessionStatus.WAITING_FOR_INPUT:
                session.status = SessionStatus.LOOPING
                session.status_reason = alerts[0].message

        diagnosis, hint = diagnose_cache(session, now=now)
        session.cache_health.diagnosis = diagnosis
        session.cache_health.hint = hint

    return all_alerts
