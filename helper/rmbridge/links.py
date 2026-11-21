"""Which files on this computer are also on the tablet.

Sending a file, or saving a document from the tablet into a folder, leaves a
record here: the file's path, its size and modification time at that moment,
and the document it belongs to. The Strata provider reads the records to
badge those files, and `doc fetch` uses them to tell a file it wrote itself
(safe to refresh in place) from one that merely has the same name.

Paths are kept as given, without following links, because that is how a file
manager names the file it asks about.
"""

from __future__ import annotations

import fcntl
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from . import config

MAX_LINKS = 2000
SENT = "sent"  # a local file uploaded to the tablet
GOT = "got"    # a PDF of a tablet document saved here


def links_file() -> Path:
    return config.DATA_DIR / "links.json"


@contextmanager
def _locked() -> Iterator[None]:
    """Several sends can finish at once, each in its own process."""
    config.RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    with open(config.RUNTIME_DIR / "links.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _key(path: Path | str) -> str:
    return os.path.abspath(os.fspath(path))


def load() -> dict[str, dict]:
    try:
        files = json.loads(links_file().read_text()).get("files", {})
    except (OSError, ValueError, AttributeError):
        return {}
    return files if isinstance(files, dict) else {}


def lookup(path: Path | str) -> dict | None:
    link = load().get(_key(path))
    return link if isinstance(link, dict) else None


def unchanged(path: Path | str, link: dict) -> bool:
    """The file is still exactly what was sent or saved."""
    try:
        s = os.stat(path, follow_symlinks=False)
    except OSError:
        return False
    return (s.st_size, s.st_mtime_ns) == (link.get("size"), link.get("mtime"))


def record(path: Path | str, doc_id: str, way: str, *, folder: str = "", modified: str = "") -> None:
    """Remember that `path`, as it is right now, is document `doc_id`."""
    if not doc_id:
        return
    s = os.stat(path, follow_symlinks=False)
    with _locked():
        files = load()
        files[_key(path)] = {"doc": doc_id, "way": way, "size": s.st_size, "mtime": s.st_mtime_ns,
                             "folder": folder.strip("/"), "modified": modified, "at": time.time()}
        if len(files) > MAX_LINKS:
            newest = sorted(files, key=lambda k: files[k].get("at", 0), reverse=True)[:MAX_LINKS]
            files = {k: files[k] for k in newest}
        config.write_json_atomic(links_file(), {"version": 1, "files": files})


def forget(path: Path | str) -> None:
    with _locked():
        files = load()
        if files.pop(_key(path), None) is not None:
            config.write_json_atomic(links_file(), {"version": 1, "files": files})
