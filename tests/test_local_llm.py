"""Tests for local LLM parsers and strict loopback-only URL validation."""

from __future__ import annotations

import pytest

from ctxhud.adapters.local_llm import (
    _NoRedirectHandler,
    parse_llamacpp_status,
    parse_ollama_ps,
    parse_vllm_metrics,
    validate_loopback_url,
)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:11434",
        "http://localhost:8080/",
        "http://[::1]:8000",
    ],
)
def test_validate_loopback_url_allows_loopback(url: str) -> None:
    assert validate_loopback_url(url).startswith("http://")


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.1:11434",
        "https://example.com/api/ps",
        "http://192.168.1.50:8000",
        "ftp://127.0.0.1:11434",
        "http://localhost@evil.com:11434",
        "http://user:pass@127.0.0.1:11434",
    ],
)
def test_validate_loopback_url_rejects_remote(url: str) -> None:
    with pytest.raises(ValueError):
        validate_loopback_url(url)


def test_no_redirect_handler_blocks_redirects() -> None:
    handler = _NoRedirectHandler()
    with pytest.raises(ValueError, match="Redirects are disabled"):
        handler.redirect_request(None, None, 302, "Found", {}, "http://example.com")


def test_parse_ollama_ps_detects_cpu_offload() -> None:
    payload = {
        "models": [
            {
                "name": "qwen3-coder:30b",
                "size": 20 * 1024**3,
                "size_vram": 18 * 1024**3,
                "context_length": 32768,
            }
        ]
    }
    snaps = parse_ollama_ps(payload, gpu_vram=(18432.0, 24576.0))
    assert len(snaps) == 1
    assert snaps[0].partial_cpu_offload is True
    assert snaps[0].warning is not None
    assert "offload" in snaps[0].warning.lower()


def test_parse_llamacpp_status() -> None:
    slots = [
        {"n_ctx": 4096, "n_past": 2048, "is_processing": True},
        {"n_ctx": 4096, "n_past": 0, "is_processing": False},
    ]
    snaps = parse_llamacpp_status(slots, props_payload={"model_alias": "llama-3-8b"})
    assert len(snaps) == 1
    assert snaps[0].model == "llama-3-8b"
    assert snaps[0].active_slots == 1
    assert snaps[0].total_slots == 2
    assert abs(snaps[0].kv_cache_pct - 25.0) < 0.01


def test_parse_vllm_metrics_deprecated_and_delta_prefix_cache() -> None:
    m1 = "\n".join([
        "vllm:gpu_cache_usage_perc 0.55",
        "vllm:prefix_cache_hits 100",
        "vllm:prefix_cache_queries 200",
        "vllm:num_requests_running 2",
        "vllm:num_requests_waiting 1",
    ])
    snaps1, state1 = parse_vllm_metrics(m1)
    assert abs(snaps1[0].kv_cache_pct - 55.0) < 0.01
    assert snaps1[0].prefix_cache_hit_ratio == pytest.approx(0.5)
    assert snaps1[0].warning == "1 request(s) queued"

    m2 = "\n".join([
        "vllm:kv_cache_usage_perc 0.72",
        "vllm:prefix_cache_hits 190",
        "vllm:prefix_cache_queries 300",
        "vllm:num_requests_running 3",
    ])
    snaps2, _ = parse_vllm_metrics(m2, prev_hits=state1["hits"], prev_queries=state1["queries"])
    assert abs(snaps2[0].kv_cache_pct - 72.0) < 0.01
    assert snaps2[0].prefix_cache_hit_ratio == pytest.approx(0.9)
