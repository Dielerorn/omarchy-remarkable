"""The Strata provider: what it offers in Send to…, and what a click starts.

`strata_accepts` restates the checks Strata 1.2.1 runs on every reply
(src/services/file_providers/protocol.rs); a reply that fails them makes
Strata disconnect the provider, so every menu built here goes through it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest

from strata_support import (PROVIDER_FILE, RecordingHelper, activate, folder, leaves, make, menu, provider,
                            rejected, strata_accepts)

# ------------------------------------------------------------------- menus


def test_takes_the_file_types_the_helper_sends():
    from rmbridge import send
    assert provider.SUFFIXES == send.DIRECT | send.IMAGES | send.TEXT


def test_one_entry_when_the_tablet_has_no_folders(home, files):
    home.library([{"id": "d1", "name": "A document", "folder": False, "parent": "", "path": "/A document"}])
    actions = menu(make(home), files)
    assert [(a["id"], a["label"], a["placement"]) for a in actions] == [("send", "reMarkable", "send-to-entry")]
    assert actions[0]["context"]


def test_one_entry_before_the_library_was_ever_fetched(home, files):
    assert [a["placement"] for a in menu(make(home), files)] == ["send-to-entry"]


def test_folders_are_destinations(home, files):
    home.library([
        folder("w", "Work"),
        folder("b", "books"),
        folder("bf", "Fiction", parent="b", path="/books/Fiction"),
        folder("bt", "Tech", parent="b", path="/books/Tech"),
        {"id": "d1", "name": "A document", "folder": False, "parent": "", "path": "/A document"},
    ])
    actions = menu(make(home), files)
    assert [a["label"] for a in actions] == ["My files", "books", "Work"]  # sorted without regard to case
    assert all(a["placement"] == "send-to" for a in actions)
    books = actions[1]
    assert "context" not in books  # a branch only opens
    assert [c["label"] for c in books["children"]] == ["This folder", "Fiction", "Tech"]
    assert all("placement" not in c for c in books["children"])
    tokens = {leaf["context"] for leaf in leaves(actions)}
    assert len(tokens) == 1  # one ticket for the selection


def test_folder_setting_off_gives_one_entry(home, files):
    home.library([folder("w", "Work")])
    home.settings(strataFolders=False, uploadFolder="Inbox/Later")
    helper = RecordingHelper()
    p = make(home, helper)
    actions = menu(p, files[:1])
    assert [a["placement"] for a in actions] == ["send-to-entry"]
    reply = activate(p, files[:1], "send", actions[0]["context"])
    assert reply["outcome"]["status"] == "accepted" and reply["message"] == "Sending report.pdf to Later."
    assert helper.sent == [("Inbox/Later", files[:1])]


def test_trashed_and_unusable_folders_are_left_out(home, files):
    home.library([
        folder("ok", "Keep"),
        folder("t1", "Binned", trashed=True),
        folder("t2", "In the bin", parent="trash", path="/trash/In the bin"),
        folder("trash", "trash"),
        folder("nl", "Two\nlines", path="/Two\nlines"),
        folder("hd", "a<<b", path="/a<<b"),
        folder("sl", "a/b", path="/a/b"),
        folder("orphan", "Lost", parent="gone", path="/Lost"),
        {"id": "x", "name": "Not a folder", "folder": False, "parent": "", "path": "/Not a folder"},
        "junk", {"folder": True},
    ])
    assert [a["label"] for a in menu(make(home), files)] == ["My files", "Keep"]


@pytest.mark.parametrize("shape", ["wide", "deep", "bushy", "long-names"])
def test_any_library_stays_within_stratas_bounds(home, files, shape):
    entries = []
    if shape == "wide":
        entries = [folder(f"f{i}", f"Folder {i:03d}") for i in range(300)]
    elif shape == "deep":
        parent, path = "", ""
        for i in range(12):
            path += f"/L{i}"
            entries.append(folder(f"l{i}", f"L{i}", parent=parent, path=path))
            parent = f"l{i}"
    elif shape == "bushy":
        for i in range(10):
            entries.append(folder(f"t{i}", f"Top {i}"))
            for j in range(10):
                entries.append(folder(f"t{i}s{j}", f"Sub {j}", parent=f"t{i}", path=f"/Top {i}/Sub {j}"))
                for k in range(3):
                    entries.append(folder(f"t{i}s{j}k{k}", f"Leaf {k}", parent=f"t{i}s{j}",
                                          path=f"/Top {i}/Sub {j}/Leaf {k}"))
    else:
        entries = [folder(f"n{i}", ("Ünïcödé naming " * 20) + str(i)) for i in range(5)]
    home.library(entries)
    p = make(home)
    actions = menu(p, files)  # menu() asserts strata_accepts
    assert actions[0]["label"] == "My files"
    # Every leaf can be activated and names a real folder path.
    paths = {e["path"].strip("/") for e in entries} | {""}
    ticket = p.tickets[(False, tuple(files))]
    assert {leaf["id"] for leaf in leaves(actions)} == set(ticket.targets)
    assert {dest for dest, _ in ticket.targets.values()} <= paths


def test_deep_folders_keep_four_levels_and_stay_reachable(home, files):
    parent, path, entries = "", "", []
    for i in range(6):
        path += f"/L{i}"
        entries.append(folder(f"l{i}", f"L{i}", parent=parent, path=path))
        parent = f"l{i}"
    home.library(entries)
    p = make(home)
    menu(p, files)
    reachable = {dest for dest, _ in p.tickets[(False, tuple(files))].targets.values()}
    assert reachable == {"", "L0", "L0/L1", "L0/L1/L2", "L0/L1/L2/L3"}


@pytest.mark.parametrize("kind", ["empty-folder", "unsupported", "symlink", "missing", "mixed"])
def test_nothing_offered_for_what_cannot_be_sent(home, files, tmp_path, kind):
    home.library([folder("w", "Work")])
    other = tmp_path / "other"
    other.mkdir()
    if kind == "empty-folder":
        paths = [str(other)]
    elif kind == "unsupported":
        (other / "movie.mkv").write_bytes(b"x")
        paths = [str(other / "movie.mkv")]
    elif kind == "symlink":
        (other / "link.pdf").symlink_to(files[0])
        paths = [str(other / "link.pdf")]
    elif kind == "missing":
        paths = [str(other / "gone.pdf")]
    else:  # the whole selection or nothing
        (other / "movie.mkv").write_bytes(b"x")
        paths = [files[0], str(other / "movie.mkv")]
    assert menu(make(home), paths) == []


def test_nothing_to_get_from_a_tablet_without_documents(home, tmp_path):
    home.library([folder("w", "Work")])
    assert menu(make(home), [str(tmp_path)], background=True) == []


def test_nothing_offered_without_a_cloud_login(home, files):
    (home.config / "omarchy-remarkable" / "rmapi.conf").unlink()
    assert menu(make(home), files) == []


def test_nothing_offered_once_the_plugin_is_gone(home, files):
    home.helper.unlink()
    assert menu(make(home), files) == []


def test_library_changes_show_up_in_the_next_menu(home, files):
    home.library([folder("w", "Work")])
    p = make(home)
    assert [a["label"] for a in menu(p, files)] == ["My files", "Work"]
    time.sleep(0.01)
    home.library([folder("w", "Work"), folder("a", "Articles")])
    assert [a["label"] for a in menu(p, files)] == ["My files", "Articles", "Work"]


def test_no_badges_on_files_that_were_never_sent(home, files):
    reply = make(home).handle({"version": 1, "id": 7, "method": "query", "paths": files, "background": False})
    assert reply == {"version": 1, "id": 7, "decorations": []}


# -------------------------------------------------------------- activation


def test_a_click_sends_the_selection_to_that_folder(home, files):
    home.library([folder("b", "Books"), folder("bf", "Fiction", parent="b", path="/Books/Fiction")])
    helper = RecordingHelper()
    p = make(home, helper)
    actions = menu(p, files)
    fiction = actions[1]["children"][1]
    reply = activate(p, files, fiction["id"], fiction["context"])
    assert reply["outcome"] == {"status": "accepted", "accepted": 3, "total": 3}
    assert reply["feedback"] == "notice" and reply["message"] == "Sending 3 files to Fiction."
    assert helper.ran == [(str(home.helper), ["send", "--notify", "--folder=Books/Fiction", *files])]


def test_this_folder_and_my_files(home, files):
    home.library([folder("b", "Books"), folder("bf", "Fiction", parent="b", path="/Books/Fiction")])
    helper = RecordingHelper()
    p = make(home, helper)
    here = menu(p, files[:1])[1]["children"][0]
    assert activate(p, files[:1], here["id"], here["context"])["message"] == "Sending report.pdf to Books."
    root = menu(p, files[:1])[0]
    assert activate(p, files[:1], root["id"], root["context"])["message"] == "Sending report.pdf to My files."
    assert [folder for folder, _ in helper.sent] == ["Books", ""]


def test_a_ticket_sends_once(home, files):
    helper = RecordingHelper()
    p = make(home, helper)
    entry = menu(p, files)[0]
    assert activate(p, files, "send", entry["context"])["outcome"]["status"] == "accepted"
    assert "expired" in rejected(activate(p, files, "send", entry["context"], id=3), 3)
    assert len(helper.sent) == 1


def test_stale_or_foreign_requests_are_refused(home, files):
    home.library([folder("w", "Work")])
    helper = RecordingHelper()
    clock = [100.0]
    p = provider.Provider(provider.Plugin(), helper, clock=lambda: clock[0])
    root = menu(p, files)[0]
    rejected(activate(p, files, root["id"], "not-the-token"), 3)
    rejected(activate(p, files, "f-unknown", root["context"]), 3)
    rejected(activate(p, files[:2], root["id"], root["context"]), 2)  # another selection
    clock[0] += provider.TICKET_SECONDS + 1
    rejected(activate(p, files, root["id"], root["context"]), 3)
    assert helper.sent == []


def test_a_file_changed_after_the_menu_is_not_sent(home, files):
    helper = RecordingHelper()
    p = make(home, helper)
    entry = menu(p, files)[0]
    with open(files[0], "ab") as f:
        f.write(b"more")
    assert "changed" in rejected(activate(p, files, "send", entry["context"]), 3)
    assert helper.sent == []


def test_a_file_swapped_for_another_is_not_sent(home, files):
    helper = RecordingHelper()
    p = make(home, helper)
    entry = menu(p, files[:1])[0]
    os.unlink(files[0])
    os.symlink("/etc/hostname", files[0])
    rejected(activate(p, files[:1], "send", entry["context"]), 1)
    assert helper.sent == []


def test_helper_failure_is_reported(home, files):
    helper = RecordingHelper()
    helper.error = provider.Unavailable("The reMarkable helper could not be started.")
    p = make(home, helper)
    entry = menu(p, files)[0]
    assert rejected(activate(p, files, "send", entry["context"]), 3) == "The reMarkable helper could not be started."


def test_losing_the_login_between_menu_and_click(home, files):
    helper = RecordingHelper()
    p = make(home, helper)
    entry = menu(p, files)[0]
    (home.config / "omarchy-remarkable" / "rmapi.conf").unlink()
    assert "Connect" in rejected(activate(p, files, "send", entry["context"]), 3)
    assert helper.sent == []


@pytest.mark.parametrize("request_", [
    {"version": 2, "id": 1, "method": "menu", "paths": ["/a.pdf"], "background": False},
    {"version": 1, "id": -1, "method": "menu", "paths": ["/a.pdf"], "background": False},
    {"version": 1, "id": 1, "method": "menu", "paths": [], "background": False},
    {"version": 1, "id": 1, "method": "menu", "paths": ["relative.pdf"], "background": False},
    {"version": 1, "id": 1, "method": "menu", "paths": ["/a.pdf"], "background": "no"},
    {"version": 1, "id": 1, "method": "menu", "paths": ["/a.pdf"] * 201, "background": False},
])
def test_invalid_requests_get_an_error_reply(home, request_):
    reply = make(home).handle(request_)
    assert reply["error"] == "invalid-request" and "actions" not in reply and "outcome" not in reply


def test_unknown_method(home):
    reply = make(home).handle({"version": 1, "id": 4, "method": "rename", "paths": ["/a.pdf"], "background": False})
    assert reply["error"] == "unsupported-method" and reply["id"] == 4


# ---------------------------------------------------------- the real program


def run_provider(home, lines, wait=0.0):
    """Start the script as Strata does and exchange JSON lines with it."""
    proc = subprocess.Popen([sys.executable, "-I", "-B", str(PROVIDER_FILE), "--helper", str(home.helper)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd="/", text=True,
                            env={**os.environ})
    replies = []
    try:
        for line in lines:
            if callable(line):
                line = line(replies)
            proc.stdin.write(json.dumps(line) + "\n")
            proc.stdin.flush()
            replies.append(json.loads(proc.stdout.readline()))
        time.sleep(wait)
    finally:
        proc.stdin.close()
        proc.wait(5)
    return replies


def test_end_to_end_names_reach_the_helper_on_stdin_only(home, tmp_path):
    odd = tmp_path / "docs" / 'A "quoted" name, with\ttab & ünïcode.pdf'
    odd.parent.mkdir()
    odd.write_bytes(b"%PDF-1.4")
    home.library([folder("x", "-Dashed first")])
    paths = [str(odd)]

    def click(replies):
        target = replies[-1]["actions"][1]
        return {"version": 1, "id": 2, "method": "activate", "paths": paths, "background": False,
                "action": target["id"], "context": target["context"]}

    started = time.monotonic()
    replies = run_provider(home, [
        {"version": 1, "id": 1, "method": "menu", "paths": paths, "background": False},
        click,
    ])
    assert time.monotonic() - started < 6  # Strata gives a request eight seconds
    assert strata_accepts(replies[0]["actions"])
    assert replies[1]["outcome"] == {"status": "accepted", "accepted": 1, "total": 1}
    assert replies[1]["feedback"] == "notice"
    for _ in range(50):
        if home.received.exists() and home.received.stat().st_size:
            break
        time.sleep(0.1)
    got = json.loads(home.received.read_text())
    assert got["argv"] == ["--stdin-args"]  # nothing private on the command line
    assert json.loads(got["stdin"]) == ["send", "--notify", "--folder=-Dashed first", str(odd)]


def test_the_helpers_own_parser_takes_what_the_provider_writes(home, files):
    """The line handed over on stdin is a valid `send` command, including an
    empty folder (the top level) and a folder name that starts with a dash."""
    from rmbridge import cli
    parser = cli.build_parser()
    for dest in ("", "-Dashed first", "Books/Science fiction"):
        args = parser.parse_args(["send", "--notify", "--folder=" + dest, *files])
        assert args.folder == dest and args.files == files and args.notify


def test_upload_continues_after_strata_stops_the_provider(home, files):
    """Strata kills the provider's process group when it closes; the helper
    runs in a session of its own and finishes."""
    marker = home.root / "finished"
    home.install_helper(
        "#!/usr/bin/env python3\n"
        "import sys, time\n"
        "sys.stdin.readline()\n"
        "time.sleep(1.2)\n"
        f"open({str(marker)!r}, 'w').write('done')\n"
    )
    proc = subprocess.Popen([sys.executable, "-I", "-B", str(PROVIDER_FILE), "--helper", str(home.helper)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd="/", text=True,
                            process_group=0)

    def ask(request):
        proc.stdin.write(json.dumps(request) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    entry = ask({"version": 1, "id": 1, "method": "menu", "paths": files, "background": False})["actions"][0]
    reply = ask({"version": 1, "id": 2, "method": "activate", "paths": files, "background": False,
                 "action": entry["id"], "context": entry["context"]})
    assert reply["outcome"]["status"] == "accepted"
    os.killpg(proc.pid, 9)
    proc.wait(5)
    for _ in range(40):
        if marker.exists():
            break
        time.sleep(0.1)
    assert marker.read_text() == "done"


def test_a_helper_that_fails_at_once_is_a_rejection(home, files):
    home.install_helper("#!/bin/sh\nexit 3\n")
    p = provider.Provider(provider.Plugin(), provider.Helper())
    entry = menu(p, files)[0]
    assert "stopped" in rejected(activate(p, files, "send", entry["context"]), 3)


def test_malformed_input_ends_the_program(home):
    proc = subprocess.run([sys.executable, "-I", "-B", str(PROVIDER_FILE)], input="not json\n",
                          capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0 and proc.stdout == ""
