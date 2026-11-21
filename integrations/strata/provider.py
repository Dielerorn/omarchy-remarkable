#!/usr/bin/python3
# SPDX-License-Identifier: MIT
"""reMarkable in the Strata file manager.

An external file provider (protocol 1, docs/file-providers.md in the Strata
repository). Strata starts this program and exchanges JSON lines with it on
stdin and stdout. It offers:

- Send to… → reMarkable for files and folders, into the tablet's top level
  or one of its folders;
- "Get a recent document" in a folder's own menu, which saves an annotated
  PDF of that document there;
- a badge on files that are on the tablet, and a different one when the two
  copies no longer match.

Everything is answered from what the plugin already keeps on disk (settings,
the cached library, its record of sent and saved files) plus the names and
dates of the selected files: never the network, never a file's contents. The
work itself is handed to the plugin's helper, which runs in the background
and shows a desktop notification when it is done.

Standard library only: the system Python runs it without the plugin's
environment, so a menu is answered at once.
"""

from collections import Counter, OrderedDict, defaultdict, deque
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata

PLUGIN_ID = "dielerorn.remarkable"
# What `omarchy-remarkable send` takes: PDF and EPUB as they are; images,
# text, Markdown and HTML become tablet-sized PDFs.
SUFFIXES = frozenset({
    ".pdf", ".epub",
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff",
    ".txt", ".md", ".markdown", ".html", ".htm",
})
MAX_FRAME = 1024 * 1024
# Strata's bounds for one menu: nodes in the whole tree, and levels.
NODE_LIMIT = 64
DEPTH_LIMIT = 4
LABEL_BYTES = 96
TICKET_SECONDS = 120
STARTUP_SECONDS = 0.75
RECENT_DOCUMENTS = 15
# How far into a selected folder a menu looks for something it could send.
SCAN_ENTRIES = 2000
SCAN_DEPTH = 4
ROOT_LABEL = "My files"  # what the tablet calls its top level
HERE_LABEL = "This folder"
GET_LABEL = "Get a recent document"
SYNCED, CHANGED = "synced", "changed"  # badge icons declared in provider.json
TRASH = "trash"


class Unavailable(Exception):
    """The work is known not to have started."""


@dataclass
class Ticket:
    token: str
    paths: tuple
    identities: tuple
    expires: float
    targets: dict  # action id -> (cloud folder or document id, label)


def _xdg(var, fallback):
    value = os.environ.get(var)
    return Path(value) if value else Path.home() / fallback


