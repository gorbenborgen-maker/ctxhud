"""Tests for SafeFileTailer (BOM, partial lines, truncation, malformed JSON, Win32 flags)."""

from __future__ import annotations

import json
from pathlib import Path

from ctxhud.tailer import (
    FILE_SHARE_DELETE,
    FILE_SHARE_READ,
    FILE_SHARE_WRITE,
    WIN32_SHARE_FLAGS,
    SafeFileTailer,
    read_all_jsonl,
)


def test_win32_share_flags() -> None:
    assert WIN32_SHARE_FLAGS == (FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE)
    assert WIN32_SHARE_FLAGS == 0x07


def test_tailer_bom_partial_lines_and_malformed(tmp_path: Path) -> None:
    log = tmp_path / "session.jsonl"
    log.write_bytes(b"\xef\xbb\xbf" + json.dumps({"n": 1}).encode() + b"\n{bad json}\n" + b'{"n": ')

    tailer = SafeFileTailer(log)
    recs = tailer.read_new_records()
    assert recs == [{"n": 1}]
    assert tailer.malformed_lines == 1

    # Complete the buffered partial line and append another record.
    with open(log, "ab") as fh:
        fh.write(b'2}\n{"n": 3}\n')

    recs2 = tailer.read_new_records()
    assert recs2 == [{"n": 2}, {"n": 3}]


def test_tailer_truncation_resets_offset(tmp_path: Path) -> None:
    log = tmp_path / "session.jsonl"
    log.write_text('{"seq": 1}\n{"seq": 2}\n{"seq": 3}\n', encoding="utf-8")

    tailer = SafeFileTailer(log)
    assert len(tailer.read_new_records()) == 3
    assert tailer.offset > 0

    # Truncate and write shorter content.
    log.write_text('{"seq": 99}\n', encoding="utf-8")
    recs = tailer.read_new_records()
    assert tailer.was_truncated is True
    assert recs == [{"seq": 99}]


def test_read_all_jsonl_handles_missing_trailing_newline(tmp_path: Path) -> None:
    log = tmp_path / "static.jsonl"
    log.write_text('{"a": 1}\n{"a": 2}', encoding="utf-8")
    assert read_all_jsonl(log) == [{"a": 1}, {"a": 2}]
