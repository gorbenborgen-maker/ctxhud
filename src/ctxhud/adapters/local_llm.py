"""Loopback-only local LLM runtime adapter (Ollama, llama.cpp, vLLM)."""

from __future__ import annotations

import contextlib
import ipaddress
import json
import math
import re
import socket
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from ctxhud.adapters.base import safe_int
from ctxhud.models import LocalModelSnapshot

_ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_PROM_LINE_RE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{[^}]*\})?\s+([+-]?[0-9]*\.?[0-9]+(?:[eE][+-]?[0-9]+)?)$")
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Disable HTTP redirects for loopback local LLM probes."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise ValueError("Redirects are disabled for local LLM probes")


def validate_loopback_url(url: str) -> str:
    """Validate that ``url`` targets strictly a loopback host.

    Raises ``ValueError`` for any non-loopback host, non-http(s) scheme,
    embedded credentials, or missing host.
    """
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme for local LLM probe: {parsed.scheme!r}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"Refusing local LLM endpoint with embedded credentials: {url!r}")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError(f"Missing host in local LLM endpoint: {url!r}")

    if host == "localhost":
        try:
            infos = socket.getaddrinfo(host, parsed.port or 80, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ValueError(f"Failed to resolve localhost for local LLM endpoint: {url!r}") from exc
        if not infos:
            raise ValueError(f"Empty DNS resolution for localhost: {url!r}")
        for info in infos:
            ip_str = info[4][0]
            try:
                if not ipaddress.ip_address(ip_str).is_loopback:
                    raise ValueError(f"Refusing localhost resolving to non-loopback IP {ip_str!r}")
            except ValueError as exc:
                raise ValueError(f"Refusing invalid resolved IP {ip_str!r}") from exc
        return url.rstrip("/")

    if host in _ALLOWED_LOOPBACK_HOSTS:
        return url.rstrip("/")

    try:
        ip = ipaddress.ip_address(host)
        if ip.is_loopback:
            return url.rstrip("/")
    except ValueError:
        pass

    raise ValueError(f"Refusing non-loopback local LLM endpoint: {url!r} (host={host!r})")


def _fetch_text(url: str, timeout: float = 0.75) -> str | None:
    safe_url = validate_loopback_url(url)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())
    req = urllib.request.Request(safe_url, method="GET")
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError(f"Local LLM response exceeded {MAX_RESPONSE_BYTES} bytes")
            return raw.decode("utf-8", errors="replace")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def _probe_nvidia_smi() -> tuple[float, float] | None:
    """Optionally cross-check real GPU VRAM usage via nvidia-smi (argv list, no shell)."""
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    first = proc.stdout.strip().splitlines()[0]
    parts = [p.strip() for p in first.split(",")]
    if len(parts) < 2:
        return None
    try:
        used, total = float(parts[0]), float(parts[1])
    except ValueError:
        return None
    if not (math.isfinite(used) and math.isfinite(total) and used >= 0 and total >= 0):
        return None
    return used, total


def parse_ollama_ps(
    payload: Any,
    endpoint: str = "http://127.0.0.1:11434",
    gpu_vram: tuple[float, float] | None = None,
) -> list[LocalModelSnapshot]:
    """Parse Ollama ``/api/ps`` response into LocalModelSnapshot objects."""
    if not isinstance(payload, dict):
        return []
    models = payload.get("models")
    if not isinstance(models, list):
        return []

    snapshots: list[LocalModelSnapshot] = []
    for entry in models:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or entry.get("model") or "ollama-model")
        size_bytes = float(safe_int(entry.get("size")))
        vram_bytes = float(safe_int(entry.get("size_vram")))
        vram_mb = vram_bytes / (1024 * 1024)
        total_mb = size_bytes / (1024 * 1024)
        ram_offload_mb = max(0.0, total_mb - vram_mb)
        partial_cpu = ram_offload_mb > 64.0
        warning = (
            f"Partial CPU offload: {ram_offload_mb:.0f} MB in system RAM"
            if partial_cpu
            else None
        )

        vram_total_mb = gpu_vram[1] if gpu_vram else total_mb
        vram_used_mb = vram_mb if vram_mb > 0 else (gpu_vram[0] if gpu_vram else 0.0)
        ctx_len = safe_int(entry.get("context_length"))

        snapshots.append(
            LocalModelSnapshot(
                backend="ollama",
                endpoint=endpoint,
                model=name,
                vram_used_mb=vram_used_mb,
                vram_total_mb=vram_total_mb,
                ram_offload_mb=ram_offload_mb,
                kv_cache_pct=0.0,
                context_length=ctx_len,
                partial_cpu_offload=partial_cpu,
                warning=warning,
            )
        )
    return snapshots


def parse_llamacpp_status(
    slots_payload: list[dict[str, Any]],
    props_payload: dict[str, Any] | None = None,
    endpoint: str = "http://127.0.0.1:8080",
) -> list[LocalModelSnapshot]:
    """Parse llama.cpp ``/slots`` and optional ``/props`` responses."""
    total_slots = len(slots_payload)
    active_slots = sum(1 for s in slots_payload if isinstance(s, dict) and s.get("is_processing"))
    n_ctx_total = 0
    n_used_total = 0
    for s in slots_payload:
        if not isinstance(s, dict):
            continue
        n_ctx = safe_int(s.get("n_ctx"))
        n_ctx_total += n_ctx
        next_tok = s.get("next_token")
        raw_past = s.get("n_past")
        if raw_past is None and isinstance(next_tok, dict):
            raw_past = next_tok.get("n_decoded")
        n_past = safe_int(raw_past)
        n_used_total += min(n_ctx, n_past)

    kv_pct = (n_used_total / n_ctx_total * 100.0) if n_ctx_total > 0 else 0.0
    model = "llama.cpp"
    if isinstance(props_payload, dict):
        dgs = props_payload.get("default_generation_settings")
        dgs_model = dgs.get("model") if isinstance(dgs, dict) else None
        model = str(props_payload.get("model_alias") or dgs_model or model)

    return [
        LocalModelSnapshot(
            backend="llama.cpp",
            endpoint=endpoint,
            model=model,
            kv_cache_pct=kv_pct,
            active_slots=active_slots,
            total_slots=total_slots,
            context_length=n_ctx_total,
        )
    ]