class Plugin:
    """What the plugin keeps on disk, read-only, and its helper command."""

    def __init__(self, helper=None):
        config = _xdg("XDG_CONFIG_HOME", ".config")
        data = _xdg("XDG_DATA_HOME", ".local/share") / "omarchy-remarkable"
        self.settings_file = config / "omarchy-remarkable" / "settings.json"
        self.login_file = config / "omarchy-remarkable" / "rmapi.conf"
        self.library_file = data / "library.json"
        self.links_file = data / "links.json"
        self.helper = Path(helper) if helper else config / "omarchy" / "plugins" / PLUGIN_ID / "bin" / "omarchy-remarkable"
        self._cache = {}

    def installed(self):
        return self.helper.is_file() and os.access(self.helper, os.X_OK)

    def paired(self):
        try:
            return "devicetoken" in self.login_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False

    def ready(self):
        return self.installed() and self.paired()

    def settings(self):
        try:
            stored = json.loads(self.settings_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            stored = {}
        stored = stored if isinstance(stored, dict) else {}
        folders = stored.get("strataFolders", True)
        upload = stored.get("uploadFolder", "")
        return {
            "folders": folders if isinstance(folders, bool) else True,
            "uploadFolder": upload.strip("/") if isinstance(upload, str) else "",
        }

    def _read(self, path, shape, empty):
        """A JSON file's contents after `shape`, read again only when the file changes."""
        try:
            s = os.stat(path)
        except OSError:
            self._cache.pop(path, None)
            return empty
        stamp = (s.st_mtime_ns, s.st_size, s.st_ino)
        cached = self._cache.get(path)
        if cached is None or cached[0] != stamp:
            try:
                value = shape(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError, AttributeError, TypeError):
                value = empty
            cached = self._cache[path] = (stamp, value)
        return cached[1]

    def _library(self):
        def shape(data):
            entries = data.get("entries", [])
            entries = entries if isinstance(entries, list) else []
            documents = [e for e in entries if _document(e)]
            # Newest first; the dates are ISO text, so they sort as written.
            documents.sort(key=lambda e: (e["modified"], e["id"]), reverse=True)
            return {"folders": [e for e in entries if _folder(e)], "documents": documents,
                    "by_id": {e["id"]: e for e in documents}}
        return self._read(self.library_file, shape, {"folders": [], "documents": [], "by_id": {}})

    def folders(self):
        """The tablet's folders, from the plugin's cached library."""
        return self._library()["folders"]

    def recent(self, count=RECENT_DOCUMENTS):
        return self._library()["documents"][:count]

    def documents(self):
        return self._library()["by_id"]

    def links(self):
        """Files the plugin sent to the tablet or saved from it: path -> record."""
        def shape(data):
            files = data.get("files", {})
            return {path: link for path, link in files.items() if _link(link)} if isinstance(files, dict) else {}
        return self._read(self.links_file, shape, {})


def _unsafe(text):
    """True for a name the helper could not hand to the cloud tool: line
    breaks, control characters, or the "<<" its shell reads as a heredoc."""
    return "<<" in text or any(unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") for c in text)


def _entry(e):
    return (
        isinstance(e, dict) and not e.get("trashed")
        and isinstance(e.get("id"), str) and e["id"] not in ("", TRASH)
        and isinstance(e.get("parent"), str) and e["parent"] != TRASH
        and isinstance(e.get("name"), str) and e["name"].strip()
        and isinstance(e.get("path"), str) and e["path"].startswith("/")
        and not e["path"].startswith("/" + TRASH + "/")
    )


def _folder(e):
    return _entry(e) and e.get("folder") is True and "/" not in e["name"] and not _unsafe(e["path"])


def _document(e):
    return _entry(e) and e.get("folder") is False and isinstance(e.get("modified"), str)


def _link(link):
    return (isinstance(link, dict) and isinstance(link.get("doc"), str) and link.get("way") in ("sent", "got")
            and type(link.get("size")) is int and type(link.get("mtime")) is int)


def label(text, limit=LABEL_BYTES):
    """Plain menu text within Strata's label bound."""
    clean = " ".join("".join(" " if unicodedata.category(c) == "Cc" else c for c in text).split())
    if len(clean.encode("utf-8")) > limit:
        clean = clean.encode("utf-8")[:limit - 3].decode("utf-8", "ignore").rstrip() + "…"
    return clean or "Untitled"


def _id(prefix, value):
    return prefix + "-" + hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()[:32]


def folder_menu(folders, limit=NODE_LIMIT, depth_limit=DEPTH_LIMIT):
    """The tablet's top level and folders as a menu tree, plus where each
    leaf sends. A folder with subfolders opens a submenu whose first item is
    the folder itself. Shallow levels are filled first; a folder whose
    subfolders no longer fit in Strata's bounds stays a plain destination.
    Returns (actions, {leaf id: (cloud folder, label)})."""
    by_parent = defaultdict(list)
    known = {f["id"] for f in folders}
    for f in folders:
        by_parent[f["parent"]].append(f)
    for group in by_parent.values():
        group.sort(key=lambda f: (f["name"].casefold(), f["name"], f["id"]))

    def leaf(f):
        node = {"id": _id("f", f["id"]), "label": label(f["name"])}
        targets[node["id"]] = (f["path"].strip("/"), node["label"])
        return node

    targets = {"root": ("", ROOT_LABEL)}
    actions = [{"id": "root", "label": ROOT_LABEL}]
    count = 1
    queue = deque()
    # Top level: parent "" on the tablet. A folder whose parent is missing
    # from the cache cannot be placed, so it is left out.
    for f in by_parent.get("", [])[:limit - count]:
        node = leaf(f)
        actions.append(node)
        queue.append((f, node, 1))
        count += 1
    while queue:
        f, node, depth = queue.popleft()
        children = [c for c in by_parent.get(f["id"], []) if c["id"] in known]
        if not children or depth >= depth_limit or count + 1 + len(children) > limit:
            continue
        # The folder becomes a branch; "This folder" keeps it reachable.
        target = targets.pop(node["id"])
        here = {"id": _id("h", f["id"]), "label": HERE_LABEL}
        targets[here["id"]] = target
        node["id"] = _id("b", f["id"])
        node["children"] = [here]
        count += 1
        for c in children:
            child = leaf(c)
            node["children"].append(child)
            queue.append((c, child, depth + 1))
            count += 1
    return actions, targets


def recent_menu(documents):
    """One branch listing documents, newest first, and which document each
    leaf is. Two documents with the same name also show their folder.
    Returns (actions, {leaf id: (document id, label)})."""
    names = Counter(label(d["name"]) for d in documents)
    targets = {}
    children = []
    for d in documents[:NODE_LIMIT - 1]:
        text = label(d["name"])
        if names[text] > 1:
            parent = d["path"].strip("/").rsplit("/", 1)
            text = label(f"{d['name']} — {parent[0].rsplit('/', 1)[-1] if len(parent) == 2 else ROOT_LABEL}")
        node = {"id": _id("d", d["id"]), "label": text}
        targets[node["id"]] = (d["id"], label(d["name"], 80))
        children.append(node)
    return ([{"id": "get", "label": GET_LABEL, "children": children}] if children else []), targets


def sendable(name):
    return os.path.splitext(name)[1].lower() in SUFFIXES


def may_hold_sendable(folder, entries=SCAN_ENTRIES, depth_limit=SCAN_DEPTH):
    """False only when the folder was looked through and holds nothing the
    tablet takes. Names alone are read, to a bound; past it the answer is
    "maybe", and the helper finds out when it sends."""
    queue = deque([(folder, 1)])
    seen = 0
    while queue:
        directory, depth = queue.popleft()
        try:
            with os.scandir(directory) as it:
                for e in it:
                    seen += 1
                    if seen > entries:
                        return True
                    if e.name.startswith(".") or e.is_symlink():
                        continue
                    if e.is_dir(follow_symlinks=False):
                        if depth >= depth_limit:
                            return True
                        queue.append((e.path, depth + 1))
                    elif sendable(e.name) and e.is_file(follow_symlinks=False):
                        return True
        except OSError:
            if directory == folder:
                return False
    return False


def identities(paths):
    """Files of a kind the tablet takes, and folders that may hold some,
    pinned to what they are now."""
    result = []
    for path in paths:
        s = os.stat(path, follow_symlinks=False)
        if stat.S_ISDIR(s.st_mode):
            if not may_hold_sendable(path):
                raise ValueError("nothing in this folder can be sent")
            # A folder's contents may still be arriving; it is pinned as a place.
            result.append((s.st_dev, s.st_ino, "folder"))
        elif stat.S_ISREG(s.st_mode) and sendable(path):
            result.append((s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns))
        else:
            raise ValueError("not something the tablet takes")
    return tuple(result)


def place(folder):
    """A folder a document can be saved into, pinned to what it is now."""
    s = os.stat(folder)
    if not stat.S_ISDIR(s.st_mode) or not os.access(folder, os.W_OK | os.X_OK):
        raise ValueError("not a folder that can be written to")
    return ((s.st_dev, s.st_ino),)


class Helper:
    """Starts `omarchy-remarkable` on its own, outside the process group
    Strata stops with this provider, so an upload outlives the menu and the
    file manager."""

    def __init__(self, startup=STARTUP_SECONDS):
        self.startup = startup
        self.children = []

    def reap(self):
        self.children = [child for child in self.children if child.poll() is None]

    def run(self, helper, arguments):
        self.reap()
        # File names and folders go to the helper on stdin, never on its
        # command line: every local account can read the process list.
        line = json.dumps(arguments, ensure_ascii=True)
        try:
            with tempfile.TemporaryFile() as handoff:
                handoff.write(line.encode("ascii") + b"\n")
                handoff.flush()
                handoff.seek(0)
                child = subprocess.Popen(
                    [str(helper), "--stdin-args"], cwd="/", stdin=handoff,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                )
        except OSError as error:
            raise Unavailable("The reMarkable helper could not be started.") from error
        try:
            code = child.wait(self.startup)
        except subprocess.TimeoutExpired:
            self.children.append(child)
            return
        if code != 0:
            raise Unavailable("The reMarkable helper stopped before it did anything.")


class Provider:
    def __init__(self, plugin, helper, clock=time.monotonic):
        self.plugin = plugin
        self.helper = helper
        self.clock = clock
        self.tickets = OrderedDict()

    def ticket(self, background, paths, found, targets):
        now = self.clock()
        key = (background, tuple(paths))
        t = self.tickets.get(key)
        if t is None or t.identities != found or t.expires < now:
            t = Ticket(secrets.token_hex(24), key[1], found, now + TICKET_SECONDS, targets)
            self.tickets[key] = t
        # Folders and documents can change between two refreshes of an open menu.
        t.targets = targets
        self.tickets.move_to_end(key)
        while len(self.tickets) > 64:
            self.tickets.popitem(last=False)
        return t

    # ------------------------------------------------------------- badges

    def decorations(self, paths):
        if not self.plugin.ready():
            return []
        links = self.plugin.links()
        if not links:
            return []
        documents = self.plugin.documents()
        result = []
        for path in paths:
            link = links.get(path)
            document = documents.get(link["doc"]) if link else None
            if document is None:  # never sent, or no longer on the tablet
                continue
            try:
                s = os.stat(path, follow_symlinks=False)
            except OSError:
                continue
            same = (s.st_size, s.st_mtime_ns) == (link["size"], link["mtime"])
            if link["way"] == "sent":
                badge, text = ((SYNCED, "On your reMarkable") if same
                               else (CHANGED, "Changed on this computer since it was sent to your reMarkable"))
            elif not same:
                continue  # edited here since it was saved: no longer the tablet's copy
            elif document["modified"] == link.get("modified"):
                badge, text = SYNCED, "Saved from your reMarkable, up to date"
            else:
                badge, text = CHANGED, "Newer on your reMarkable; get it again to update this copy"
            result.append({"path": path, "badge": badge, "description": text})
        return result

    # -------------------------------------------------------------- menus

    def menu(self, paths, background):
        if not self.plugin.ready():
            return []
        if background:
            return self.get_menu(paths[0])
        try:
            found = identities(paths)
        except (OSError, ValueError):
            return []
        settings = self.plugin.settings()
        folders = self.plugin.folders() if settings["folders"] else []
        if not folders:
            # One click: Strata draws this leaf as the whole Send to… entry.
            folder = settings["uploadFolder"]
            targets = {"send": (folder, label(folder.rsplit("/", 1)[-1]) if folder else ROOT_LABEL)}
            t = self.ticket(False, paths, found, targets)
            return [{"id": "send", "label": "reMarkable", "placement": "send-to-entry", "context": t.token}]
        actions, targets = folder_menu(folders)
        t = self.ticket(False, paths, found, targets)
        for node in actions:
            node["placement"] = "send-to"
        return self.with_token(actions, t.token)

    def get_menu(self, folder):
        """A folder's own menu: recent documents to save here."""
        try:
            found = place(folder)
        except (OSError, ValueError):
            return []
        actions, targets = recent_menu(self.plugin.recent())
        if not actions:
            return []
        t = self.ticket(True, [folder], found, targets)
        return self.with_token(actions, t.token)

    def with_token(self, actions, token):
        for node in actions:
            if "children" in node:
                self.with_token(node["children"], token)
            else:
                node["context"] = token
        return actions

    # --------------------------------------------------------- activation

    def activate(self, request):
        paths = request["paths"]
        total = len(paths)
        background = request["background"]

        def result(status, message):
            return {"message": message, "outcome": {
                "status": status, "accepted": total if status == "accepted" else 0, "total": total,
            }, **({"feedback": "notice"} if status == "accepted" else {})}

        t = self.tickets.get((background, tuple(paths)))
        action = request.get("action")
        if (t is None or t.token != request.get("context") or action not in t.targets
                or t.expires < self.clock()):
            return result("rejected", "This menu expired. Reopen the right-click menu.")
        # Used up before the helper starts, so a lost reply cannot act twice.
        del self.tickets[(background, t.paths)]
        target, name = t.targets[action]
        try:
            if not self.plugin.installed():
                raise Unavailable("The reMarkable plugin is no longer installed.")
            if not self.plugin.paired():
                raise Unavailable("Connect to the reMarkable cloud in the reMarkable window first.")
            if background:
                return result("accepted", self.get(paths[0], t, target, name))
            return result("accepted", self.send(paths, t, target, name))
        except Unavailable as error:
            return result("rejected", str(error))
        except (OSError, ValueError):
            return result("rejected", "The selection is no longer available.")

    def send(self, paths, t, folder, name):
        found = identities(paths)
        if found != t.identities:
            raise Unavailable("The selection changed. Reopen the right-click menu.")
        if not all(os.access(path, os.R_OK | (os.X_OK if len(seen) == 3 else 0)) for path, seen in zip(paths, found)):
            raise Unavailable("One or more selected items cannot be read.")
        self.helper.run(self.plugin.helper, ["send", "--notify", "--folder=" + folder, *paths])
        if len(paths) > 1:
            what = f"{len(paths)} items" if any(len(seen) == 3 for seen in found) else f"{len(paths)} files"
        else:
            what = ("the folder " if len(found[0]) == 3 else "") + label(os.path.basename(paths[0].rstrip("/")), 80)
        return f"Sending {what} to {name}."

    def get(self, folder, t, document, name):
        try:
            if place(folder) != t.identities:
                raise ValueError("another folder")
        except (OSError, ValueError):
            raise Unavailable("This folder changed or can no longer be written to.") from None
        if document not in self.plugin.documents():
            raise Unavailable("That document is no longer on the tablet.")
        self.helper.run(self.plugin.helper, ["doc", "fetch", document, "--dest=" + folder, "--notify"])
        return f"Getting {name} as a PDF."

    def handle(self, request):
        reply = {"version": 1, "id": request.get("id", 0)}
        paths = request.get("paths")
        try:
            valid_paths = (isinstance(paths, list) and 1 <= len(paths) <= 200
                and all(isinstance(p, str) and p.startswith("/") and "\0" not in p
                        and len(p.encode("utf-8")) <= 16384 for p in paths))
        except UnicodeError:
            valid_paths = False
        if (request.get("version") != 1 or not valid_paths
                or type(request.get("id")) is not int or request["id"] < 0
                or type(request.get("background")) is not bool
                or (request["background"] and len(paths) != 1)):
            return {**reply, "error": "invalid-request", "message": "Invalid provider request."}
        method = request.get("method")
        if method == "query":
            return {**reply, "decorations": self.decorations(paths)}
        if method == "menu":
            return {**reply, "actions": self.menu(paths, request["background"])}
        if method == "activate":
            return {**reply, **self.activate(request)}
        return {**reply, "error": "unsupported-method", "message": "Unsupported provider method."}


def helper_argument(argv):
    """`--helper PATH`: the plugin's command, written at registration."""
    if len(argv) == 2 and argv[0] == "--helper" and argv[1].startswith("/"):
        return argv[1]
    return None


def main(argv=None, helper=None):
    plugin = Plugin(helper_argument(sys.argv[1:] if argv is None else argv))
    helper = helper if helper is not None else Helper()
    provider = Provider(plugin, helper)
    stdin = sys.stdin.buffer
    try:
        while True:
            frame = stdin.readline(MAX_FRAME + 1)
            if not frame.endswith(b"\n"):
                return
            try:
                request = json.loads(frame)
                if not isinstance(request, dict):
                    raise ValueError("Expected an object")
            except (ValueError, UnicodeError):
                return
            print(json.dumps(provider.handle(request), ensure_ascii=True), flush=True)
            helper.reap()
    except (BrokenPipeError, KeyboardInterrupt):
        pass


if __name__ == "__main__":
    main()
