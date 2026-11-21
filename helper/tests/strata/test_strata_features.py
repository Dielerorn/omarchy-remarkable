"""The provider's other three jobs: sending whole folders, saving a recent
document into the folder you are in, and badges on files that are on the
tablet. Every reply still goes through the restated Strata checks."""

from __future__ import annotations

import os
import time

import pytest

from strata_support import (RecordingHelper, activate, badges, document, folder, leaves, make, menu, provider,
                            rejected)

# ---------------------------------------------------------- sending folders


@pytest.fixture
def tree(tmp_path):
    """A folder with documents at two levels and things that are not sent."""
    top = tmp_path / "Course pack"
    (top / "Week 1").mkdir(parents=True)
    (top / "notes.md").write_text("# notes")
    (top / "Week 1" / "slides.pdf").write_bytes(b"%PDF")
    (top / "movie.mkv").write_bytes(b"x")
    return top


def test_a_folder_with_documents_can_be_sent(home, tree):
    home.library([folder("b", "Books")])
    helper = RecordingHelper()
    p = make(home, helper)
    actions = menu(p, [str(tree)])
    assert [a["label"] for a in actions] == ["My files", "Books"]
    reply = activate(p, [str(tree)], actions[1]["id"], actions[1]["context"])
    assert reply["outcome"] == {"status": "accepted", "accepted": 1, "total": 1}
    assert reply["message"] == "Sending the folder Course pack to Books."
    # The helper gets the folder itself and walks it: one command, one notification.
    assert helper.ran == [(str(home.helper), ["send", "--notify", "--folder=Books", str(tree)])]


def test_folders_and_files_together(home, tree, files):
    helper = RecordingHelper()
    p = make(home, helper)
    selection = [files[0], str(tree)]
    entry = menu(p, selection)[0]
    assert activate(p, selection, "send", entry["context"])["message"] == "Sending 2 items to My files."
    assert helper.sent == [("", selection)]


@pytest.mark.parametrize("contents", ["nothing", "only-other-types", "only-hidden", "only-links"])
def test_a_folder_with_nothing_to_send_is_not_offered(home, tmp_path, files, contents):
    d = tmp_path / "Folder"
    d.mkdir()
    if contents == "only-other-types":
        (d / "movie.mkv").write_bytes(b"x")
        (d / "sub").mkdir()
        (d / "sub" / "archive.zip").write_bytes(b"x")
    elif contents == "only-hidden":
        (d / ".secret.pdf").write_bytes(b"x")
        (d / ".git").mkdir()
        (d / ".git" / "readme.md").write_text("x")
    elif contents == "only-links":
        (d / "link.pdf").symlink_to(files[0])
        (d / "loop").symlink_to(d)
    assert menu(make(home), [str(d)]) == []


def test_a_document_deep_inside_counts(home, tmp_path):
    d = tmp_path / "Folder"
    (d / "a" / "b").mkdir(parents=True)
    (d / "a" / "b" / "paper.PDF").write_bytes(b"x")
    assert menu(make(home), [str(d)])


def test_a_folder_too_big_to_look_through_is_offered(home, tmp_path):
    """Past the bound the answer is "maybe": the helper finds out when it sends."""
    d = tmp_path / "Folder"
    d.mkdir()
    for i in range(30):
        (d / f"clip{i}.mkv").write_bytes(b"x")
    assert provider.may_hold_sendable(str(d)) is False
    assert provider.may_hold_sendable(str(d), entries=10) is True
    deep = d / "1" / "2" / "3" / "4" / "5"
    deep.mkdir(parents=True)
    assert provider.may_hold_sendable(str(d)) is True  # stops at four levels without having seen it all


def test_a_folder_that_cannot_be_read_is_not_offered(home, tmp_path):
    d = tmp_path / "Locked"
    d.mkdir()
    (d / "a.pdf").write_bytes(b"x")
    d.chmod(0)
    try:
        if os.access(d, os.R_OK):
            pytest.skip("running as a user who can read anything")
        assert menu(make(home), [str(d)]) == []
    finally:
        d.chmod(0o700)


def test_a_folder_swapped_after_the_menu_is_not_sent(home, tree, tmp_path):
    helper = RecordingHelper()
    p = make(home, helper)
    entry = menu(p, [str(tree)])[0]
    tree.rename(tmp_path / "moved away")
    other = tmp_path / "Course pack"
    other.mkdir()
    (other / "private.pdf").write_bytes(b"x")
    assert "changed" in rejected(activate(p, [str(tree)], "send", entry["context"]), 1)
    assert helper.ran == []


