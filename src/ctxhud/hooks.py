"""Claude Code hook generator and safe installer writing state to ~/.ctxhud/hooks/."""

from __future__ import annotations

import base64
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HOOK_EVENTS = ("PermissionRequest", "Notification", "Stop", "PreCompact")
HOOK_MARKER = "ctxhud-hook-state"

_EVENT_STATUS_MAP = {
    "PermissionRequest": "WAITING_FOR_INPUT",
    "Notification": "WAITING_FOR_INPUT",
    "Stop": "IDLE",
    "PreCompact": "RUNNING",
}
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_B64_EXEC_RE = re.compile(r'b64decode\(["\']([A-Za-z0-9+/=]+)["\']\)')


def build_hook_command(event: str, hooks_dir: Path | None = None) -> str:
    """Build a shell-safe Python hook command using a base64-encoded payload."""
    py_exe = sys.executable or "python3"
    target_dir = str(hooks_dir or (Path.home() / ".ctxhud" / "hooks"))
    if _CTRL_RE.search(target_dir):
        raise ValueError(f"Refusing hooks_dir containing control characters: {target_dir!r}")
    status = _EVENT_STATUS_MAP.get(event, "RUNNING")
    payload_src = (
        "import json,os,re,sys,pathlib,time\n"
        "d=json.load(sys.stdin) if not sys.stdin.isatty() else {}\n"
        f"p=pathlib.Path({target_dir!r})\n"
        "p.mkdir(parents=True,exist_ok=True)\n"
        "os.chmod(p,0o700) if os.name=='posix' else None\n"
        "sid=re.sub(r'[^A-Za-z0-9._-]','_',str(d.get('session_id','default'))).replace('..','_') or 'default'\n"
        f"(p/(sid+'.json')).write_text(json.dumps({{'event':{event!r},'status':{status!r},'ts':time.time()}}))\n"
        f"'{HOOK_MARKER}'\n"
    )
    b64 = base64.b64encode(payload_src.encode("utf-8")).decode("ascii")
    runner = f'import base64; "{HOOK_MARKER}"; exec(base64.b64decode("{b64}").decode("utf-8"))'
    if sys.platform == "win32":
        return subprocess.list2cmdline([py_exe, "-c", runner])
    return f"{shlex.quote(py_exe)} -c {shlex.quote(runner)}"


def generate_hooks_config(hooks_dir: Path | None = None) -> dict[str, Any]:
    """Generate the Claude Code settings.json `hooks` block for ctxhud."""
    if hooks_dir is not None:
        if _CTRL_RE.search(str(hooks_dir)):
            raise ValueError(f"Refusing hooks_dir containing control characters: {hooks_dir!r}")
        if os.name == "posix":
            hooks_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(hooks_dir, 0o700)
    return {
        "hooks": {
            event: [
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": build_hook_command(event, hooks_dir=hooks_dir),
                        }
                    ],
                }
            ]
            for event in HOOK_EVENTS
        }
    }


def _command_has_marker(cmd: str) -> bool:
    if HOOK_MARKER in cmd:
        return True
    match = _B64_EXEC_RE.search(cmd)
    if match:
        try:
            decoded = base64.b64decode(match.group(1)).decode("utf-8", errors="ignore")
            return HOOK_MARKER in decoded
        except (ValueError, UnicodeDecodeError):
            return False
    return False


