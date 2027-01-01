"""Cross-platform share-safe incremental JSONL file tailer.

On Windows, opens active files via Win32 ``CreateFileW`` with
``FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE`` (0x01 | 0x02 | 0x04)
so actively written agent logs never trigger ``EBUSY`` / sharing violations
(mitigating claude-code#103702).

On POSIX, reads incrementally by byte offset while tracking ``st_ino`` and
``st_size`` to handle rotation and truncation cleanly.
"""

from __future__ import annotations

import ctypes
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

# Win32 constants exported for verification and testing.
GENERIC_READ = 0x80000000
FILE_SHARE_READ = 0x01
FILE_SHARE_WRITE = 0x02
FILE_SHARE_DELETE = 0x04
WIN32_SHARE_FLAGS = FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80
FILE_BEGIN = 0
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
UTF8_BOM = b"\xef\xbb\xbf"

DEFAULT_MAX_CHUNK_BYTES = 4 * 1024 * 1024
DEFAULT_MAX_LINE_BYTES = 2 * 1024 * 1024
DEFAULT_INITIAL_TAIL_BYTES = 8 * 1024 * 1024


_WIN32_KERNEL32: Any | None = None


def _get_win32_kernel32() -> Any:
    """Load and configure Win32 kernel32 bindings once."""
    global _WIN32_KERNEL32
    if _WIN32_KERNEL32 is not None:
        return _WIN32_KERNEL32

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    kernel32.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    kernel32.CreateFileW.restype = ctypes.c_void_p

    kernel32.GetFileSizeEx.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int64)]
    kernel32.GetFileSizeEx.restype = ctypes.c_int

    kernel32.SetFilePointerEx.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int64,
        ctypes.POINTER(ctypes.c_int64),
        ctypes.c_uint32,
    ]
    kernel32.SetFilePointerEx.restype = ctypes.c_int

    kernel32.ReadFile.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_void_p,
    ]
    kernel32.ReadFile.restype = ctypes.c_int

    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int

    _WIN32_KERNEL32 = kernel32
    return kernel32


def _read_chunk_win32(path: str, offset: int, max_bytes: int = DEFAULT_MAX_CHUNK_BYTES) -> tuple[bytes, int, bool]:
    """Read new bytes starting at ``offset`` using Win32 shared-access handles.

    Returns ``(chunk, end_pos, truncated)``.
    """
    kernel32 = _get_win32_kernel32()

    handle = kernel32.CreateFileW(
        path,
        GENERIC_READ,
        WIN32_SHARE_FLAGS,
        None,
        OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL,
        None,
    )
    if handle is None or handle == INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        raise OSError(err, f"CreateFileW failed for {path}")

    try:
        file_size = ctypes.c_int64(0)
        if not kernel32.GetFileSizeEx(handle, ctypes.byref(file_size)):
            raise OSError(ctypes.get_last_error(), f"GetFileSizeEx failed for {path}")

        size_val = file_size.value
        truncated = size_val < offset
        actual_offset = 0 if truncated else offset
        if size_val == actual_offset:
            return b"", size_val, truncated

        new_pos = ctypes.c_int64(0)
        if not kernel32.SetFilePointerEx(handle, actual_offset, ctypes.byref(new_pos), FILE_BEGIN):
            raise OSError(ctypes.get_last_error(), f"SetFilePointerEx failed for {path}")

        to_read = min(size_val - actual_offset, max_bytes)
        chunks: list[bytes] = []
        remaining = to_read
        while remaining > 0:
            chunk_len = min(remaining, 1024 * 1024)
            buf = ctypes.create_string_buffer(chunk_len)
            bytes_read = ctypes.c_uint32(0)
            ok = kernel32.ReadFile(handle, buf, chunk_len, ctypes.byref(bytes_read), None)
            if not ok or bytes_read.value == 0:
                break
            chunks.append(buf.raw[: bytes_read.value])
            remaining -= bytes_read.value

        data = b"".join(chunks)
        return data, actual_offset + len(data), truncated
    finally:
        kernel32.CloseHandle(handle)


