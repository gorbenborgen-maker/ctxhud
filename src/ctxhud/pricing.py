"""Offline model catalog and token cost estimator (USD per 1M tokens)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ctxhud.models import TokenBreakdown

_LOCAL_PROVIDERS = frozenset({
    "ollama",
    "callbrace",
    "lmstudio",
    "vllm",
    "llama.cpp",
    "llamacpp",
    "local",
    "converse-local",
})

_LOCAL_MODEL_TAG_RE = re.compile(
    r"(:latest|:\d+(?:\.\d+)?b(?:-[a-z0-9_.-]+)?|:q\d[a-z0-9_.-]*|-iq\d[a-z0-9_.-]*)$",
    re.IGNORECASE,
)


def is_local_or_free_model(model_name: str, provider: str = "") -> bool:
    """Return True if the model is served locally or explicitly free-tier."""
    prov = provider.strip().lower()
    if prov in _LOCAL_PROVIDERS:
        return True
    norm = (model_name or "").strip().lower()
    if not norm:
        return False
    if "/" in norm:
        prefix, base = norm.split("/", 1)
        if prefix in _LOCAL_PROVIDERS:
            return True
    else:
        base = norm
    if base.endswith("-free") or base.endswith(":free"):
        return True
    return bool(_LOCAL_MODEL_TAG_RE.search(base))




@dataclass(frozen=True, slots=True)
class ModelSpec:
    """Pricing and context window specification for a model."""

    name: str
    context_window: int
    compaction_threshold: int
    input_per_m: float
    output_per_m: float
    cache_read_per_m: float
    cache_write_5m_per_m: float
    cache_write_1h_per_m: float


# Offline catalog: Claude 4/3.7/3.5, GPT-5/o3/o4/4.1/Codex, Gemini 2.5/3.0, DeepSeek, Qwen.
MODEL_CATALOG: dict[str, ModelSpec] = {
    # Claude 4 family
    "claude-opus-4-1": ModelSpec("claude-opus-4-1", 200_000, 160_000, 15.00, 75.00, 1.50, 18.75, 30.00),
    "claude-opus-4": ModelSpec("claude-opus-4", 200_000, 160_000, 15.00, 75.00, 1.50, 18.75, 30.00),
    "claude-sonnet-4-5": ModelSpec("claude-sonnet-4-5", 200_000, 160_000, 3.00, 15.00, 0.30, 3.75, 6.00),
    "claude-sonnet-4": ModelSpec("claude-sonnet-4", 200_000, 160_000, 3.00, 15.00, 0.30, 3.75, 6.00),
    "claude-haiku-4-5": ModelSpec("claude-haiku-4-5", 200_000, 160_000, 1.00, 5.00, 0.10, 1.25, 2.00),
    # Claude 3.7 / 3.5 family
    "claude-3-7-sonnet": ModelSpec("claude-3-7-sonnet", 200_000, 160_000, 3.00, 15.00, 0.30, 3.75, 6.00),
    "claude-3-5-sonnet": ModelSpec("claude-3-5-sonnet", 200_000, 160_000, 3.00, 15.00, 0.30, 3.75, 6.00),
    "claude-3-5-haiku": ModelSpec("claude-3-5-haiku", 200_000, 160_000, 0.80, 4.00, 0.08, 1.00, 1.60),
    # OpenAI GPT-5 / o3 / o4 / 4.1 / Codex
    "gpt-5-codex": ModelSpec("gpt-5-codex", 400_000, 320_000, 1.25, 10.00, 0.125, 1.25, 1.25),
    "gpt-5-mini": ModelSpec("gpt-5-mini", 400_000, 320_000, 0.25, 2.00, 0.025, 0.25, 0.25),
    "gpt-5": ModelSpec("gpt-5", 400_000, 320_000, 1.25, 10.00, 0.125, 1.25, 1.25),
    "codex-mini": ModelSpec("codex-mini", 200_000, 160_000, 1.50, 6.00, 0.375, 1.50, 1.50),
    "o4-mini": ModelSpec("o4-mini", 200_000, 160_000, 1.10, 4.40, 0.275, 1.10, 1.10),
    "o3-pro": ModelSpec("o3-pro", 200_000, 160_000, 20.00, 80.00, 5.00, 20.00, 20.00),
    "o3": ModelSpec("o3", 200_000, 160_000, 2.00, 8.00, 0.50, 2.00, 2.00),
    "gpt-4.1-mini": ModelSpec("gpt-4.1-mini", 1_047_576, 840_000, 0.40, 1.60, 0.10, 0.40, 0.40),
    "gpt-4.1": ModelSpec("gpt-4.1", 1_047_576, 840_000, 2.00, 8.00, 0.50, 2.00, 2.00),
    # Google Gemini 3.0 / 2.5
    "gemini-3.0-pro": ModelSpec("gemini-3.0-pro", 1_048_576, 840_000, 1.50, 12.00, 0.375, 1.50, 1.50),
    "gemini-3.0-flash": ModelSpec("gemini-3.0-flash", 1_048_576, 840_000, 0.35, 2.80, 0.0875, 0.35, 0.35),
    "gemini-2.5-pro": ModelSpec("gemini-2.5-pro", 1_048_576, 840_000, 1.25, 10.00, 0.3125, 1.25, 1.25),
    "gemini-2.5-flash": ModelSpec("gemini-2.5-flash", 1_048_576, 840_000, 0.30, 2.50, 0.075, 0.30, 0.30),
    # DeepSeek
    "deepseek-r1": ModelSpec("deepseek-r1", 128_000, 102_400, 0.55, 2.19, 0.14, 0.55, 0.55),
    "deepseek-v3": ModelSpec("deepseek-v3", 128_000, 102_400, 0.27, 1.10, 0.07, 0.27, 0.27),
    "deepseek-chat": ModelSpec("deepseek-chat", 128_000, 102_400, 0.27, 1.10, 0.07, 0.27, 0.27),
    "deepseek-reasoner": ModelSpec("deepseek-reasoner", 128_000, 102_400, 0.55, 2.19, 0.14, 0.55, 0.55),
    # Qwen
    "qwen3-coder": ModelSpec("qwen3-coder", 262_144, 210_000, 0.30, 1.20, 0.075, 0.30, 0.30),
    "qwen3-235b": ModelSpec("qwen3-235b", 131_072, 104_857, 0.25, 1.00, 0.06, 0.25, 0.25),
    "qwen2.5-coder": ModelSpec("qwen2.5-coder", 131_072, 104_857, 0.20, 0.60, 0.05, 0.20, 0.20),
}

DEFAULT_MODEL_SPEC = ModelSpec(
    name="unknown",
    context_window=200_000,
    compaction_threshold=160_000,
    input_per_m=3.00,
    output_per_m=15.00,
    cache_read_per_m=0.30,
    cache_write_5m_per_m=3.75,
    cache_write_1h_per_m=6.00,
)


def lookup_model(model_name: str) -> ModelSpec:
    """Resolve a model identifier (including dated or provider-prefixed names)."""
    if not model_name:
        return DEFAULT_MODEL_SPEC
    norm = model_name.strip().lower()
    if "/" in norm:
        norm = norm.split("/", 1)[1]
    if norm in MODEL_CATALOG:
        return MODEL_CATALOG[norm]

    # Match longest known key prefix first (e.g., claude-sonnet-4-5-20250929).
    for key in sorted(MODEL_CATALOG, key=len, reverse=True):
        if norm.startswith(key) or key in norm:
            return MODEL_CATALOG[key]

    return DEFAULT_MODEL_SPEC


def estimate_cost(model_name: str, tokens: TokenBreakdown, provider: str = "") -> float:
    """Estimate USD cost for a TokenBreakdown against the offline model catalog."""
    if is_local_or_free_model(model_name, provider=provider):
        return 0.0
    spec = lookup_model(model_name)
    million = 1_000_000.0
    inp = max(0, tokens.input_tokens)
    out = max(0, tokens.output_tokens)
    reasoning = max(0, tokens.reasoning_tokens)
    cache_read = max(0, tokens.cache_read_tokens)
    cache_w5m = max(0, tokens.cache_write_5m_tokens)
    cache_w1h = max(0, tokens.cache_write_1h_tokens)
    output_total = out + reasoning
    return (
        (inp / million) * spec.input_per_m
        + (output_total / million) * spec.output_per_m
        + (cache_read / million) * spec.cache_read_per_m
        + (cache_w5m / million) * spec.cache_write_5m_per_m
        + (cache_w1h / million) * spec.cache_write_1h_per_m
    )