def _is_ctxhud_entry(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    for h in entry.get("hooks") or []:
        if isinstance(h, dict) and _command_has_marker(str(h.get("command") or "")):
            return True
    return False


def _atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    """Atomically write JSON to ``target`` via a temp file in the same directory."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent),
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, indent=2) + "\n")
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _create_backup(target: Path) -> str:
    """Create a collision-free, symlink-safe 0o600 backup copy of ``target``."""
    raw = target.read_bytes()
    stamp_ms = int(time.time() * 1000)
    pid = os.getpid()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    for attempt in range(100):
        suffix = f"{stamp_ms}-{pid}" if attempt == 0 else f"{stamp_ms}-{pid}-{attempt}"
        backup = target.with_name(f"{target.name}.{suffix}.bak")
        try:
            fd = os.open(str(backup), flags, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        return str(backup)
    raise OSError(f"Failed to create unique backup for {target}")


def merge_hooks_into_settings(
    existing: dict[str, Any],
    generated: dict[str, Any],
) -> dict[str, Any]:
    """Idempotently merge ctxhud hooks into an existing Claude Code settings dict."""
    merged = dict(existing)
    hooks_root = dict(merged.get("hooks") or {}) if isinstance(merged.get("hooks"), dict) else {}

    for event, new_entries in (generated.get("hooks") or {}).items():
        current = hooks_root.get(event)
        kept = [e for e in current if not _is_ctxhud_entry(e)] if isinstance(current, list) else []
        hooks_root[event] = kept + list(new_entries)

    merged["hooks"] = hooks_root
    return merged


def remove_hooks_from_settings(existing: dict[str, Any]) -> dict[str, Any]:
    """Remove only ctxhud-managed hook entries while preserving all user hooks."""
    cleaned = dict(existing)
    hooks_root = cleaned.get("hooks")
    if not isinstance(hooks_root, dict):
        return cleaned

    new_hooks: dict[str, Any] = {}
    for event, entries in hooks_root.items():
        if isinstance(entries, list):
            kept = [e for e in entries if not _is_ctxhud_entry(e)]
            if kept:
                new_hooks[event] = kept
        else:
            new_hooks[event] = entries

    if new_hooks:
        cleaned["hooks"] = new_hooks
    else:
        cleaned.pop("hooks", None)
    return cleaned


def apply_hooks(
    settings_path: Path | None = None,
    hooks_dir: Path | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Install ctxhud hooks into Claude Code settings.json (dry-run by default)."""
    target = settings_path or (Path.home() / ".claude" / "settings.json")
    if target.is_symlink():
        raise ValueError(f"Refusing to modify symlinked settings file: {target}")

    existing: dict[str, Any] = {}
    if target.is_file():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Failed to parse existing settings JSON at {target}: {exc}") from exc

    effective_hooks_dir = hooks_dir or (Path.home() / ".ctxhud" / "hooks")
    if not dry_run and os.name == "posix":
        effective_hooks_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(effective_hooks_dir, 0o700)

    generated = generate_hooks_config(hooks_dir=hooks_dir)
    merged = merge_hooks_into_settings(existing, generated)

    backup_path: str | None = None
    if not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_symlink():
            raise ValueError(f"Refusing to modify symlinked settings file: {target}")
        if target.is_file():
            backup_path = _create_backup(target)
        _atomic_write_json(target, merged)

    return {
        "dry_run": dry_run,
        "settings_path": str(target),
        "backup_path": backup_path,
        "events": list(HOOK_EVENTS),
        "settings": merged,
    }


def uninstall_hooks(
    settings_path: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Remove ctxhud-managed hooks from Claude Code settings.json."""
    target = settings_path or (Path.home() / ".claude" / "settings.json")
    if target.is_symlink():
        raise ValueError(f"Refusing to modify symlinked settings file: {target}")
    if not target.is_file():
        return {"removed": False, "settings_path": str(target), "backup_path": None}

    try:
        loaded = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Failed to parse existing settings JSON at {target}: {exc}") from exc
    if not isinstance(loaded, dict):
        return {"removed": False, "settings_path": str(target), "backup_path": None}

    cleaned = remove_hooks_from_settings(loaded)
    backup_path: str | None = None
    if not dry_run and cleaned != loaded:
        backup_path = _create_backup(target)
        _atomic_write_json(target, cleaned)

    return {
        "removed": cleaned != loaded,
        "dry_run": dry_run,
        "settings_path": str(target),
        "backup_path": backup_path,
        "settings": cleaned,
    }
