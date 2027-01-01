"""Agent and local LLM adapters for ctxhud."""

from __future__ import annotations

from ctxhud.adapters.claude_code import ClaudeCodeAdapter
from ctxhud.adapters.codex import CodexAdapter
from ctxhud.adapters.cursor import CursorAdapter
from ctxhud.adapters.gemini_cli import GeminiCliAdapter
from ctxhud.adapters.local_llm import LocalLlmAdapter, validate_loopback_url
from ctxhud.adapters.opencode import OpenCodeAdapter

__all__ = [
    "ClaudeCodeAdapter",
    "CodexAdapter",
    "CursorAdapter",
    "GeminiCliAdapter",
    "LocalLlmAdapter",
    "OpenCodeAdapter",
    "validate_loopback_url",
]
