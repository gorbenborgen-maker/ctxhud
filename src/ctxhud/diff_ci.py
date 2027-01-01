"""Session comparison (`ctxhud diff`) and CI budget gate (`ctxhud ci`)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from ctxhud.adapters.base import sanitize_terminal_text
from ctxhud.models import HudSnapshot, SessionSnapshot


def find_session(snapshot: HudSnapshot, identifier: str) -> SessionSnapshot | None:
    """Resolve a session by exact ID, prefix, or project name."""
    target = identifier.strip().lower()
    for s in snapshot.sessions:
        if s.session_id.lower() == target:
            return s
    for s in snapshot.sessions:
        if s.session_id.lower().startswith(target) or s.project.lower() == target:
            return s
    return None


def diff_sessions(a: SessionSnapshot, b: SessionSnapshot) -> dict[str, Any]:
    """Compare two sessions across context, tokens, cost, cache, and loops."""
    return {
        "session_a": a.session_id,
        "session_b": b.session_id,
        "agent_a": a.agent.value,
        "agent_b": b.agent.value,
        "model_a": a.model,
        "model_b": b.model,
        "context_used_delta": b.context_used_tokens - a.context_used_tokens,
        "context_pct_delta": round(b.context_pct - a.context_pct, 2),
        "total_tokens_delta": b.tokens.total_tokens - a.tokens.total_tokens,
        "cost_usd_delta": round(b.estimated_cost_usd - a.estimated_cost_usd, 6),
        "cache_hit_ratio_delta": round(b.cache_health.hit_ratio - a.cache_health.hit_ratio, 4),
        "loop_alerts_delta": len(b.loop_alerts) - len(a.loop_alerts),
        "turns_delta": b.turns - a.turns,
    }


def format_diff_table(diff: dict[str, Any]) -> str:
    """Format a session diff dictionary as aligned plain text."""
    sa = sanitize_terminal_text(diff["session_a"])
    sb = sanitize_terminal_text(diff["session_b"])
    aa = sanitize_terminal_text(diff["agent_a"])
    ab = sanitize_terminal_text(diff["agent_b"])
    ma = sanitize_terminal_text(diff["model_a"])
    mb = sanitize_terminal_text(diff["model_b"])
    lines = [
        f"Diff: {sa} ({aa}/{ma}) -> {sb} ({ab}/{mb})",
        f"  context_used:   {diff['context_used_delta']:+,} tokens ({diff['context_pct_delta']:+.2f}%)",
        f"  total_tokens:   {diff['total_tokens_delta']:+,}",
        f"  estimated_cost: ${diff['cost_usd_delta']:+.4f}",
        f"  cache_hit_rate: {diff['cache_hit_ratio_delta'] * 100:+.2f}%",
        f"  loop_alerts:    {diff['loop_alerts_delta']:+d}",
        f"  turns:          {diff['turns_delta']:+d}",
    ]
    return "\n".join(lines)


@dataclass(slots=True)
class CiBudgets:
    """Configurable budget thresholds for `ctxhud ci`."""

    max_ctx_pct: float | None = None
    max_cost: float | None = None
    max_cache_miss_ratio: float | None = None
    max_mcp_bloat: int | None = None
    max_loops: int | None = None


@dataclass(slots=True)
class CiResult:
    """Evaluation result from CI budget gating."""

    passed: bool
    violations: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "violations": list(self.violations),
            "metrics": dict(self.metrics),
        }


def evaluate_ci_budgets(snapshot: HudSnapshot, budgets: CiBudgets) -> CiResult:
    """Evaluate a HudSnapshot against configured CI budget thresholds."""
    max_ctx = max((s.context_pct for s in snapshot.sessions), default=0.0)
    total_cost = snapshot.total_cost_usd
    max_miss = max((s.cache_health.miss_ratio for s in snapshot.sessions), default=0.0)
    mcp_bloat = snapshot.total_mcp_bloat_tokens
    loop_count = sum(len(s.loop_alerts) for s in snapshot.sessions)

    violations: list[str] = []
    if not math.isfinite(max_ctx):
        violations.append(f"max_ctx_pct is non-finite: {max_ctx!r}")
    elif budgets.max_ctx_pct is not None and max_ctx > budgets.max_ctx_pct:
        violations.append(f"max_ctx_pct exceeded: {max_ctx:.1f}% > {budgets.max_ctx_pct:.1f}%")

    if not math.isfinite(total_cost):
        violations.append(f"total_cost_usd is non-finite: {total_cost!r}")
    elif budgets.max_cost is not None and total_cost > budgets.max_cost:
        violations.append(f"max_cost exceeded: ${total_cost:.4f} > ${budgets.max_cost:.4f}")

    if not math.isfinite(max_miss):
        violations.append(f"max_cache_miss_ratio is non-finite: {max_miss!r}")
    elif budgets.max_cache_miss_ratio is not None and max_miss > budgets.max_cache_miss_ratio:
        violations.append(f"max_cache_miss_ratio exceeded: {max_miss:.3f} > {budgets.max_cache_miss_ratio:.3f}")

    if budgets.max_mcp_bloat is not None and mcp_bloat > budgets.max_mcp_bloat:
        violations.append(f"max_mcp_bloat exceeded: {mcp_bloat:,} > {budgets.max_mcp_bloat:,} tokens")
    if budgets.max_loops is not None and loop_count > budgets.max_loops:
        violations.append(f"max_loops exceeded: {loop_count} > {budgets.max_loops}")

    return CiResult(
        passed=len(violations) == 0,
        violations=violations,
        metrics={
            "max_ctx_pct": round(max_ctx, 2) if math.isfinite(max_ctx) else str(max_ctx),
            "total_cost_usd": round(total_cost, 6) if math.isfinite(total_cost) else str(total_cost),
            "max_cache_miss_ratio": round(max_miss, 4) if math.isfinite(max_miss) else str(max_miss),
            "total_mcp_bloat_tokens": mcp_bloat,
            "loop_count": loop_count,
        },
    )
