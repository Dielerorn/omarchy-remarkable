"""Sending a whole folder, the record of what is on the tablet, and saving a
tablet document into any folder."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import pytest

from rmbridge import cli, cloud, config, library, links, render, send


def sent(fake_cloud):
    return sorted((u["folder"] or "", u["name"]) for u in fake_cloud.uploads)


def run_send(files, folder=None, notify=True, name=None):
    return send.cmd_send(argparse.Namespace(files=[str(f) for f in files], folder=folder, name=name, notify=notify))


@pytest.fixture
def pack(tmp_path):
    top = tmp_path / "Course pack"
    (top / "Week 1" / "Extra").mkdir(parents=True)
    (top / "syllabus.pdf").write_bytes(b"%PDF syllabus")
    (top / "notes.md").write_text("# notes")
    (top / "Week 1" / "slides.pdf").write_bytes(b"%PDF slides")
    (top / "Week 1" / "Extra" / "diagram.PNG").write_bytes(b"png")
    (top / "lecture.mkv").write_bytes(b"video")
    (top / "download.pdf.part").write_bytes(b"half")
    (top / ".hidden.pdf").write_bytes(b"x")
    (top / ".git").mkdir()
    (top / ".git" / "README.md").write_text("x")
    (top / "elsewhere.pdf").symlink_to("/etc/hostname")
    (top / "loop").symlink_to(top)
    return top


# ----------------------------------------------------------------- the plan


def test_plan_mirrors_the_folder(pack):
    plan = [(str(f.relative_to(pack)), where) for f, where in send.folder_plan(pack, "")]
    assert plan == [
        ("notes.md", "Course pack"),
        ("syllabus.pdf", "Course pack"),
        ("Week 1/Extra/diagram.PNG", "Course pack/Week 1/Extra"),
        ("Week 1/slides.pdf", "Course pack/Week 1"),
    ]


def test_plan_goes_inside_the_chosen_tablet_folder(pack):
    assert {where for _, where in send.folder_plan(pack, "/Books/2026/")} == {
        "Books/2026/Course pack", "Books/2026/Course pack/Week 1", "Books/2026/Course pack/Week 1/Extra"}


def test_plan_cleans_names_the_cloud_tool_cannot_take(tmp_path):
    odd = tmp_path / "a<<b\nc"
    (odd / "x\ty").mkdir(parents=True)
    (odd / "x\ty" / "f.pdf").write_bytes(b"x")
    (_, where), = send.folder_plan(odd, "")
    assert where == "a<b c/x y" and not cloud.framing_unsafe(where)


def test_plan_refuses_more_than_one_send_should_carry(tmp_path, monkeypatch):
    monkeypatch.setattr(send, "MAX_FOLDER_FILES", 3)
    d = tmp_path / "Many"
    d.mkdir()
    for i in range(3):
        (d / f"{i}.pdf").write_bytes(b"x")
    assert len(send.folder_plan(d, "")) == 3
    (d / "one more.pdf").write_bytes(b"x")
    with pytest.raises(ValueError, match="more than 3 files"):
        send.folder_plan(d, "")


def test_plan_stops_at_a_depth(tmp_path, monkeypatch):
    monkeypatch.setattr(send, "MAX_FOLDER_DEPTH", 2)
    d = tmp_path / "Deep"
    (d / "a" / "b").mkdir(parents=True)
    (d / "top.pdf").write_bytes(b"x")
    (d / "a" / "second.pdf").write_bytes(b"x")
    (d / "a" / "b" / "third.pdf").write_bytes(b"x")
    assert [f.name for f, _ in send.folder_plan(d, "")] == ["second.pdf", "top.pdf"]


# ----------------------------------------------------------------- the send


def test_send_a_folder(pack, fake_cloud, notifications):
    r = run_send([pack], folder="Books")
    assert r["ok"] and not r["errors"]
    assert sent(fake_cloud) == [
        ("Books/Course pack", "notes"), ("Books/Course pack", "syllabus"),
        ("Books/Course pack/Week 1", "slides"), ("Books/Course pack/Week 1/Extra", "diagram"),
    ]
    assert notifications == [("Sent to reMarkable", "4 documents: notes, syllabus, diagram…", {})]


def test_send_a_folder_to_the_default_folder(pack, fake_cloud):
    config.save_settings({**config.load_settings(), "uploadFolder": "Inbox"})
    run_send([pack])
    assert {where for where, _ in sent(fake_cloud)} == {
        "Inbox/Course pack", "Inbox/Course pack/Week 1", "Inbox/Course pack/Week 1/Extra"}


def test_files_and_a_folder_in_one_send(pack, tmp_path, fake_cloud, notifications):
    single = tmp_path / "single.pdf"
    single.write_bytes(b"%PDF")
    r = run_send([single, pack], folder="")
    assert r["ok"] and len(r["sent"]) == 5
    assert ("", "single") in sent(fake_cloud)


def test_a_folder_with_nothing_to_send_says_so(tmp_path, fake_cloud, notifications):
    d = tmp_path / "Videos"
    d.mkdir()
    (d / "a.mkv").write_bytes(b"x")
    r = run_send([d])
    assert not r["ok"] and "nothing in Videos can be sent" in r["error"]
    assert notifications[0][0] == "Couldn't send to reMarkable" and notifications[0][2] == {"urgency": "critical"}
    assert fake_cloud.uploads == []


def test_part_of_a_send_failing_is_reported_with_what_did_arrive(pack, tmp_path, fake_cloud, notifications, monkeypatch):
    real = send.send_file

    def flaky(src, folder=None, name=None):
        if Path(src).name == "slides.pdf":
            raise cloud.CloudError("the cloud said no")
        return real(src, folder, name)

    monkeypatch.setattr(send, "send_file", flaky)
    r = run_send([pack], folder="")
    assert not r["ok"] and len(r["sent"]) == 3 and len(r["errors"]) == 1
    assert notifications == [("Sent 3 of 4 to reMarkable", "slides.pdf: the cloud said no", {"urgency": "critical"})]


def test_the_command_line_takes_a_folder(pack, fake_cloud, capsys):
    assert cli.main(["send", "--folder=", str(pack)]) == 0
    assert len(fake_cloud.uploads) == 4


# --------------------------------------------------- what is on the tablet


def test_a_send_is_remembered_with_the_file_as_it_was(tmp_path, fake_cloud):
    f = tmp_path / "paper.pdf"
    f.write_bytes(b"%PDF paper")
    run_send([f], folder="Books")
    link = links.lookup(f)
    assert link["way"] == links.SENT and link["folder"] == "Books"
    assert link["doc"] == fake_cloud.library().find_path("/Books/paper").id
    assert links.unchanged(f, link)
    f.write_bytes(b"%PDF paper, second draft")
    assert not links.unchanged(f, link)


def test_every_file_of_a_folder_send_is_remembered(pack, fake_cloud):
    run_send([pack], folder="")
    assert {Path(p).name for p in links.load()} == {"notes.md", "syllabus.pdf", "slides.pdf", "diagram.PNG"}


def test_a_failed_send_is_not_remembered(tmp_path, fake_cloud, monkeypatch):
    f = tmp_path / "paper.pdf"
    f.write_bytes(b"x")
    monkeypatch.setattr(send, "send_file", lambda *a, **k: (_ for _ in ()).throw(cloud.CloudError("no")))
    run_send([f], notify=False)
    assert links.load() == {}


def test_records_are_private_and_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(links, "MAX_LINKS", 5)
    os.umask(0o077)
    for i in range(8):
        f = tmp_path / f"{i}.pdf"
        f.write_bytes(b"x")
        links.record(f, f"doc{i}", links.SENT)
    kept = links.load()
    assert len(kept) == 5 and str(tmp_path / "7.pdf") in kept and str(tmp_path / "0.pdf") not in kept
    assert links.links_file().stat().st_mode & 0o077 == 0
    links.forget(tmp_path / "7.pdf")
    assert links.lookup(tmp_path / "7.pdf") is None
    links.record(tmp_path / "1.pdf", "", links.SENT)  # no document id: nothing to remember
    assert len(links.load()) == 4


def test_a_broken_record_file_is_treated_as_empty(tmp_path):
    links.links_file().parent.mkdir(parents=True, exist_ok=True)
    for content in ("not json", "[]", '{"files": 3}'):
        links.links_file().write_text(content)
        assert links.load() == {} and links.lookup(tmp_path / "a.pdf") is None


# ----------------------------------------------- saving a document locally


class FakeDocument:
    def __init__(self, name):
        self.id, self.name = "doc-1", name


@pytest.fixture
def tablet(monkeypatch):
    """One document on the tablet, whose PDF says which version it is."""
    state = {"modified": "2026-11-01T10:00:00Z", "name": "Field notes", "renders": 0}

    def open_document(doc_id):
        e = cloud.Entry(id=doc_id, name=state["name"], is_folder=False, parent="p", modified=state["modified"],
                        path="/Trips/" + state["name"])
        return e, FakeDocument(state["name"])

    def export_pdf(d, target, **kw):
        state["renders"] += 1
        Path(target).write_bytes(f"%PDF {state['modified']}".encode())
        return Path(target)

    monkeypatch.setattr(library, "open_document", open_document)
    monkeypatch.setattr(render, "export_pdf", export_pdf)
    return state


@pytest.fixture
def here(tmp_path):
    d = tmp_path / "Reading"
    d.mkdir()
    return d


def test_fetch_saves_a_pdf_named_after_the_document(tablet, here):
    target, updated = library.fetch_into("doc-1", here)
    assert target == here / "Field notes.pdf" and updated is False
    assert target.read_bytes() == b"%PDF 2026-11-01T10:00:00Z"
    assert [p.name for p in here.iterdir()] == ["Field notes.pdf"]  # no leftovers
    link = links.lookup(target)
    assert (link["way"], link["doc"], link["modified"], link["folder"]) == (links.GOT, "doc-1", "2026-11-01T10:00:00Z", "Trips")


def test_fetching_again_refreshes_its_own_copy_in_place(tablet, here):
    first, _ = library.fetch_into("doc-1", here)
    tablet["modified"] = "2026-11-09T09:00:00Z"
    second, updated = library.fetch_into("doc-1", here)
    assert second == first and updated is True
    assert first.read_bytes() == b"%PDF 2026-11-09T09:00:00Z"
    assert links.lookup(first)["modified"] == "2026-11-09T09:00:00Z"


def test_a_file_that_is_not_its_own_is_never_replaced(tablet, here):
    mine = here / "Field notes.pdf"
    mine.write_bytes(b"my own unrelated file")
    target, updated = library.fetch_into("doc-1", here)
    assert target == here / "Field notes (2).pdf" and updated is False
    assert mine.read_bytes() == b"my own unrelated file"


def test_a_copy_edited_since_is_kept_and_a_new_one_written(tablet, here):
    first, _ = library.fetch_into("doc-1", here)
    first.write_bytes(b"%PDF with my own highlights added on the computer")
    second, updated = library.fetch_into("doc-1", here)
    assert second == here / "Field notes (2).pdf" and updated is False
    assert first.read_bytes() == b"%PDF with my own highlights added on the computer"


def test_another_documents_copy_is_not_replaced(tablet, here):
    first, _ = library.fetch_into("doc-1", here)
    other, updated = library.fetch_into("doc-2", here)  # same name, different document
    assert other != first and updated is False


def test_names_are_made_safe_for_a_file(tablet, here):
    tablet["name"] = 'Plan: "A/B" <draft>?'
    target, _ = library.fetch_into("doc-1", here)
    assert target.parent == here and target.name == "Plan- -A-B- -draft--.pdf"


def test_fetch_command_reports_and_notifies(tablet, here, notifications):
    r = library.cmd_fetch(argparse.Namespace(id="doc-1", dest=str(here), notify=True))
    assert r == {"ok": True, "path": str(here / "Field notes.pdf"), "updated": False}
    r = library.cmd_fetch(argparse.Namespace(id="doc-1", dest=str(here), notify=True))
    assert r["updated"] is True
    assert notifications == [("Saved from reMarkable", "Field notes.pdf in Reading", {}),
                             ("Updated from reMarkable", "Field notes.pdf in Reading", {})]


def test_fetch_failures_are_notified_too(tablet, here, notifications, monkeypatch):
    r = library.cmd_fetch(argparse.Namespace(id="doc-1", dest=str(here / "missing"), notify=True))
    assert r["ok"] is False and "is not a folder" in r["error"]
    monkeypatch.setattr(render, "export_pdf", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("page 3 is damaged")))
    r = library.cmd_fetch(argparse.Namespace(id="doc-1", dest=str(here), notify=True))
    assert r == {"ok": False, "error": "page 3 is damaged"}
    assert [n[0] for n in notifications] == ["Couldn't get it from reMarkable"] * 2
    assert list(here.iterdir()) == []


def test_fetch_through_the_command_line(tablet, here, capsys):
    assert cli.main(["doc", "fetch", "doc-1", f"--dest={here}"]) == 0
    assert (here / "Field notes.pdf").exists()
