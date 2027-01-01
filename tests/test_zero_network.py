"""Strict zero-network test proving ctxhud makes zero outbound socket connections."""

from __future__ import annotations

import socket
from pathlib import Path

from ctxhud.cli import main


def test_zero_outbound_network_in_demo_and_exports(monkeypatch, tmp_path: Path) -> None:
    def _forbid_connect(self, address):  # type: ignore[no-untyped-def]
        raise AssertionError(f"Outbound network connection attempted to {address!r}")

    monkeypatch.setattr(socket.socket, "connect", _forbid_connect)

    assert main(["--demo", "--once", "--json", "--no-local"]) == 0
    assert main(["statusline", "--demo", "--plain", "--no-local"]) == 0
    out_html = tmp_path / "fg.html"
    assert main(["flamegraph", "--demo", "--no-local", "-o", str(out_html)]) == 0
    assert out_html.is_file()
