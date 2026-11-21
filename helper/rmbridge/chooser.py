"""Ask for files with the desktop's own file dialog.

The dialog comes from the desktop portal (org.freedesktop.portal.FileChooser),
so it is whichever chooser the desktop is set up to use: Strata's, where
Strata is the file manager, or the GTK one. The portal answers with a signal
addressed to the connection that asked, so one D-Bus connection is held from
the request until the answer.

Without a portal, zenity is asked instead, if it is installed.
"""

from __future__ import annotations

import secrets
import shutil
import subprocess
import time
from urllib.parse import unquote, urlparse

ANSWER_SECONDS = 600  # a dialog nobody answers must not keep the helper alive forever
PORTAL_SECONDS = 25   # the portal may have to be started first

# A filter is (label, [glob, ...]).
Filter = tuple[str, list[str]]


class Unavailable(Exception):
    """No file dialog could be shown."""


def patterns(extensions) -> list[str]:
    """Globs for these extensions in both cases: matching is case-sensitive."""
    exts = sorted({e.lower().lstrip(".") for e in extensions})
    return [f"*.{e}" for e in exts] + [f"*.{e.upper()}" for e in exts]


def _path(uri: str) -> str | None:
    parsed = urlparse(uri)
    return unquote(parsed.path) if parsed.scheme == "file" and parsed.path.startswith("/") else None


def portal(title: str, *, multiple: bool = False, filters: list[Filter] | None = None,
           answer_seconds: float = ANSWER_SECONDS) -> list[str]:
    """Paths chosen in the portal's dialog; [] when it was cancelled."""
    try:
        from jeepney import DBusAddress, HeaderFields, MatchRule, MessageType, message_bus, new_method_call
        from jeepney.io.blocking import open_dbus_connection
    except ImportError as e:
        raise Unavailable(str(e)) from e

    chooser = DBusAddress("/org/freedesktop/portal/desktop", bus_name="org.freedesktop.portal.Desktop",
                          interface="org.freedesktop.portal.FileChooser")
    token = "omarchy_remarkable_" + secrets.token_hex(8)
    options: dict = {"handle_token": ("s", token), "multiple": ("b", multiple)}
    if filters:
        shaped = [(label, [(0, glob) for glob in globs]) for label, globs in filters]
        options["filters"] = ("a(sa(us))", shaped)
        options["current_filter"] = ("(sa(us))", shaped[0])
    try:
        conn = open_dbus_connection(bus="SESSION")
    except Exception as e:  # no session bus
        raise Unavailable(f"no session bus: {e}") from e
    with conn:
        # Listen before asking: the request's path follows from our name and
        # the token, and an answer must not slip past between the two.
        expected = f"/org/freedesktop/portal/desktop/request/{conn.unique_name[1:].replace('.', '_')}/{token}"
        rule = MatchRule(type="signal", interface="org.freedesktop.portal.Request", member="Response")
        try:
            conn.send_and_get_reply(message_bus.AddMatch(rule), timeout=10)
            with conn.filter(rule, bufsize=8) as answers:
                reply = conn.send_and_get_reply(
                    new_method_call(chooser, "OpenFile", "ssa{sv}", ("", title, options)), timeout=PORTAL_SECONDS)
                if reply.header.message_type != MessageType.method_return:
                    raise Unavailable(str(reply.body[0]) if reply.body else "the portal refused")
                handles = {expected, reply.body[0]}  # older portals choose the path themselves
                deadline = time.monotonic() + answer_seconds
                while True:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return []
                    try:
                        signal = conn.recv_until_filtered(answers, timeout=left)
                    except TimeoutError:
                        return []
                    if signal.header.fields.get(HeaderFields.path) not in handles:
                        continue
                    code, results = signal.body
                    if code != 0:  # 1: cancelled, 2: the dialog ended some other way
                        return []
                    uris = results.get("uris", ("as", []))[1]
                    return [p for p in (_path(u) for u in uris) if p]
        except Unavailable:
            raise
        except (TimeoutError, OSError, ConnectionError) as e:
            raise Unavailable(f"the desktop portal did not answer: {e}") from e


def zenity(title: str, *, multiple: bool = False, filters: list[Filter] | None = None) -> list[str]:
    if not shutil.which("zenity"):
        raise Unavailable("zenity is not installed")
    command = ["zenity", "--file-selection", f"--title={title}"]
    if multiple:
        command += ["--multiple", "--separator=\n"]
    for label, globs in filters or []:
        command.append(f"--file-filter={label} | {' '.join(globs)}")
    proc = subprocess.run(command, capture_output=True, text=True)
    return [line for line in proc.stdout.splitlines() if line.strip()] if proc.returncode == 0 else []


def choose(title: str, *, multiple: bool = False, filters: list[Filter] | None = None) -> list[str]:
    """Paths the user picked, [] if they cancelled; Unavailable if there is
    no way to ask."""
    try:
        return portal(title, multiple=multiple, filters=filters)
    except Unavailable as first:
        try:
            return zenity(title, multiple=multiple, filters=filters)
        except Unavailable:
            raise Unavailable(f"no file chooser available ({first}); drag files onto the library window instead")
