"""Typed data models for ctxhud snapshots and diagnostics."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from ctxhud import __version__


class AgentKind(str, Enum):
    """Supported cloud coding agent kinds."""

    CLAUDE_CODE = "claude_code"
    CODEX = "codex"
    GEMINI_CLI = "gemini_cli"
    OPENCODE = "opencode"
    CURSOR = "cursor"


class SessionStatus(str, Enum):
    """Normalized runtime state of an agent session."""

    RUNNING = "RUNNING"
    WAITING_FOR_INPUT = "WAITING_FOR_INPUT"
    LOOPING = "LOOPING"
    IDLE = "IDLE"
    ERROR = "ERROR"


@dataclass(slots=True)
class TokenBreakdown:
    """Detailed token accounting for a session or turn."""

    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_5m_tokens: int = 0
    cache_write_1h_tokens: int = 0

    @property
    def cache_write_tokens(self) -> int:
        return self.cache_write_5m_tokens + self.cache_write_1h_tokens

    @property
    def total_input_effective(self) -> int:
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens

    @property
    def total_tokens(self) -> int:
        return self.total_input_effective + self.output_tokens + self.reasoning_tokens

    @property
    def cache_hit_ratio(self) -> float:
        denom = self.input_tokens + self.cache_read_tokens + self.cache_write_tokens
        if denom <= 0:
            return 0.0
        return max(0.0, min(1.0, self.cache_read_tokens / denom))

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_5m_tokens": self.cache_write_5m_tokens,
            "cache_write_1h_tokens": self.cache_write_1h_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "total_tokens": self.total_tokens,
            "cache_hit_ratio": round(self.cache_hit_ratio, 4),
        }


@dataclass(slots=True)
class ContextAttribution:
    """Estimated token attribution across major prompt buckets."""

    system_instructions: int = 0
    mcp_schemas: int = 0
    tool_outputs: int = 0
    conversation: int = 0
    reasoning: int = 0
    cache_reuse: int = 0

    @property
    def total_prompt_tokens(self) -> int:
        return (
            self.system_instructions
            + self.mcp_schemas
            + self.tool_outputs
            + self.conversation
            + self.reasoning
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "system_instructions": self.system_instructions,
            "mcp_schemas": self.mcp_schemas,
            "tool_outputs": self.tool_outputs,
            "conversation": self.conversation,
            "reasoning": self.reasoning,
            "cache_reuse": self.cache_reuse,
            "total_prompt_tokens": self.total_prompt_tokens,
        }


@dataclass(slots=True)
class CacheHealth:
    """Prompt cache TTL state and Cache Doctor diagnostics."""

    ttl_tier: str = "5m"
    ttl_seconds: int = 300
    remaining_seconds: int = 0
    hit_ratio: float = 0.0
    miss_ratio: float = 0.0
    diagnosis: str | None = None
    hint: str | None = None

    @property
    def is_expired(self) -> bool:
        return self.remaining_seconds <= 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ttl_tier": self.ttl_tier,
            "ttl_seconds": self.ttl_seconds,
            "remaining_seconds": self.remaining_seconds,
            "hit_ratio": round(self.hit_ratio, 4),
            "miss_ratio": round(self.miss_ratio, 4),
            "is_expired": self.is_expired,
            "diagnosis": self.diagnosis,
            "hint": self.hint,
        }


@dataclass(slots=True)
class LoopAlert:
    """Detected runaway tool-call loop or rapid repeat read."""

    session_id: str
    pattern: str
    tool_name: str
    repeat_count: int
    signature: str
    severity: str = "WARNING"
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "pattern": self.pattern,
            "tool_name": self.tool_name,
            "repeat_count": self.repeat_count,
            "signature": self.signature,
            "severity": self.severity,
            "message": self.message,
        }


@dataclass(slots=True)
class SessionSnapshot:
    """Unified snapshot of a single cloud coding agent session."""

    session_id: str
    agent: AgentKind
    model: str
    status: SessionStatus
    project: str = ""
    source_path: str = ""
    parent_session_id: str | None = None
    is_subagent: bool = False
    context_used_tokens: int = 0
    context_window_tokens: int = 200_000
    compaction_threshold_tokens: int = 160_000
    tokens: TokenBreakdown = field(default_factory=TokenBreakdown)
    attribution: ContextAttribution = field(default_factory=ContextAttribution)
    cache_health: CacheHealth = field(default_factory=CacheHealth)
    estimated_cost_usd: float = 0.0
    turns: int = 0
    last_activity_ts: float = 0.0
    status_reason: str = ""
    pending_tool: str | None = None
    loop_alerts: list[LoopAlert] = field(default_factory=list)
    events_meta: dict[str, Any] = field(default_factory=dict)

    @property
    def context_pct(self) -> float:
        if self.context_window_tokens <= 0:
            return 0.0
        return max(0.0, min(100.0, (self.context_used_tokens / self.context_window_tokens) * 100.0))

    @property
    def tokens_to_compact(self) -> int:
        return max(0, self.compaction_threshold_tokens - self.context_used_tokens)

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "agent": self.agent.value,
            "model": self.model,
            "status": self.status.value,
            "project": self.project,
            "source_path": self.source_path,
            "parent_session_id": self.parent_session_id,
            "is_subagent": self.is_subagent,
            "context_used_tokens": self.context_used_tokens,
            "context_window_tokens": self.context_window_tokens,
            "context_pct": round(self.context_pct, 2),
            "compaction_threshold_tokens": self.compaction_threshold_tokens,
            "tokens_to_compact": self.tokens_to_compact,
            "tokens": self.tokens.to_dict(),
            "attribution": self.attribution.to_dict(),
            "cache_health": self.cache_health.to_dict(),
            "estimated_cost_usd": round(self.estimated_cost_usd, 6),
            "turns": self.turns,
            "last_activity_ts": self.last_activity_ts,
            "status_reason": self.status_reason,
            "pending_tool": self.pending_tool,
            "loop_alerts": [alert.to_dict() for alert in self.loop_alerts],
            "events_meta": self.events_meta,
        }


@dataclass(slots=True)
class LocalModelSnapshot:
    """Snapshot of a loaded local LLM runtime (Ollama, llama.cpp, vLLM)."""

    backend: str
    endpoint: str
    model: str
    vram_used_mb: float = 0.0
    vram_total_mb: float = 0.0
    ram_offload_mb: float = 0.0
    kv_cache_pct: float = 0.0
    prefix_cache_hit_ratio: float | None = None
    active_slots: int = 0
    total_slots: int = 0
    context_length: int = 0
    partial_cpu_offload: bool = False
    warning: str | None = None

    @property
    def vram_pct(self) -> float:
        if self.vram_total_mb <= 0:
            return 0.0
        return max(0.0, min(100.0, (self.vram_used_mb / self.vram_total_mb) * 100.0))

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "endpoint": self.endpoint,
            "model": self.model,
            "vram_used_mb": round(self.vram_used_mb, 1),
            "vram_total_mb": round(self.vram_total_mb, 1),
            "vram_pct": round(self.vram_pct, 2),
            "ram_offload_mb": round(self.ram_offload_mb, 1),
            "kv_cache_pct": round(self.kv_cache_pct, 2),
            "prefix_cache_hit_ratio": (
                round(self.prefix_cache_hit_ratio, 4)
                if self.prefix_cache_hit_ratio is not None
                else None
            ),
            "active_slots": self.active_slots,
            "total_slots": self.total_slots,
            "context_length": self.context_length,
            "partial_cpu_offload": self.partial_cpu_offload,
            "warning": self.warning,
        }


@dataclass(slots=True)
class McpServerAudit:
    """Audit result for a configured MCP server."""

    source_agent: str
    config_path: str
    server_name: str
    command: str = ""
    tool_count: int = 0
    estimated_schema_tokens: int = 0
    bloat_warning: bool = False
    tool_limit_warning: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_agent": self.source_agent,
            "config_path": self.config_path,
            "server_name": self.server_name,
            "command": self.command,
            "tool_count": self.tool_count,
            "estimated_schema_tokens": self.estimated_schema_tokens,
            "bloat_warning": self.bloat_warning,
            "tool_limit_warning": self.tool_limit_warning,
            "warnings": list(self.warnings),
        }


@dataclass(slots=True)
class HudSnapshot:
    """Top-level HUD snapshot rendered by TUI, JSON CLI, and flamegraph."""

    generated_at: float
    sessions: list[SessionSnapshot] = field(default_factory=list)
    local_models: list[LocalModelSnapshot] = field(default_factory=list)
    mcp_audits: list[McpServerAudit] = field(default_factory=list)
    radar_alerts: list[LoopAlert] = field(default_factory=list)
    demo_mode: bool = False
    version: str = __version__

    @property
    def total_cost_usd(self) -> float:
        return sum(s.estimated_cost_usd for s in self.sessions)

    @property
    def total_mcp_bloat_tokens(self) -> int:
        return sum(m.estimated_schema_tokens for m in self.mcp_audits)

    @property
    def waiting_count(self) -> int:
        return sum(1 for s in self.sessions if s.status == SessionStatus.WAITING_FOR_INPUT)

    @property
    def looping_count(self) -> int:
        return sum(1 for s in self.sessions if s.status == SessionStatus.LOOPING)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "generated_at": self.generated_at,
            "demo_mode": self.demo_mode,
            "summary": {
                "session_count": len(self.sessions),
                "local_model_count": len(self.local_models),
                "waiting_count": self.waiting_count,
                "looping_count": self.looping_count,
                "total_cost_usd": round(self.total_cost_usd, 6),
                "total_mcp_bloat_tokens": self.total_mcp_bloat_tokens,
                "radar_alert_count": len(self.radar_alerts),
            },
            "sessions": [s.to_dict() for s in self.sessions],
            "local_models": [m.to_dict() for m in self.local_models],
            "mcp_audits": [m.to_dict() for m in self.mcp_audits],
            "radar_alerts": [a.to_dict() for a in self.radar_alerts],
        }
