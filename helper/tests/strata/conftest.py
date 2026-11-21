"""Fixtures for the Strata provider tests; the shared pieces live in
strata_support.py."""

from __future__ import annotations

import pytest

from strata_support import Home


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = Home(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(h.config))
    monkeypatch.setenv("XDG_DATA_HOME", str(h.data))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    h.pair()
    h.install_helper()
    return h


@pytest.fixture
def files(tmp_path):
    """A few sendable files in a folder of their own."""
    d = tmp_path / "docs"
    d.mkdir()
    out = []
    for name in ("report.pdf", "Notes on trees.md", "photo.JPG"):
        (d / name).write_bytes(b"x")
        out.append(str(d / name))
    return out
