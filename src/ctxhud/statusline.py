"""Ultra-fast single-line statusline renderer (`CTX% | TTL | STATUS | $cost`)."""

from __future__ import annotations

from ctxhud.models import HudSnapshot, SessionStatus


def _fmt_ttl(seconds: int) -> str:
    if seconds <= 0:
        return "EXP"
    m, s = divmod(seconds, 60)
    return f"{m}m{s:02d}s"


def render_statusline(snapshot: HudSnapshot, plain: bool = False) -> str:
    """Render a compact single-line status summary for prompts / tmux / starship."""
    if not snapshot.sessions:
        return "CTX 0% | TTL -- | IDLE | $0.00"

    # Prioritize WAITING_FOR_INPUT / LOOPING, then highest context %.
    priority = {
        SessionStatus.LOOPING: 0,
        SessionStatus.WAITING_FOR_INPUT: 1,
        SessionStatus.RUNNING: 2,
        SessionStatus.ERROR: 3,
        SessionStatus.IDLE: 4,
    }
    top = min(
        snapshot.sessions,
        key=lambda s: (priority.get(s.status, 9), -s.context_pct),
    )

    ctx = f"{top.context_pct:.0f}%"
    ttl = _fmt_ttl(top.cache_health.remaining_seconds)
    status = top.status.value
    cost = f"${snapshot.total_cost_usd:.2f}"

    if plain:
        return f"CTX {ctx} | TTL {ttl} | {status} | {cost}"

    if top.status == SessionStatus.LOOPING:
        st_col = "\x1b[31m"
    elif top.status == SessionStatus.WAITING_FOR_INPUT:
        st_col = "\x1b[33m"
    elif top.status == SessionStatus.RUNNING:
        st_col = "\x1b[32m"
    else:
        st_col = "\x1b[90m"
    ctx_col = "\x1b[31m" if top.context_pct >= 85 else ("\x1b[33m" if top.context_pct >= 65 else "\x1b[36m")
    reset = "\x1b[0m"
    return f"{ctx_col}CTX {ctx}{reset} | TTL {ttl} | {st_col}{status}{reset} | {cost}"
