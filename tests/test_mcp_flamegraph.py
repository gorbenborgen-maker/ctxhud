"""Tests for MCP Schema Audit and Flamegraph HTML/SVG XSS escaping."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

from ctxhud.demo import build_demo_snapshot
from ctxhud.flamegraph import (
    _prompt_frames,
    render_flamegraph_html,
    render_flamegraph_svg,
    write_flamegraph,
)
from ctxhud.mcp_audit import DEFAULT_BASE_SERVER_TOKENS, _estimate_server_tokens, audit_mcp_configs


def test_mcp_audit_flags_bloat_and_tool_limit(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    codex_dir = home / ".codex"
    codex_dir.mkdir()

    (home / ".claude.json").write_text(
        json.dumps({
            "mcpServers": {
                "giant-server": {
                    "command": "npx",
                    "args": ["giant-mcp"],
                    "toolCount": 120,
                }
            }
        }),
        encoding="utf-8",
    )
    (codex_dir / "config.toml").write_text(
        '[mcp_servers.docs]\ncommand = "uvx"\nargs = ["docs-mcp", "--port", "9000"]\n',
        encoding="utf-8",
    )
    # Malformed config files should be skipped cleanly without raising.
    (home / ".cursor").mkdir()
    (home / ".cursor" / "mcp.json").write_text("{not-valid-json", encoding="utf-8")

    audits = audit_mcp_configs(home_dir=home, cwd=tmp_path)
    by_name = {a.server_name: a for a in audits}
    assert "giant-server" in by_name
    assert by_name["giant-server"].bloat_warning is True
    assert by_name["giant-server"].tool_limit_warning is True
    assert "docs" in by_name
    assert by_name["docs"].command == "uvx docs-mcp --port 9000"


def test_mcp_audit_exact_token_math_and_malformed_toml(tmp_path: Path) -> None:
    small_cfg = {"command": "uvx", "args": ["mini"]}
    count, tok = _estimate_server_tokens(small_cfg)
    assert count == 0
    assert tok == DEFAULT_BASE_SERVER_TOKENS

    large_cfg = {"command": "npx", "description": "x" * 16_000}
    raw_chars = len(json.dumps(large_cfg))
    count2, tok2 = _estimate_server_tokens(large_cfg)
    assert count2 == 0
    assert tok2 == raw_chars // 4

    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "config.toml").write_text("[broken toml ==", encoding="utf-8")
    assert audit_mcp_configs(home_dir=home, cwd=tmp_path) == []


def test_flamegraph_html_and_svg_escape_xss_and_valid_xml(tmp_path: Path) -> None:
    snap = build_demo_snapshot()
    snap.sessions[0].session_id = 'sess&1"\'<script><!--'
    snap.sessions[0].project = '<script>alert("xss")</script>'
    snap.sessions[0].cache_health.hint = '<img src=x onerror=alert(1)>'

    # Ensure cache_reuse is excluded from stacked prompt frames.
    keys = {f["key"] for f in _prompt_frames(snap.sessions[0])}
    assert "cache_reuse" not in keys

    html_out = render_flamegraph_html(snap)
    assert '<script>alert("xss")</script>' not in html_out
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in html_out
    assert "<img src=x" not in html_out
    assert 'preserveAspectRatio="none"' not in html_out
    assert "<!--" not in html_out.split("<script>")[1].split("</script>")[0]
    assert "&amp;amp;" not in html_out  # no double-escaping of session_id in JSON

    svg_out = render_flamegraph_svg(snap)
    assert svg_out.startswith("<svg ")
    assert "<script>" not in svg_out
    assert "<clipPath" in svg_out
    assert "Cache Hit:" in svg_out
    assert "System / Instructions" in svg_out
    root = ET.fromstring(svg_out)
    assert root.tag.endswith("svg")

    out_file = write_flamegraph(snap, tmp_path / "fg.html", fmt="html")
    assert out_file.is_file()
