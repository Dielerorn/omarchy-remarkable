"""Daemon refresh state tracking: polling flag, refreshSeq acks, and lastSync updates."""

from __future__ import annotations

import io
import sys
from unittest import mock

from rmbridge import daemon


class _EmptyLibrary:
    def documents(self):
        return []


def _capture_daemon():
    events: list[dict] = []
    d = daemon.Daemon()
    d.emit = lambda ev, **data: events.append({"event": ev, **data})
    return d, events


def test_poll_library_emits_polling_lifecycle_and_updates_last_sync_without_changes(monkeypatch):
    d, events = _capture_daemon()
    d.have_snapshot = True

    monkeypatch.setattr(daemon.cloud, "is_paired", lambda: True)
    monkeypatch.setattr(daemon.cloud, "library", lambda: _EmptyLibrary())
    with mock.patch("rmbridge.library.save_library_cache"), \
         mock.patch("rmbridge.library.cached_entries", return_value=[]):
        d.poll_library(manual=True, seq=3)

    statuses = [e for e in events if e["event"] == "status"]
    assert len(statuses) == 2
    assert statuses[0]["polling"] is True
    assert statuses[0]["refreshSeq"] == 0
    assert statuses[1]["polling"] is False
    assert statuses[1]["refreshSeq"] == 3
    assert statuses[1]["lastSync"] is not None and statuses[1]["lastSync"] > 0
    assert statuses[1]["syncError"] is None


def test_poll_library_error_still_clears_polling_and_acks_seq(monkeypatch):
    d, events = _capture_daemon()

    monkeypatch.setattr(daemon.cloud, "is_paired", lambda: True)
    monkeypatch.setattr(daemon.cloud, "library", mock.Mock(side_effect=RuntimeError("offline")))
    d.poll_library(manual=True, seq=4)

    statuses = [e for e in events if e["event"] == "status"]
    assert len(statuses) == 2
    assert statuses[0]["polling"] is True
    assert statuses[1]["polling"] is False
    assert statuses[1]["refreshSeq"] == 4
    assert statuses[1]["syncError"] == "offline"


def test_poll_library_unpaired_manual_refresh_acks_seq(monkeypatch):
    d, events = _capture_daemon()

    monkeypatch.setattr(daemon.cloud, "is_paired", lambda: False)
    d.poll_library(manual=True, seq=5)

    statuses = [e for e in events if e["event"] == "status"]
    assert len(statuses) == 1
    assert statuses[0]["polling"] is False
    assert statuses[0]["refreshSeq"] == 5
    assert statuses[0]["syncError"] == "not-paired"


def test_stdin_reader_parses_sequenced_and_bare_refresh(monkeypatch):
    d, _ = _capture_daemon()
    monkeypatch.setattr(sys, "stdin", io.StringIO("refresh 7\nrefresh\nquit\n"))
    d.stdin_reader()

    assert d.refresh_seq == 7
    assert d.refresh_requested is True
    assert d.last_poll == 0
    assert d.stop.is_set()