def test_files_arriving_in_the_folder_do_not_cancel_the_send(home, tree):
    helper = RecordingHelper()
    p = make(home, helper)
    entry = menu(p, [str(tree)])[0]
    (tree / "late arrival.pdf").write_bytes(b"x")
    assert activate(p, [str(tree)], "send", entry["context"])["outcome"]["status"] == "accepted"


# ------------------------------------------------- getting a recent document


def library_with_documents(home, count=3):
    home.library([
        folder("b", "Books"),
        *[document(f"d{i}", f"Notebook {i}", modified=f"2026-11-{i + 1:02d}T10:00:00Z") for i in range(count)],
    ])


def test_recent_documents_newest_first_in_the_folders_menu(home, tmp_path):
    library_with_documents(home, 20)
    home.library([
        *[document(f"d{i}", f"Notebook {i}", modified=f"2026-11-{i + 1:02d}T10:00:00Z") for i in range(20)],
        document("old", "Binned", trashed=True, modified="2026-12-01T00:00:00Z"),
        document("t", "In trash", parent="trash", path="/trash/In trash", modified="2026-12-01T00:00:00Z"),
        folder("b", "Books"),
    ])
    actions = menu(make(home), [str(tmp_path)], background=True)
    assert [(a["id"], a["label"]) for a in actions] == [("get", "Get a recent document")]
    assert "placement" not in actions[0] and "context" not in actions[0]
    names = [c["label"] for c in actions[0]["children"]]
    assert names == [f"Notebook {i}" for i in range(19, 4, -1)]  # fifteen, newest first, nothing from the trash
    assert all(c["context"] for c in actions[0]["children"])


def test_same_named_documents_show_their_folder(home, tmp_path):
    home.library([
        folder("w", "Work"), folder("wm", "Meetings", parent="w", path="/Work/Meetings"),
        document("a", "Notes", modified="2026-11-03T00:00:00Z"),
        document("b", "Notes", parent="wm", path="/Work/Meetings/Notes", modified="2026-11-02T00:00:00Z"),
        document("c", "Sketches", modified="2026-11-01T00:00:00Z"),
    ])
    children = menu(make(home), [str(tmp_path)], background=True)[0]["children"]
    assert [c["label"] for c in children] == ["Notes — My files", "Notes — Meetings", "Sketches"]


def test_a_click_saves_that_document_into_the_folder(home, tmp_path):
    library_with_documents(home)
    helper = RecordingHelper()
    p = make(home, helper)
    here = tmp_path / "-Reading"  # a folder name that looks like an option
    here.mkdir()
    newest = menu(p, [str(here)], background=True)[0]["children"][0]
    reply = activate(p, [str(here)], newest["id"], newest["context"], background=True)
    assert reply["outcome"] == {"status": "accepted", "accepted": 1, "total": 1}
    assert reply["feedback"] == "notice" and reply["message"] == "Getting Notebook 2 as a PDF."
    assert helper.ran == [(str(home.helper), ["doc", "fetch", "d2", f"--dest={here}", "--notify"])]
    # A ticket is used once.
    assert "expired" in rejected(activate(p, [str(here)], newest["id"], newest["context"], id=3, background=True), 1)


def test_the_helpers_parser_takes_the_fetch_command(tmp_path):
    from rmbridge import cli
    args = cli.build_parser().parse_args(["doc", "fetch", "d2", f"--dest={tmp_path}/-Reading", "--notify"])
    assert args.id == "d2" and args.dest == f"{tmp_path}/-Reading" and args.notify


def test_not_offered_where_nothing_can_be_saved(home, tmp_path):
    library_with_documents(home)
    locked = tmp_path / "read only"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        if os.access(locked, os.W_OK):
            pytest.skip("running as a user who can write anywhere")
        assert menu(make(home), [str(locked)], background=True) == []
    finally:
        locked.chmod(0o700)
    assert menu(make(home), [str(tmp_path / "missing")], background=True) == []


def test_a_send_ticket_cannot_fetch_and_the_other_way_round(home, tmp_path, files):
    library_with_documents(home)
    helper = RecordingHelper()
    p = make(home, helper)
    doc = menu(p, [str(tmp_path)], background=True)[0]["children"][0]
    rejected(activate(p, [str(tmp_path)], doc["id"], doc["context"], background=False), 1)
    send = menu(p, files[:1])[0]
    rejected(activate(p, files[:1], send["id"], send["context"], background=True), 1)
    assert helper.ran == []


