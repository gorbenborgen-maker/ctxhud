"""Self-contained interactive HTML+CSS+JS Context Flamegraph and standalone SVG card."""

from __future__ import annotations

import html
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from ctxhud.models import HudSnapshot, SessionSnapshot

_XML_INVALID_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

_PROMPT_CATEGORY_COLORS: dict[str, str] = {
    "system_instructions": "#4f8ef7",
    "mcp_schemas": "#f59e0b",
    "tool_outputs": "#ef4444",
    "conversation": "#22c55e",
    "reasoning": "#a855f7",
}

_PROMPT_CATEGORY_LABELS: dict[str, str] = {
    "system_instructions": "System / Instructions",
    "mcp_schemas": "MCP Schemas",
    "tool_outputs": "Tool Outputs",
    "conversation": "Conversation",
    "reasoning": "Reasoning",
}

_CACHE_COLOR = "#06b6d4"


def _esc(value: Any) -> str:
    cleaned = _XML_INVALID_CTRL_RE.sub("", str(value))
    return html.escape(cleaned, quote=True)


def _safe_json_for_script(obj: Any) -> str:
    """Serialize JSON safely for embedding inside an HTML ``<script>`` tag."""
    return (
        json.dumps(obj)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _prompt_frames(session: SessionSnapshot) -> list[dict[str, Any]]:
    """Return non-zero prompt attribution buckets (excluding cache_reuse to avoid double-counting)."""
    attr = session.attribution
    buckets = [
        ("system_instructions", attr.system_instructions),
        ("mcp_schemas", attr.mcp_schemas),
        ("tool_outputs", attr.tool_outputs),
        ("conversation", attr.conversation),
        ("reasoning", attr.reasoning),
    ]
    return [
        {
            "key": key,
            "label": _PROMPT_CATEGORY_LABELS[key],
            "tokens": tokens,
            "color": _PROMPT_CATEGORY_COLORS[key],
        }
        for key, tokens in buckets
        if tokens > 0
    ]


def _fmt_ttl_badge(session: SessionSnapshot) -> str:
    ch = session.cache_health
    if ch.is_expired:
        return f"TTL EXP ({ch.ttl_tier})"
    m, s = divmod(ch.remaining_seconds, 60)
    return f"TTL {m}m{s:02d}s ({ch.ttl_tier})"


def render_flamegraph_html(snapshot: HudSnapshot) -> str:
    """Render a zero-CDN, single-file interactive HTML+CSS+JS Context Flamegraph."""
    payload_sessions = []
    for s in snapshot.sessions:
        hit_pct = round(s.cache_health.hit_ratio * 100.0, 1)
        frames = _prompt_frames(s)
        prompt_total = sum(f["tokens"] for f in frames)
        for f in frames:
            f["pct"] = round((f["tokens"] / prompt_total) * 100.0, 1) if prompt_total > 0 else 0.0
        payload_sessions.append(
            {
                "id": s.session_id,
                "agent": s.agent.value,
                "model": s.model,
                "project": s.project,
                "status": s.status.value,
                "ctx_used": s.context_used_tokens,
                "ctx_window": s.context_window_tokens,
                "ctx_pct": round(s.context_pct, 1),
                "cost": round(s.estimated_cost_usd, 4),
                "cache_hit_pct": hit_pct,
                "cache_reuse_tokens": s.attribution.cache_reuse,
                "ttl_badge": _fmt_ttl_badge(s),
                "ttl_expired": s.cache_health.is_expired,
                "diagnosis": s.cache_health.diagnosis or "",
                "hint": s.cache_health.hint or "",
                "loop_alerts": [
                    {
                        "pattern": a.pattern,
                        "severity": a.severity,
                        "message": a.message,
                    }
                    for a in s.loop_alerts
                ],
                "prompt_total": prompt_total,
                "frames": frames,
            }
        )

    data_json = _safe_json_for_script(payload_sessions)

    rows_html: list[str] = []
    for s in snapshot.sessions:
        hit_pct = s.cache_health.hit_ratio * 100.0
        ttl_cls = "badge badge-exp" if s.cache_health.is_expired else "badge badge-ttl"
        loop_badge = ""
        if s.loop_alerts:
            loop_badge = f'<span class="badge badge-loop">{len(s.loop_alerts)} LOOP ALERT(S)</span>'
        diag_html = ""
        if s.cache_health.diagnosis:
            diag_html = (
                f'<div class="diag"><strong>{_esc(s.cache_health.diagnosis)}</strong>: '
                f"{_esc(s.cache_health.hint or '')}</div>"
            )
        alerts_html = ""
        if s.loop_alerts:
            items = "".join(
                f"<li><strong>{_esc(a.severity)}</strong> ({_esc(a.pattern)}): {_esc(a.message)}</li>"
                for a in s.loop_alerts
            )
            alerts_html = f'<ul class="alerts">{items}</ul>'
        rows_html.append(
            f'<section class="card" data-sid="{_esc(s.session_id)}">'
            f'<h3><span>{_esc(s.agent.value)} · {_esc(s.project)}</span> '
            f'<span class="badges">'
            f'<span class="badge">{_esc(s.status.value)}</span>'
            f'<span class="{ttl_cls}">{_esc(_fmt_ttl_badge(s))}</span>'
            f'<span class="badge badge-cache">CACHE HIT {hit_pct:.0f}%</span>'
            f"{loop_badge}"
            f"</span></h3>"
            f'<div class="meta">model: {_esc(s.model)} | '
            f'ctx: {s.context_used_tokens:,}/{s.context_window_tokens:,} ({s.context_pct:.1f}%) | '
            f'cache reuse: {s.attribution.cache_reuse:,} tok | '
            f'cost: ${s.estimated_cost_usd:.4f}</div>'
            f'<div class="bar-label">Prompt Composition (100% stacked, cache reuse excluded)</div>'
            f'<div class="flame" data-sid="{_esc(s.session_id)}"></div>'
            f'<div class="bar-label cache-bar-label">Cache Hit Rate ({hit_pct:.1f}%)</div>'
            f'<div class="cache-track"><div class="cache-fill" style="width:{min(100.0, max(0.0, hit_pct)):.1f}%"></div></div>'
            f'<div class="breakdown" data-sid="{_esc(s.session_id)}"></div>'
            f"{alerts_html}{diag_html}</section>"
        )

    legend_html = "".join(
        f'<span class="leg"><i style="background:{color}"></i>{_esc(_PROMPT_CATEGORY_LABELS[k])}</span>'
        for k, color in _PROMPT_CATEGORY_COLORS.items()
    ) + f'<span class="leg"><i style="background:{_CACHE_COLOR}"></i>Cache Hit Rate (separate bar)</span>'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>ctxhud Context Flamegraph</title>
<style>
  body {{ font-family: ui-sans-serif, system-ui, -apple-system, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 24px; }}
  h1 {{ margin: 0 0 6px 0; font-size: 22px; }}
  .sub {{ color: #94a3b8; font-size: 13px; margin-bottom: 18px; }}
  .legend {{ display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 16px; font-size: 12px; }}
  .leg {{ display: inline-flex; align-items: center; gap: 6px; }}
  .leg i {{ display: inline-block; width: 10px; height: 10px; border-radius: 2px; }}
  .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 14px 16px; margin-bottom: 14px; }}
  .card h3 {{ margin: 0 0 6px 0; font-size: 15px; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }}
  .badges {{ display: inline-flex; flex-wrap: wrap; gap: 6px; }}
  .badge {{ font-size: 11px; background: #334155; padding: 2px 8px; border-radius: 999px; color: #f8fafc; font-weight: 600; }}
  .badge-ttl {{ background: #1d4ed8; color: #dbeafe; }}
  .badge-exp {{ background: #7f1d1d; color: #fecaca; }}
  .badge-cache {{ background: #0e7490; color: #cffafe; }}
  .badge-loop {{ background: #991b1b; color: #fee2e2; }}
  .meta {{ color: #94a3b8; font-size: 12px; margin-bottom: 10px; }}
  .bar-label {{ font-size: 11px; color: #94a3b8; margin-bottom: 4px; }}
  .cache-bar-label {{ margin-top: 8px; }}
  .flame {{ display: flex; width: 100%; height: 34px; border-radius: 6px; overflow: hidden; background: #0f172a; border: 1px solid #334155; }}
  .seg {{ display: flex; align-items: center; justify-content: flex-start; padding: 0 6px; box-sizing: border-box; height: 100%; color: #0f172a; font-size: 11px; font-weight: 700; cursor: pointer; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; transition: opacity 0.15s; border: 0; text-align: left; }}
  .seg:hover {{ opacity: 0.85; }}
  .cache-track {{ width: 100%; height: 10px; border-radius: 999px; background: #0f172a; overflow: hidden; border: 1px solid #334155; }}
  .cache-fill {{ height: 100%; background: {_CACHE_COLOR}; }}
  .breakdown table {{ width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 12px; }}
  .breakdown th, .breakdown td {{ padding: 4px 8px; border-bottom: 1px solid #334155; text-align: left; }}
  .breakdown th {{ color: #94a3b8; font-weight: 600; }}
  .breakdown td.num, .breakdown th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .swatch {{ display: inline-block; width: 9px; height: 9px; border-radius: 2px; margin-right: 6px; vertical-align: middle; }}
  .alerts {{ margin: 8px 0 0 0; padding-left: 18px; font-size: 12px; color: #fca5a5; }}
  .diag {{ margin-top: 8px; font-size: 12px; color: #fbbf24; background: #451a03; padding: 6px 10px; border-radius: 6px; }}
  #tooltip {{ position: fixed; display: none; pointer-events: none; background: #020617; color: #f8fafc; border: 1px solid #475569; padding: 6px 10px; border-radius: 6px; font-size: 12px; z-index: 99; }}
  #zoom-bar {{ display: none; margin-bottom: 12px; padding: 8px 12px; border-radius: 6px; background: #0c4a6e; border: 1px solid #0284c7; font-size: 12px; color: #e0f2fe; cursor: pointer; }}
  #detail-card {{ display: none; margin-bottom: 14px; padding: 12px 14px; border-radius: 8px; background: #1e293b; border: 1px solid #38bdf8; font-size: 13px; }}
  #detail-card h4 {{ margin: 0 0 4px 0; color: #38bdf8; }}
</style>
</head>
<body>
  <h1>ctxhud Context Flamegraph</h1>
  <div class="sub">Self-contained offline report · Click any segment to filter/zoom · Click banner to reset · Generated by ctxhud v{_esc(snapshot.version)}</div>
  <div class="legend">{legend_html}</div>
  <div id="zoom-bar"></div>
  <div id="detail-card"></div>
  <div id="cards">{"".join(rows_html) or '<div class="card">No active sessions.</div>'}</div>
  <div id="tooltip"></div>
<script>
(function() {{
  const DATA = {data_json};
  const tooltip = document.getElementById('tooltip');
  const zoomBar = document.getElementById('zoom-bar');
  const detailCard = document.getElementById('detail-card');
  let zoomedKey = null;

  function clearEl(el) {{
    while (el.firstChild) el.removeChild(el.firstChild);
  }}

  function render() {{
    if (zoomedKey) {{
      let totalTok = 0;
      let matchingLabel = zoomedKey;
      let matchingSessions = 0;
      DATA.forEach((s) => {{
        const found = s.frames.find((f) => f.key === zoomedKey);
        if (found) {{
          totalTok += found.tokens;
          matchingLabel = found.label;
          matchingSessions += 1;
        }}
      }});
      zoomBar.style.display = 'block';
      zoomBar.textContent = 'Filter active: ' + matchingLabel + ' (click here to reset)';
      clearEl(detailCard);
      const h4 = document.createElement('h4');
      h4.textContent = matchingLabel + ' — Filtered View';
      const p = document.createElement('div');
      p.textContent = totalTok.toLocaleString() + ' tokens across ' + matchingSessions + ' session(s).';
      detailCard.appendChild(h4);
      detailCard.appendChild(p);
      detailCard.style.display = 'block';
    }} else {{
      zoomBar.style.display = 'none';
      detailCard.style.display = 'none';
    }}

    DATA.forEach((s) => {{
      const selectorSid = CSS.escape(s.id);
      const host = document.querySelector('.flame[data-sid="' + selectorSid + '"]');
      const breakdownHost = document.querySelector('.breakdown[data-sid="' + selectorSid + '"]');
      if (!host) return;
      clearEl(host);
      const frames = zoomedKey ? s.frames.filter((f) => f.key === zoomedKey) : s.frames;
      const total = frames.reduce((acc, f) => acc + f.tokens, 0) || 1;
      frames.forEach((f) => {{
        const pct = (f.tokens / total) * 100;
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'seg';
        btn.style.width = pct.toFixed(2) + '%';
        btn.style.backgroundColor = f.color;
        if (pct >= 12) {{
          btn.textContent = f.label + ' (' + f.pct.toFixed(1) + '%)';
        }}
        btn.addEventListener('mousemove', (e) => {{
          tooltip.textContent = f.label + ': ' + f.tokens.toLocaleString() + ' tok (' + f.pct.toFixed(1) + '% of prompt)';
          tooltip.style.display = 'block';
          tooltip.style.left = (e.clientX + 12) + 'px';
          tooltip.style.top = (e.clientY + 12) + 'px';
        }});
        btn.addEventListener('mouseleave', () => {{ tooltip.style.display = 'none'; }});
        btn.addEventListener('click', () => {{
          zoomedKey = (zoomedKey === f.key) ? null : f.key;
          render();
        }});
        host.appendChild(btn);
      }});

      if (breakdownHost) {{
        clearEl(breakdownHost);
        if (frames.length > 0) {{
          const table = document.createElement('table');
          const thead = document.createElement('thead');
          const hr = document.createElement('tr');
          ['Category', 'Tokens', '% of Prompt'].forEach((hdr, i) => {{
            const th = document.createElement('th');
            if (i > 0) th.className = 'num';
            th.textContent = hdr;
            hr.appendChild(th);
          }});
          thead.appendChild(hr);
          table.appendChild(thead);

          const tbody = document.createElement('tbody');
          frames.forEach((f) => {{
            const tr = document.createElement('tr');
            const tdName = document.createElement('td');
            const sw = document.createElement('span');
            sw.className = 'swatch';
            sw.style.backgroundColor = f.color;
            tdName.appendChild(sw);
            tdName.appendChild(document.createTextNode(f.label));
            const tdTok = document.createElement('td');
            tdTok.className = 'num';
            tdTok.textContent = f.tokens.toLocaleString();
            const tdPct = document.createElement('td');
            tdPct.className = 'num';
            tdPct.textContent = f.pct.toFixed(1) + '%';
            tr.appendChild(tdName);
            tr.appendChild(tdTok);
            tr.appendChild(tdPct);
            tbody.appendChild(tr);
          }});
          table.appendChild(tbody);
          breakdownHost.appendChild(table);
        }}
      }}
    }});
  }}

  zoomBar.addEventListener('click', () => {{ zoomedKey = null; render(); }});
  render();
}})();
</script>
</body>
</html>
"""


def render_flamegraph_svg(snapshot: HudSnapshot) -> str:
    """Render a standalone shareable SVG summary card with legend, clipPath, and cache badges."""
    width = 960
    header_h = 68
    legend_h = 30
    row_h = 74
    height = header_h + legend_h + max(1, len(snapshot.sessions)) * row_h + 24

    defs_parts = [
        "<defs>",
        *[
            f'<clipPath id="bar-clip-{idx}"><rect x="24" y="{header_h + legend_h + idx * row_h + 24}" width="{width - 48}" height="22" rx="5"/></clipPath>'
            for idx in range(len(snapshot.sessions))
        ],
        "</defs>",
    ]

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        *defs_parts,
        f'<rect width="{width}" height="{height}" rx="12" fill="#0f172a"/>',
        '<text x="24" y="34" fill="#f8fafc" font-family="ui-sans-serif, system-ui, sans-serif" font-size="18" font-weight="700">ctxhud Context Snapshot</text>',
        f'<text x="24" y="54" fill="#94a3b8" font-family="ui-sans-serif, system-ui, sans-serif" font-size="12">{len(snapshot.sessions)} sessions | Total cost: ${snapshot.total_cost_usd:.4f} | Prompt composition (cache reuse shown as badge) | v{_esc(snapshot.version)}</text>',
    ]

    # Legend with color swatches
    lx = 24
    ly = header_h + 10
    for key, color in _PROMPT_CATEGORY_COLORS.items():
        lbl = _PROMPT_CATEGORY_LABELS[key]
        parts.append(f'<rect x="{lx}" y="{ly - 9}" width="10" height="10" rx="2" fill="{color}"/>')
        parts.append(
            f'<text x="{lx + 15}" y="{ly}" fill="#cbd5e1" font-family="ui-sans-serif, system-ui, sans-serif" font-size="11">{_esc(lbl)}</text>'
        )
        lx += 24 + len(lbl) * 6 + 18

    if not snapshot.sessions:
        parts.append(
            f'<text x="24" y="{header_h + legend_h + 32}" fill="#94a3b8" font-family="ui-sans-serif, system-ui, sans-serif" font-size="13">No active sessions.</text>'
        )

    for idx, s in enumerate(snapshot.sessions):
        y = header_h + legend_h + idx * row_h
        hit_pct = s.cache_health.hit_ratio * 100.0
        label = f"{s.agent.value} / {s.project} ({s.context_pct:.1f}% · {s.status.value})"
        parts.append(
            f'<text x="24" y="{y + 16}" fill="#e2e8f0" font-family="ui-sans-serif, system-ui, sans-serif" font-size="12" font-weight="600">{_esc(label)}</text>'
        )
        # Cache Hit Rate badge on the right
        badge_text = f"Cache Hit: {hit_pct:.0f}%"
        badge_w = 108
        badge_x = width - 24 - badge_w
        parts.append(f'<rect x="{badge_x}" y="{y + 3}" width="{badge_w}" height="18" rx="9" fill="#0e7490"/>')
        parts.append(
            f'<text x="{badge_x + badge_w / 2:.1f}" y="{y + 15}" text-anchor="middle" fill="#cffafe" font-family="ui-sans-serif, system-ui, sans-serif" font-size="10" font-weight="600">{_esc(badge_text)}</text>'
        )

        bar_x = 24
        bar_y = y + 24
        bar_w = width - 48
        bar_h = 22
        parts.append(f'<rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="5" fill="#1e293b"/>')
        frames = _prompt_frames(s)
        total = sum(f["tokens"] for f in frames) or 1
        cx = float(bar_x)
        parts.append(f'<g clip-path="url(#bar-clip-{idx})">')
        for f in frames:
            pct = (f["tokens"] / total) * 100.0
            fw = (f["tokens"] / total) * bar_w
            parts.append(
                f'<rect x="{cx:.2f}" y="{bar_y}" width="{fw:.2f}" height="{bar_h}" fill="{f["color"]}"/>'
            )
            if fw >= 44:
                parts.append(
                    f'<text x="{cx + fw / 2:.2f}" y="{bar_y + 15}" text-anchor="middle" fill="#0f172a" font-family="ui-sans-serif, system-ui, sans-serif" font-size="10" font-weight="700">{pct:.0f}%</text>'
                )
            cx += fw
        parts.append("</g>")

        # Cache Doctor diagnosis summary line
        if s.cache_health.diagnosis:
            diag_summary = f"Cache Doctor [{s.cache_health.diagnosis}]: {s.cache_health.hint or ''}"
            if len(diag_summary) > 125:
                diag_summary = diag_summary[:122] + "..."
            parts.append(
                f'<text x="24" y="{y + 62}" fill="#fbbf24" font-family="ui-sans-serif, system-ui, sans-serif" font-size="11">{_esc(diag_summary)}</text>'
            )

    parts.append("</svg>")
    return "\n".join(parts)


def write_flamegraph(snapshot: HudSnapshot, output_path: Path, fmt: str = "html") -> Path:
    """Write HTML or SVG flamegraph atomically to ``output_path``."""
    if output_path.is_symlink():
        raise ValueError(f"Refusing to overwrite symlink: {output_path}")
    content = render_flamegraph_svg(snapshot) if fmt.lower() == "svg" else render_flamegraph_html(snapshot)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(output_path.parent),
        prefix=f".{output_path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_path, output_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return output_path