def parse_vllm_metrics(
    metrics_text: str,
    endpoint: str = "http://127.0.0.1:8000",
    prev_hits: float | None = None,
    prev_queries: float | None = None,
) -> tuple[list[LocalModelSnapshot], dict[str, float]]:
    """Parse vLLM Prometheus ``/metrics`` text.

    Supports both ``vllm:kv_cache_usage_perc`` and deprecated ``vllm:gpu_cache_usage_perc``,
    and computes delta prefix-cache hit ratio from hits/queries counters.
    """
    values: dict[str, float] = {}
    for line in metrics_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = _PROM_LINE_RE.match(stripped)
        if not m:
            continue
        metric_name, num_str = m.group(1), m.group(2)
        try:
            fval = float(num_str)
        except (ValueError, OverflowError):
            continue
        if math.isfinite(fval):
            values[metric_name] = fval

    kv_raw = values.get("vllm:kv_cache_usage_perc")
    if kv_raw is None:
        kv_raw = values.get("vllm:gpu_cache_usage_perc")
    kv_pct = max(0.0, min(100.0, (kv_raw or 0.0) * 100.0))

    hits = values.get("vllm:prefix_cache_hits", values.get("vllm:prefix_cache_hits_total"))
    queries = values.get("vllm:prefix_cache_queries", values.get("vllm:prefix_cache_queries_total"))
    prefix_ratio: float | None = None
    if hits is not None and queries is not None:
        if prev_hits is not None and prev_queries is not None and queries >= prev_queries and hits >= prev_hits:
            dq = queries - prev_queries
            dh = hits - prev_hits
            prefix_ratio = (dh / dq) if dq > 0 else 0.0
        elif queries > 0:
            prefix_ratio = hits / queries
        if prefix_ratio is not None:
            prefix_ratio = max(0.0, min(1.0, prefix_ratio)) if math.isfinite(prefix_ratio) else 0.0

    active = safe_int(values.get("vllm:num_requests_running", 0.0))
    waiting = safe_int(values.get("vllm:num_requests_waiting", 0.0))
    warning = f"{waiting} request(s) queued" if waiting > 0 else None

    snap = LocalModelSnapshot(
        backend="vllm",
        endpoint=endpoint,
        model="vllm-served",
        kv_cache_pct=kv_pct,
        prefix_cache_hit_ratio=prefix_ratio,
        active_slots=active,
        total_slots=active + waiting,
        warning=warning,
    )
    state = {}
    if hits is not None:
        state["hits"] = hits
    if queries is not None:
        state["queries"] = queries
    return [snap], state


class LocalLlmAdapter:
    """Probes loopback-only Ollama, llama.cpp, and vLLM endpoints."""

    def __init__(
        self,
        ollama_url: str = "http://127.0.0.1:11434",
        llamacpp_url: str = "http://127.0.0.1:8080",
        vllm_url: str = "http://127.0.0.1:8000",
        timeout: float = 0.6,
        check_nvidia_smi: bool = True,
    ) -> None:
        self.ollama_url = validate_loopback_url(ollama_url)
        self.llamacpp_url = validate_loopback_url(llamacpp_url)
        self.vllm_url = validate_loopback_url(vllm_url)
        self.timeout = timeout
        self.check_nvidia_smi = check_nvidia_smi
        self._vllm_prev: dict[str, float] = {}

    def scan(self) -> list[LocalModelSnapshot]:
        results: list[LocalModelSnapshot] = []

        # Ollama (only invoke nvidia-smi if Ollama actually returns models)
        ollama_raw = _fetch_text(f"{self.ollama_url}/api/ps", timeout=self.timeout)
        if ollama_raw:
            with contextlib.suppress(json.JSONDecodeError, RecursionError, ValueError):
                ollama_payload = json.loads(ollama_raw)
                ollama_models = parse_ollama_ps(ollama_payload, endpoint=self.ollama_url, gpu_vram=None)
                if ollama_models and self.check_nvidia_smi:
                    gpu_vram = _probe_nvidia_smi()
                    if gpu_vram is not None:
                        ollama_models = parse_ollama_ps(ollama_payload, endpoint=self.ollama_url, gpu_vram=gpu_vram)
                results.extend(ollama_models)

        # llama.cpp
        slots_raw = _fetch_text(f"{self.llamacpp_url}/slots", timeout=self.timeout)
        if slots_raw:
            try:
                slots = json.loads(slots_raw)
                props_raw = _fetch_text(f"{self.llamacpp_url}/props", timeout=self.timeout)
                props = json.loads(props_raw) if props_raw else None
                if isinstance(slots, list):
                    results.extend(parse_llamacpp_status(slots, props_payload=props, endpoint=self.llamacpp_url))
            except (json.JSONDecodeError, RecursionError, ValueError):
                pass

        # vLLM
        vllm_raw = _fetch_text(f"{self.vllm_url}/metrics", timeout=self.timeout)
        if vllm_raw:
            snaps, state = parse_vllm_metrics(
                vllm_raw,
                endpoint=self.vllm_url,
                prev_hits=self._vllm_prev.get("hits"),
                prev_queries=self._vllm_prev.get("queries"),
            )
            self._vllm_prev = state
            results.extend(snaps)

        return results