def test_folder_replaced_or_document_gone_between_menu_and_click(home, tmp_path):
    library_with_documents(home)
    helper = RecordingHelper()
    p = make(home, helper)
    here = tmp_path / "here"
    here.mkdir()
    doc = menu(p, [str(here)], background=True)[0]["children"][0]
    here.rename(tmp_path / "moved away")
    here.mkdir()  # same name, another folder
    assert "folder changed" in rejected(activate(p, [str(here)], doc["id"], doc["context"], background=True), 1)
    doc = menu(p, [str(here)], background=True)[0]["children"][0]
    time.sleep(0.01)
    home.library([folder("b", "Books")])  # deleted on the tablet meanwhile
    assert "no longer on the tablet" in rejected(activate(p, [str(here)], doc["id"], doc["context"], background=True), 1)
    assert helper.ran == []


def test_a_background_request_names_one_folder(home, tmp_path):
    reply = make(home).handle({"version": 1, "id": 1, "method": "menu", "background": True,
                               "paths": [str(tmp_path), str(tmp_path)]})
    assert reply["error"] == "invalid-request"


# ------------------------------------------------------------------ badges


def stamp(path):
    s = os.stat(path)
    return {"size": s.st_size, "mtime": s.st_mtime_ns}


def test_a_sent_file_is_marked_until_it_changes(home, files):
    home.library([document("d1", "report")])
    home.links({files[0]: {"doc": "d1", "way": "sent", **stamp(files[0])}})
    p = make(home)
    assert badges(p, files) == {files[0]: "synced"}
    with open(files[0], "ab") as f:
        f.write(b"edited")
    assert badges(p, files) == {files[0]: "changed"}


def test_a_saved_copy_follows_the_tablet(home, tmp_path):
    saved = tmp_path / "Notebook.pdf"
    saved.write_bytes(b"%PDF")
    home.library([document("d1", "Notebook", modified="2026-11-01T10:00:00Z")])
    home.links({str(saved): {"doc": "d1", "way": "got", "modified": "2026-11-01T10:00:00Z", **stamp(saved)}})
    p = make(home)
    assert badges(p, [str(saved)]) == {str(saved): "synced"}
    time.sleep(0.01)
    home.library([document("d1", "Notebook", modified="2026-11-05T08:00:00Z")])  # written on since
    assert badges(p, [str(saved)]) == {str(saved): "changed"}
    saved.write_bytes(b"%PDF edited on this computer")  # no longer the tablet's copy at all
    assert badges(p, [str(saved)]) == {}


@pytest.mark.parametrize("gone", ["deleted", "trashed", "file-missing", "unpaired", "plugin-removed"])
def test_no_badge_once_either_side_is_gone(home, files, gone):
    home.library([document("d1", "report", trashed=(gone == "trashed"))] if gone != "deleted" else [])
    home.links({files[0]: {"doc": "d1", "way": "sent", **stamp(files[0])}})
    if gone == "file-missing":
        os.unlink(files[0])
    elif gone == "unpaired":
        (home.config / "omarchy-remarkable" / "rmapi.conf").unlink()
    elif gone == "plugin-removed":
        home.helper.unlink()
    assert badges(make(home), files) == {}


def test_badges_appear_as_soon_as_the_record_does(home, files):
    """Strata asks again every few seconds; the provider re-reads the record
    whenever its file changes."""
    home.library([document("d1", "report")])
    p = make(home)
    assert badges(p, files) == {}
    home.links({files[0]: {"doc": "d1", "way": "sent", **stamp(files[0])}})
    assert badges(p, files) == {files[0]: "synced"}


def test_a_damaged_record_file_draws_nothing(home, files):
    home.library([document("d1", "report")])
    for content in ("not json", "[]", '{"files": []}', '{"files": {"%s": {"doc": 5}}}' % files[0],
                    '{"files": {"%s": {"doc": "d1", "way": "sent", "size": "big", "mtime": 1}}}' % files[0]):
        (home.data / "omarchy-remarkable" / "links.json").write_text(content)
        time.sleep(0.01)
        assert badges(make(home), files) == {}


def test_many_paths_in_one_question(home, tmp_path):
    home.library([document("d1", "report")])
    paths = []
    links = {}
    for i in range(200):
        f = tmp_path / f"f{i}.pdf"
        f.write_bytes(b"x")
        paths.append(str(f))
        if i % 2:
            links[str(f)] = {"doc": "d1", "way": "sent", **stamp(f)}
    home.links(links)
    assert len(badges(make(home), paths)) == 100