def _open_and_read_posix(
    path: str,
    offset: int,
    inode: int | None,
    max_chunk_bytes: int,
    initial_tail_bytes: int,
) -> tuple[bytes, int, int, bool, bool]:
    """Open POSIX regular file safely with O_NOFOLLOW + fstat + S_ISREG.

    Returns ``(chunk, new_offset, st_ino, truncated, skipped_partial_head)``.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"Refusing non-regular file: {path}")

        truncated = False
        actual_offset = offset
        if (inode is not None and st.st_ino != 0 and st.st_ino != inode) or st.st_size < actual_offset:
            actual_offset = 0
            truncated = True

        skipped_partial_head = False
        if actual_offset == 0 and inode is None and initial_tail_bytes > 0 and st.st_size > initial_tail_bytes:
            actual_offset = st.st_size - initial_tail_bytes
            skipped_partial_head = True

        if st.st_size <= actual_offset:
            return b"", actual_offset, st.st_ino, truncated, skipped_partial_head

        os.lseek(fd, actual_offset, os.SEEK_SET)
        chunk = os.read(fd, max_chunk_bytes)
        return chunk, actual_offset + len(chunk), st.st_ino, truncated, skipped_partial_head
    finally:
        os.close(fd)


class SafeFileTailer:
    """Incrementally tails a growing JSONL file without locking active writers.

    Handles:
    - Windows shared read/write/delete semantics via Win32 ``CreateFileW``
    - POSIX ``O_NOFOLLOW`` + ``fstat`` + ``S_ISREG`` symlink/FIFO/device protection
    - POSIX inode/size rotation and truncation detection
    - Bounded chunk reads, oversized line discarding, and initial tail-from-end
    - Incomplete trailing lines buffered until ``\\n`` arrives
    - UTF-8 BOM (``utf-8-sig``) stripping
    - Malformed / deeply nested JSON lines skipped safely
    """

    def __init__(
        self,
        path: str | Path,
        *,
        max_chunk_bytes: int = DEFAULT_MAX_CHUNK_BYTES,
        max_line_bytes: int = DEFAULT_MAX_LINE_BYTES,
        initial_tail_bytes: int = DEFAULT_INITIAL_TAIL_BYTES,
    ) -> None:
        self.path = Path(path)
        self.max_chunk_bytes = max_chunk_bytes
        self.max_line_bytes = max_line_bytes
        self.initial_tail_bytes = initial_tail_bytes
        self._offset: int = 0
        self._inode: int | None = None
        self._buffer: bytes = b""
        self._discarding_long_line: bool = False
        self._drop_first_line: bool = False
        self.was_truncated: bool = False
        self.malformed_lines: int = 0

    @property
    def offset(self) -> int:
        return self._offset

    def reset(self) -> None:
        """Reset byte offset and partial-line buffer."""
        self._offset = 0
        self._buffer = b""
        self._inode = None
        self._discarding_long_line = False
        self._drop_first_line = False

    def read_new_lines(self) -> list[str]:
        """Read newly appended complete lines (without trailing newline)."""
        self.was_truncated = False
        path_str = str(self.path)

        try:
            if sys.platform == "win32":
                try:
                    st = os.lstat(self.path)
                except OSError:
                    return []
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                    return []
                if self._inode is not None and st.st_ino != 0 and st.st_ino != self._inode:
                    self.reset()
                    self.was_truncated = True
                elif st.st_size < self._offset:
                    self._offset = 0
                    self._buffer = b""
                    self._discarding_long_line = False
                    self.was_truncated = True
                elif self._offset == 0 and self._inode is None and self.initial_tail_bytes > 0 and st.st_size > self.initial_tail_bytes:
                    self._offset = st.st_size - self.initial_tail_bytes
                    self._drop_first_line = True
                self._inode = st.st_ino if st.st_ino != 0 else None
                if st.st_size == self._offset:
                    return []
                chunk, end_pos, truncated = _read_chunk_win32(path_str, self._offset, max_bytes=self.max_chunk_bytes)
                if truncated:
                    self._offset = 0
                    self._buffer = b""
                    self._discarding_long_line = False
                    self.was_truncated = True
                is_start = self._offset == 0 and not self._buffer and not self._drop_first_line
                self._offset = end_pos
            else:
                was_initial = self._offset == 0 and self._inode is None
                chunk, end_pos, st_ino, truncated, skipped_head = _open_and_read_posix(
                    path_str,
                    self._offset,
                    self._inode,
                    self.max_chunk_bytes,
                    self.initial_tail_bytes,
                )
                if truncated:
                    self._buffer = b""
                    self._discarding_long_line = False
                    self.was_truncated = True
                if skipped_head:
                    self._drop_first_line = True
                self._inode = st_ino if st_ino != 0 else None
                is_start = was_initial and not skipped_head and not self._buffer
                self._offset = end_pos
        except OSError:
            return []

        if not chunk:
            return []

        if is_start and chunk.startswith(UTF8_BOM):
            chunk = chunk[len(UTF8_BOM) :]

        lines: list[str] = []
        data = chunk

        if self._discarding_long_line:
            nl = data.find(b"\n")
            if nl == -1:
                return []
            data = data[nl + 1 :]
            self._discarding_long_line = False

        if self._drop_first_line:
            nl = data.find(b"\n")
            if nl == -1:
                return []
            data = data[nl + 1 :]
            self._drop_first_line = False

        combined = self._buffer + data
        last_nl = combined.rfind(b"\n")
        if last_nl == -1:
            if len(combined) > self.max_line_bytes:
                self._buffer = b""
                self._discarding_long_line = True
                self.malformed_lines += 1
            else:
                self._buffer = combined
            return []

        complete = combined[:last_nl]
        self._buffer = combined[last_nl + 1 :]
        if len(self._buffer) > self.max_line_bytes:
            self._buffer = b""
            self._discarding_long_line = True
            self.malformed_lines += 1

        for raw_line in complete.split(b"\n"):
            if len(raw_line) > self.max_line_bytes:
                self.malformed_lines += 1
                continue
            text = raw_line.decode("utf-8-sig", errors="replace").strip()
            if text:
                lines.append(text)
        return lines

    def read_new_records(self) -> list[dict[str, Any]]:
        """Read newly appended complete lines parsed as JSON objects."""
        records: list[dict[str, Any]] = []
        for line in self.read_new_lines():
            try:
                obj = json.loads(line)
            except (json.JSONDecodeError, RecursionError, ValueError):
                self.malformed_lines += 1
                continue
            if isinstance(obj, dict):
                records.append(obj)
            else:
                self.malformed_lines += 1
        return records


def read_all_jsonl(path: str | Path, *, max_bytes: int = DEFAULT_INITIAL_TAIL_BYTES) -> list[dict[str, Any]]:
    """Convenience helper to read JSONL records from ``path`` in bounded chunks.

    For files larger than ``max_bytes``, tails from the end and discards the
    first partial line. Also parses a final unterminated line if valid JSON.
    """
    tailer = SafeFileTailer(path, initial_tail_bytes=max_bytes)
    records: list[dict[str, Any]] = []
    # Drain in bounded chunks so large files up to max_bytes are read completely.
    while True:
        prev_offset = tailer.offset
        batch = tailer.read_new_records()
        records.extend(batch)
        if tailer.offset == prev_offset:
            break
    if tailer._buffer and not tailer._discarding_long_line:
        tail = tailer._buffer.decode("utf-8-sig", errors="replace").strip()
        if tail:
            try:
                obj = json.loads(tail)
                if isinstance(obj, dict):
                    records.append(obj)
            except (json.JSONDecodeError, RecursionError, ValueError):
                tailer.malformed_lines += 1
    return records
