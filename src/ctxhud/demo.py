"""Dynamic demo simulation for `ctxhud --demo` (5 cloud sessions + 2 local LLMs)."""

from __future__ import annotations

import time

from ctxhud.models import (
    AgentKind,
    CacheHealth,
    ContextAttribution,
    HudSnapshot,
    LocalModelSnapshot,
    LoopAlert,
    McpServerAudit,
    SessionSnapshot,
    SessionStatus,
    TokenBreakdown,
)


def build_demo_snapshot(tick: int = 0, now: float | None = None) -> HudSnapshot:
    """Build a realistic simulated HudSnapshot with ticking TTL and cache metrics."""
    now_ts = time.time() if now is None else now
    jitter = tick % 12

    claude_ttl = max(12, 214 - (tick * 2 % 180))
    gemini_ttl = max(30, 275 - (tick * 2 % 200))
    opencode_ttl = max(120, 3180 - (tick * 2 % 300))

    loop_alert = LoopAlert(
        session_id="codex-auth-refactor",
        pattern="IDENTICAL_FAILING_CALLS",
        tool_name="shell",
        repeat_count=4,
        signature="a94f3c21b0",
        severity="CRITICAL",
        message="shell repeated 4x consecutively (4 errors): pytest tests/test_oauth.py",
    )

    sessions = [
        SessionSnapshot(
            session_id="claude-payments-api",
            agent=AgentKind.CLAUDE_CODE,
            model="claude-sonnet-4-5",
            status=SessionStatus.WAITING_FOR_INPUT,
            project="payments-api",
            context_used_tokens=142_800 + jitter * 120,
            context_window_tokens=200_000,
            compaction_threshold_tokens=160_000,
            tokens=TokenBreakdown(
                input_tokens=18_400,
                output_tokens=9_200,
                cache_read_tokens=112_000,
                cache_write_5m_tokens=12_400,
            ),
            attribution=ContextAttribution(
                system_instructions=16_200,
                mcp_schemas=14_800,
                tool_outputs=58_400,
                conversation=41_000,
                reasoning=0,
                cache_reuse=112_000,
            ),
            cache_health=CacheHealth(
                ttl_tier="5m",
                ttl_seconds=300,
                remaining_seconds=claude_ttl,
                hit_ratio=0.784,
                miss_ratio=0.216,
                diagnosis="INSTRUCTION_EDIT",
                hint="CLAUDE.md edited mid-session; diff shared prefix with prefixprobe.",
            ),
            estimated_cost_usd=0.3124,
            turns=24,
            last_activity_ts=now_ts - 18,
            status_reason="pending tool_use (Bash) > 5s",
            pending_tool="Bash",
        ),
        SessionSnapshot(
            session_id="codex-auth-refactor",
            agent=AgentKind.CODEX,
            model="gpt-5-codex",
            status=SessionStatus.LOOPING,
            project="auth-service",
            context_used_tokens=218_000 + jitter * 200,
            context_window_tokens=400_000,
            compaction_threshold_tokens=320_000,
            tokens=TokenBreakdown(
                input_tokens=44_000,
                output_tokens=14_200,
                reasoning_tokens=19_800,
                cache_read_tokens=174_000,
            ),
            attribution=ContextAttribution(
                system_instructions=22_000,
                mcp_schemas=8_400,
                tool_outputs=112_000,
                conversation=55_800,
                reasoning=19_800,
                cache_reuse=174_000,
            ),
            cache_health=CacheHealth(
                ttl_tier="5m",
                ttl_seconds=300,
                remaining_seconds=max(0, 88 - (tick * 2 % 88)),
                hit_ratio=0.798,
                miss_ratio=0.202,
            ),
            estimated_cost_usd=0.4188,
            turns=31,
            last_activity_ts=now_ts - 4,
            status_reason=loop_alert.message,
            loop_alerts=[loop_alert],
        ),
        SessionSnapshot(
            session_id="gemini-docs-site",
            agent=AgentKind.GEMINI_CLI,
            model="gemini-2.5-pro",
            status=SessionStatus.RUNNING,
            project="docs-site",
            context_used_tokens=186_400 + jitter * 80,
            context_window_tokens=1_048_576,
            compaction_threshold_tokens=840_000,
            tokens=TokenBreakdown(
                input_tokens=32_000,
                output_tokens=11_400,
                reasoning_tokens=6_800,
                cache_read_tokens=154_400,
            ),
            attribution=ContextAttribution(
                system_instructions=14_000,
                mcp_schemas=6_200,
                tool_outputs=74_000,
                conversation=85_400,
                reasoning=6_800,
                cache_reuse=154_400,
            ),
            cache_health=CacheHealth(
                ttl_tier="5m",
                ttl_seconds=300,
                remaining_seconds=gemini_ttl,
                hit_ratio=0.828,
                miss_ratio=0.172,
            ),
            estimated_cost_usd=0.2703,
            turns=17,
            last_activity_ts=now_ts - 2,
            status_reason="active chat",
        ),
        SessionSnapshot(
            session_id="opencode-infra-tf",
            agent=AgentKind.OPENCODE,
            model="claude-opus-4-1",
            status=SessionStatus.RUNNING,
            project="infra-terraform",
            context_used_tokens=94_500,
            context_window_tokens=200_000,
            compaction_threshold_tokens=160_000,
            tokens=TokenBreakdown(
                input_tokens=12_500,
                output_tokens=6_300,
                cache_read_tokens=70_000,
                cache_write_1h_tokens=12_000,
            ),
            attribution=ContextAttribution(
                system_instructions=18_000,
                mcp_schemas=11_500,
                tool_outputs=38_000,
                conversation=27_000,
                reasoning=0,
                cache_reuse=70_000,
            ),
            cache_health=CacheHealth(
                ttl_tier="1h",
                ttl_seconds=3600,
                remaining_seconds=opencode_ttl,
                hit_ratio=0.741,
                miss_ratio=0.259,
            ),
            estimated_cost_usd=1.125,
            turns=12,
            last_activity_ts=now_ts - 5,
            status_reason="schema=session_v2",
        ),
        SessionSnapshot(
            session_id="cursor-ui-polish",
            agent=AgentKind.CURSOR,
            model="claude-3-7-sonnet",
            status=SessionStatus.IDLE,
            project="web-app",
            context_used_tokens=48_200,
            context_window_tokens=200_000,
            compaction_threshold_tokens=160_000,
            tokens=TokenBreakdown(
                input_tokens=19_200,
                output_tokens=4_100,
                cache_read_tokens=29_000,
            ),
            attribution=ContextAttribution(
                system_instructions=8_400,
                mcp_schemas=5_600,
                tool_outputs=18_200,
                conversation=16_000,
                reasoning=0,
                cache_reuse=29_000,
            ),
            cache_health=CacheHealth(
                ttl_tier="5m",
                ttl_seconds=300,
                remaining_seconds=0,
                hit_ratio=0.602,
                miss_ratio=0.398,
                diagnosis="TTL_EXPIRED",
                hint="Prompt cache (5m) expired after idle gap. Run prefixprobe if cold misses persist.",
            ),
            estimated_cost_usd=0.1278,
            turns=9,
            last_activity_ts=now_ts - 420,
            status_reason="idle 7m",
        ),
    ]

    local_models = [
        LocalModelSnapshot(
            backend="ollama",
            endpoint="http://127.0.0.1:11434",
            model="qwen3-coder:30b-a3b",
            vram_used_mb=18_420.0 + jitter * 15,
            vram_total_mb=24_576.0,
            ram_offload_mb=1_280.0,
            kv_cache_pct=62.4 + (jitter % 5) * 0.4,
            context_length=32_768,
            partial_cpu_offload=True,
            warning="Partial CPU offload: 1280 MB in system RAM",
        ),
        LocalModelSnapshot(
            backend="vllm",
            endpoint="http://127.0.0.1:8000",
            model="deepseek-r1-distill-32b",
            vram_used_mb=21_900.0,
            vram_total_mb=24_576.0,
            kv_cache_pct=71.2 + (jitter % 4) * 0.5,
            prefix_cache_hit_ratio=0.842,
            active_slots=3,
            total_slots=4,
            context_length=65_536,
        ),
    ]

    mcp_audits = [
        McpServerAudit(
            source_agent="claude_code",
            config_path="~/.claude.json",
            server_name="github-enterprise",
            command="npx @modelcontextprotocol/server-github",
            tool_count=42,
            estimated_schema_tokens=13_440,
            bloat_warning=True,
            tool_limit_warning=False,
            warnings=["Schema bloat: ~13,440 tokens (> 10,000)"],
        ),
    ]

    return HudSnapshot(
        generated_at=now_ts,
        sessions=sessions,
        local_models=local_models,
        mcp_audits=mcp_audits,
        radar_alerts=[loop_alert],
        demo_mode=True,
    )
