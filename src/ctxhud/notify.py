"""Cross-platform non-blocking OS notifications with cooldown (opt-in via --notify)."""

from __future__ import annotations

import contextlib
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

_CURLY_SINGLE_QUOTES = str.maketrans({
    "\u2018": "'",
    "\u2019": "'",
    "\u201a": "'",
    "\u201b": "'",
})
_CTRL_WS_RE = re.compile(r"[\r\n\t]+")
_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _strip_controls(text: str) -> str:
    cleaned = _CTRL_WS_RE.sub(" ", text)
    return _CTRL_CHARS_RE.sub("", cleaned)


def _cap_text(text: str, max_len: int) -> str:
    cleaned = _strip_controls(text)
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[:max_len]


def _ps_escape(text: str) -> str:
    """Escape single quotes (including Unicode curly quotes) and strip controls for PowerShell."""
    cleaned = _strip_controls(text).translate(_CURLY_SINGLE_QUOTES)
    return cleaned.replace("'", "''")


def _osa_escape(text: str) -> str:
    """Escape backslashes/double quotes and strip controls for AppleScript string literals."""
    cleaned = _strip_controls(text)
    return cleaned.replace("\\", "\\\\").replace('"', '\\"')


def build_notification_command(title: str, message: str, platform: str | None = None) -> list[str] | None:
    """Build a safe argv-list notification command (no shell=True)."""
    safe_raw_title = _cap_text(title, 120)
    safe_raw_msg = _cap_text(message, 400)
    plat = platform or sys.platform
    if plat == "win32":
        safe_title = _ps_escape(safe_raw_title)
        safe_msg = _ps_escape(safe_raw_msg)
        script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$n = New-Object System.Windows.Forms.NotifyIcon; "
            "$n.Icon = [System.Drawing.SystemIcons]::Information; "
            "$n.Visible = $true; "
            f"$n.ShowBalloonTip(5000, '{safe_title}', '{safe_msg}', "
            "[System.Windows.Forms.ToolTipIcon]::Info); "
            "Start-Sleep -Milliseconds 100; $n.Dispose()"
        )
        return ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]

    if plat == "darwin":
        safe_title = _osa_escape(safe_raw_title)
        safe_msg = _osa_escape(safe_raw_msg)
        return ["osascript", "-e", f'display notification "{safe_msg}" with title "{safe_title}"']

    # Linux / BSD via notify-send
    if platform is None and shutil.which("notify-send") is None:
        return None
    return ["notify-send", "--app-name=ctxhud", "--", safe_raw_title, safe_raw_msg]


def _run_notification_cmd(cmd: list[str]) -> None:
    kwargs: dict[str, object] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "timeout": 5,
        "check": False,
        "shell": False,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
        )
    else:
        kwargs["start_new_session"] = True
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(cmd, **kwargs)  # type: ignore[call-overload]


@dataclass
class Notifier:
    """Cooldown-aware non-blocking OS notification dispatcher."""

    enabled: bool = False
    cooldown_seconds: float = 120.0
    _last_sent: dict[tuple[str, str], float] = field(default_factory=dict)

    def _prune_expired(self, now_ts: float) -> None:
        expired = [k for k, ts in self._last_sent.items() if (now_ts - ts) >= self.cooldown_seconds]
        for k in expired:
            self._last_sent.pop(k, None)

    def should_notify(self, session_id: str, event_kind: str, now: float | None = None) -> bool:
        if not self.enabled:
            return False
        now_ts = time.time() if now is None else now
        key = (session_id, event_kind)
        prev = self._last_sent.get(key)
        return not (prev is not None and (now_ts - prev) < self.cooldown_seconds)

    def notify(
        self,
        session_id: str,
        event_kind: str,
        title: str,
        message: str,
        now: float | None = None,
    ) -> bool:
        """Dispatch a non-blocking OS notification if enabled and outside cooldown."""
        now_ts = time.time() if now is None else now
        self._prune_expired(now_ts)
        if not self.should_notify(session_id, event_kind, now=now_ts):
            return False
        cmd = build_notification_command(title, message)
        if cmd is None:
            return False
        self._last_sent[(session_id, event_kind)] = now_ts
        thread = threading.Thread(target=_run_notification_cmd, args=(cmd,), daemon=True)
        thread.start()
        return True
