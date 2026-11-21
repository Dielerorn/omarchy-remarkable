"""Shared by the Strata tests: the provider loaded from
integrations/strata/provider.py the way Strata runs it (a lone script, not
part of the helper package), and a pretend home holding the plugin's files.

A module of its own, not conftest.py: every test folder here has a conftest,
and `import conftest` gives whichever one pytest loaded last."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

HELPER = Path(__file__).resolve().parents[2]
PLUGIN = HELPER.parent
PROVIDER_FILE = PLUGIN / "integrations" / "strata" / "provider.py"
sys.path.insert(0, str(HELPER))


def _load_provider():
    spec = importlib.util.spec_from_file_location("strata_provider", PROVIDER_FILE)
    module = importlib.util.module_from_spec(spec)
    sys.modules["strata_provider"] = module
    before = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # no __pycache__ beside the shipped script
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = before
    return module


provider = _load_provider()


def folder(id, name, parent="", path=None, **extra):
    return {"id": id, "name": name, "folder": True, "parent": parent, "trashed": False,
            "path": path if path is not None else "/" + name, **extra}


class Home:
    """XDG folders under tmp_path holding what the plugin would have written."""

    def __init__(self, root: Path):
        self.root = root
        self.config = root / "config"
        self.data = root / "data"
        self.helper = self.config / "omarchy" / "plugins" / "dielerorn.remarkable" / "bin" / "omarchy-remarkable"
        self.received = root / "received.json"

    def pair(self):
        f = self.config / "omarchy-remarkable" / "rmapi.conf"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("devicetoken: abc\nusertoken: def\n")

    def settings(self, **values):
        f = self.config / "omarchy-remarkable" / "settings.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(values))

    def links(self, files):
        f = self.data / "omarchy-remarkable" / "links.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"version": 1, "files": files}))

    def library(self, entries):
        f = self.data / "omarchy-remarkable" / "library.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"fetched": 1.0, "entries": entries}))

    def install_helper(self, script: str | None = None):
        """A stand-in for bin/omarchy-remarkable that records its command
        line and what it was given on stdin, then stays alive like an upload."""
        self.helper.parent.mkdir(parents=True, exist_ok=True)
        self.helper.write_text(script or (
            "#!/usr/bin/env python3\n"
            "import json, sys, time\n"
            f"json.dump({{'argv': sys.argv[1:], 'stdin': sys.stdin.readline()}}, open({str(self.received)!r}, 'w'))\n"
            "time.sleep(1.5)\n"
        ))
        self.helper.chmod(0o755)


def document(id, name, parent="", path=None, modified="2026-11-01T10:00:00Z", **extra):
    return {"id": id, "name": name, "folder": False, "parent": parent, "trashed": False,
            "path": path if path is not None else "/" + name, "modified": modified, **extra}


class RecordingHelper:
    """Stands in for the provider's Helper: remembers the helper command
    lines it was asked to run instead of starting anything."""

    def __init__(self):
        self.ran = []
        self.error = None

    def reap(self):
        pass

    def run(self, helper, arguments):
        if self.error:
            raise self.error
        self.ran.append((str(helper), list(arguments)))

    @property
    def sent(self):
        """(cloud folder, paths) of every `send` that was started."""
        return [(a[2].removeprefix("--folder="), a[3:]) for _, a in self.ran if a[0] == "send"]


# What Strata 1.2.1 checks on every reply (src/services/file_providers/protocol.rs).
# A reply that fails makes Strata disconnect the provider.

SLUG = re.compile(r"[A-Za-z0-9-]{1,64}\Z")
ICONS = {"logo", "synced", "changed"}


def strata_accepts(actions) -> bool:
    count = 0
    ids = set()

    def visit(nodes, depth):
        nonlocal count
        if depth > 4:
            return False
        for a in nodes:
            count += 1
            text = a.get("label", "")
            context = a.get("context")
            if (count > 64 or not SLUG.match(a.get("id", "")) or a["id"] in ids or not text
                    or len(text.encode()) > 128 or any(ord(c) < 32 or 127 <= ord(c) < 160 for c in text)
                    or (a.get("icon") is not None and a["icon"] not in ICONS)
                    or (context is not None and (not context or len(context.encode()) > 2048))):
                return False
            ids.add(a["id"])
            children = a.get("children")
            if children is not None and (not children or context is not None or not visit(children, depth + 1)):
                return False
        return True

    return visit(actions, 1)


def leaves(actions):
    for a in actions:
        if "children" in a:
            yield from leaves(a["children"])
        else:
            yield a


def make(home, helper=None):
    return provider.Provider(provider.Plugin(), helper or RecordingHelper())


def menu(p, paths, background=False):
    reply = p.handle({"version": 1, "id": 1, "method": "menu", "paths": paths, "background": background})
    assert reply["id"] == 1 and "error" not in reply
    assert strata_accepts(reply["actions"])
    return reply["actions"]


def activate(p, paths, action, context, id=2, background=False):
    return p.handle({"version": 1, "id": id, "method": "activate", "paths": paths, "background": background,
                     "action": action, "context": context})


def rejected(reply, total):
    assert reply["outcome"] == {"status": "rejected", "accepted": 0, "total": total}
    assert "feedback" not in reply and reply["message"]
    return reply["message"]


def _control(text) -> bool:
    return any((ord(c) < 32 and c not in "\n\r\t") or 127 <= ord(c) < 160 for c in text)


def strata_accepts_badges(decorations, asked) -> bool:
    return len(decorations) <= 200 and all(
        d["path"] in asked and d["path"].startswith("/") and len(d["path"].encode()) <= 16384
        and len(d.get("description", "").encode()) <= 512 and not _control(d.get("description", ""))
        and d.get("priority", 0) in (0, 1, 2) and (d.get("badge") is None or d["badge"] in ICONS)
        for d in decorations)


def badges(p, paths):
    reply = p.handle({"version": 1, "id": 9, "method": "query", "paths": paths, "background": False})
    assert "error" not in reply and strata_accepts_badges(reply["decorations"], paths)
    return {d["path"]: d["badge"] for d in reply["decorations"]}
