"""The file dialog: asked of the desktop portal on one held connection,
with zenity as the fallback.

The portal here is a stand-in on a private bus that has no service folders,
so nothing real can be started and no dialog can appear."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import threading

import pytest
from jeepney import DBusAddress, HeaderFields, MessageType, message_bus, new_method_return, new_signal
from jeepney.io.blocking import open_dbus_connection

from rmbridge import chooser, send

DBUS_DAEMON = shutil.which("dbus-daemon")
needs_bus = pytest.mark.skipif(not DBUS_DAEMON, reason="needs dbus-daemon for a private bus")

BUS_CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:path={socket}</listen>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


@pytest.fixture
def bus(tmp_path, monkeypatch):
    """A session bus of our own, with nothing on it."""
    conf = tmp_path / "bus.conf"
    conf.write_text(BUS_CONFIG.format(socket=tmp_path / "bus.sock"))
    proc = subprocess.Popen([DBUS_DAEMON, f"--config-file={conf}", "--nofork", "--print-address"],
                            stdout=subprocess.PIPE, text=True)
    address = proc.stdout.readline().strip()
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", address)
    yield address
    proc.terminate()
    proc.wait(5)


class FakePortal(threading.Thread):
    """Answers OpenFile the way xdg-desktop-portal does: a request path at
    once, then a Response signal addressed to the caller."""

    def __init__(self, address, code=0, uris=(), *, own_path=None, noise=False, silent=False):
        super().__init__(daemon=True)
        self.address, self.code, self.uris = address, code, list(uris)
        self.own_path, self.noise, self.silent = own_path, noise, silent
        self.calls = []
        self.ready = threading.Event()
        self.stop = threading.Event()

    def run(self):
        with open_dbus_connection(bus=self.address) as conn:
            conn.send_and_get_reply(message_bus.RequestName("org.freedesktop.portal.Desktop"))
            self.ready.set()
            while not self.stop.is_set():
                try:
                    msg = conn.receive(timeout=0.1)
                except TimeoutError:
                    continue
                fields = msg.header.fields
                if msg.header.message_type != MessageType.method_call or fields.get(HeaderFields.member) != "OpenFile":
                    continue
                parent, title, options = msg.body
                caller = fields[HeaderFields.sender]
                self.calls.append({"parent": parent, "title": title, "options": options})
                path = self.own_path or (
                    f"/org/freedesktop/portal/desktop/request/{caller[1:].replace('.', '_')}/{options['handle_token'][1]}")
                conn.send(new_method_return(msg, "o", (path,)))
                if self.silent:
                    continue
                answers = [(path, self.code, {"uris": ("as", self.uris)})]
                if self.noise:  # somebody else's dialog being answered first
                    answers.insert(0, ("/org/freedesktop/portal/desktop/request/other/one", 0,
                                       {"uris": ("as", ["file:///not/ours.pdf"])}))
                for where, code, results in answers:
                    signal = new_signal(DBusAddress(where, interface="org.freedesktop.portal.Request"),
                                        "Response", "ua{sv}", (code, results))
                    signal.header.fields[HeaderFields.destination] = caller
                    conn.send(signal)


@pytest.fixture
def portal(bus):
    started = []

    def start(**kw):
        p = FakePortal(bus, **kw)
        p.start()
        assert p.ready.wait(5)
        started.append(p)
        return p

    yield start
    for p in started:
        p.stop.set()
        p.join(2)


@needs_bus
def test_picked_files_come_back_as_paths(portal):
    p = portal(uris=["file:///home/me/Books/A%20b%C3%B6ok%20%231.pdf", "file:///tmp/plain.epub",
                     "https://example.com/not-a-file.pdf"])
    got = chooser.portal("Send to reMarkable", multiple=True,
                         filters=[("Documents", ["*.pdf", "*.PDF"]), ("All files", ["*"])])
    assert got == ["/home/me/Books/A böok #1.pdf", "/tmp/plain.epub"]
    call, = p.calls
    assert call["parent"] == "" and call["title"] == "Send to reMarkable"
    options = call["options"]
    assert options["multiple"] == ("b", True)
    assert options["filters"] == ("a(sa(us))", [("Documents", [(0, "*.pdf"), (0, "*.PDF")]), ("All files", [(0, "*")])])
    assert options["current_filter"] == ("(sa(us))", ("Documents", [(0, "*.pdf"), (0, "*.PDF")]))


@needs_bus
@pytest.mark.parametrize("code", [1, 2])
def test_a_cancelled_dialog_is_an_empty_answer(portal, code):
    portal(code=code, uris=["file:///tmp/ignored.pdf"])
    assert chooser.portal("Pick") == []


@needs_bus
def test_a_portal_that_names_its_own_request_path(portal):
    portal(uris=["file:///tmp/a.pdf"], own_path="/org/freedesktop/portal/desktop/request/legacy/7")
    assert chooser.portal("Pick") == ["/tmp/a.pdf"]


@needs_bus
def test_another_requests_answer_is_not_taken_for_ours(portal):
    portal(uris=["file:///tmp/ours.pdf"], noise=True)
    assert chooser.portal("Pick") == ["/tmp/ours.pdf"]


@needs_bus
def test_a_dialog_nobody_answers_ends(portal):
    portal(silent=True)
    assert chooser.portal("Pick", answer_seconds=0.3) == []


@needs_bus
def test_no_portal_on_the_bus(bus):
    with pytest.raises(chooser.Unavailable):
        chooser.portal("Pick")


def test_no_session_bus_at_all(tmp_path, monkeypatch):
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={tmp_path}/nothing-here")
    with pytest.raises(chooser.Unavailable):
        chooser.portal("Pick")


def test_zenity_is_asked_when_there_is_no_portal(monkeypatch):
    asked = []
    monkeypatch.setattr(chooser, "portal", lambda *a, **k: (_ for _ in ()).throw(chooser.Unavailable("no portal")))
    monkeypatch.setattr(chooser, "zenity", lambda title, **k: asked.append((title, k)) or ["/tmp/z.pdf"])
    assert chooser.choose("Pick", multiple=True, filters=[("All files", ["*"])]) == ["/tmp/z.pdf"]
    assert asked == [("Pick", {"multiple": True, "filters": [("All files", ["*"])]})]


def test_neither_available_says_what_to_do(monkeypatch):
    unavailable = lambda *a, **k: (_ for _ in ()).throw(chooser.Unavailable("not here"))  # noqa: E731
    monkeypatch.setattr(chooser, "portal", unavailable)
    monkeypatch.setattr(chooser, "zenity", unavailable)
    with pytest.raises(chooser.Unavailable, match="drag files onto the library window"):
        chooser.choose("Pick")
    monkeypatch.setattr(chooser, "choose", unavailable)
    assert send.cmd_pick(argparse.Namespace(kind="any", title="Pick"))["ok"] is False
    assert send.cmd_send_pick(argparse.Namespace(folder=None, notify=False))["ok"] is False


def test_zenity_command_line_holds_no_file_names(monkeypatch):
    ran = []

    class Done:
        returncode, stdout = 0, "/tmp/a b.pdf\n/tmp/c.pdf\n"

    monkeypatch.setattr(chooser.shutil, "which", lambda name: "/usr/bin/zenity")
    monkeypatch.setattr(chooser.subprocess, "run", lambda command, **k: ran.append(command) or Done())
    assert chooser.zenity("Send", multiple=True, filters=[("Docs", ["*.pdf"])]) == ["/tmp/a b.pdf", "/tmp/c.pdf"]
    assert ran == [["zenity", "--file-selection", "--title=Send", "--multiple", "--separator=\n",
                    "--file-filter=Docs | *.pdf"]]


def test_patterns_cover_both_cases():
    assert chooser.patterns([".PDF", "epub"]) == ["*.epub", "*.pdf", "*.EPUB", "*.PDF"]


def test_send_dialog_offers_what_can_be_sent(monkeypatch):
    asked = {}
    monkeypatch.setattr(chooser, "choose", lambda title, **k: asked.update(title=title, **k) or [])
    assert send.pick_files() == []
    assert asked["title"] == "Send to reMarkable" and asked["multiple"] is True
    (label, globs), all_files = asked["filters"]
    assert label == "Documents and images" and all_files == ("All files", ["*"])
    assert {g[1:].lower() for g in globs} == send.DIRECT | send.IMAGES | send.TEXT


@pytest.mark.parametrize("kind, expects", [("image", "*.png"), ("template", "*.svg"), ("any", "*")])
def test_single_file_dialogs(monkeypatch, kind, expects):
    asked = {}
    monkeypatch.setattr(chooser, "choose", lambda title, **k: asked.update(title=title, **k) or ["/tmp/x.png"])
    r = send.cmd_pick(argparse.Namespace(kind=kind, title="Choose a sleep screen"))
    assert r == {"ok": True, "paths": ["/tmp/x.png"], "cancelled": False}
    assert asked["title"] == "Choose a sleep screen" and "multiple" not in asked
    assert expects in asked["filters"][0][1]
