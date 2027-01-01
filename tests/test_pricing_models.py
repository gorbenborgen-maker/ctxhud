"""Tests for offline pricing catalog and data models."""

from __future__ import annotations

from ctxhud.models import (
    AgentKind,
    CacheHealth,
    SessionSnapshot,
    SessionStatus,
    TokenBreakdown,
)
from ctxhud.pricing import estimate_cost, lookup_model


def test_lookup_model_exact_and_prefixed() -> None:
    assert lookup_model("claude-sonnet-4-5").context_window == 200_000
    assert lookup_model("anthropic/claude-sonnet-4-5-20250929").name == "claude-sonnet-4-5"
    assert lookup_model("gpt-5-codex").context_window == 400_000
    assert lookup_model("gemini-2.5-pro").context_window == 1_048_576
    assert lookup_model("deepseek-r1").context_window == 128_000
    assert lookup_model("qwen3-coder").context_window == 262_144


def test_estimate_cost_separates_5m_and_1h_cache_writes() -> None:
    tb = TokenBreakdown(
        input_tokens=1_000_000,
        output_tokens=500_000,
        reasoning_tokens=500_000,
        cache_read_tokens=1_000_000,
        cache_write_5m_tokens=1_000_000,
        cache_write_1h_tokens=1_000_000,
    )
    # claude-sonnet-4-5: in=3, out=15 (1M total), read=0.30, w5m=3.75, w1h=6.00 -> 28.05
    cost = estimate_cost("claude-sonnet-4-5", tb)
    assert abs(cost - 28.05) < 1e-6


def test_session_snapshot_to_dict_fields() -> None:
    snap = SessionSnapshot(
        session_id="s1",
        agent=AgentKind.CLAUDE_CODE,
        model="claude-sonnet-4-5",
        status=SessionStatus.WAITING_FOR_INPUT,
        context_used_tokens=100_000,
        context_window_tokens=200_000,
        compaction_threshold_tokens=160_000,
        cache_health=CacheHealth(ttl_tier="5m", ttl_seconds=300, remaining_seconds=120),
    )
    d = snap.to_dict()
    assert d["context_pct"] == 50.0
    assert d["tokens_to_compact"] == 60_000
    assert d["agent"] == "claude_code"
    assert d["status"] == "WAITING_FOR_INPUT"
    assert d["cache_health"]["is_expired"] is False


def test_local_and_free_models_cost_zero() -> None:
    tb = TokenBreakdown(input_tokens=500_000, output_tokens=100_000)
    assert estimate_cost("ollama/qwen38-128k:latest", tb) == 0.0
    assert estimate_cost("callbrace/gemma3:12b", tb) == 0.0
    assert estimate_cost("opencode/deepseek-v4.1-flash-free", tb) == 0.0
    assert estimate_cost("qwen2.5-coder:14b", tb) == 0.0
    assert estimate_cost("qwen3:8b", tb) == 0.0
    assert estimate_cost("custom-model", tb, provider="ollama") == 0.0
    assert estimate_cost("claude-sonnet-4-5", tb) > 0.0
