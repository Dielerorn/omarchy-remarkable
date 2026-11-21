"""reMarkable in the Strata file manager, added on request: Send to… for
files and folders, recent documents in a folder's menu, and badges on files
that are on the tablet.

Strata (github.com/lgse/strata) loads "file providers" from
~/.config/strata/providers/<id>/: a provider.json naming a program that it
starts and asks for menu entries and badges. `strata add` writes ours there:
a copy of integrations/strata/provider.py with its icons, and a provider.json
that runs the copy with the system Python and tells it where this plugin's
command is.

It is a copy because Strata refuses a registration that is a link, and so a
removed plugin leaves a provider that simply offers nothing. Run `strata add`
again after a plugin update to refresh the copy (`strata status` says when it
is behind). Strata reads registrations at start and on Settings →
Integrations → Refresh.

Nothing is added until you ask (Settings → Desktop, or `omarchy-remarkable
strata add`), and removing touches only a registration this plugin wrote.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
from pathlib import Path

PROVIDER_ID = "remarkable"
PLUGIN_ID = "dielerorn.remarkable"
OWNER_KEY = "x-omarchy-plugin"
ICONS = {"logo": "logo.png", "synced": "synced.png", "changed": "changed.png"}
FILES = ("provider.py", *ICONS.values())
# Strata takes an absolute interpreter that only its owner (you or root) can change.
INTERPRETERS = ("/usr/bin/python3", "/bin/python3", "/usr/local/bin/python3")


def source_dir() -> Path:
    """The provider shipped beside this module, so the copy matches this code."""
    return Path(__file__).resolve().parents[2] / "integrations" / "strata"


def launcher() -> Path:
    plugin = os.environ.get("OMARCHY_REMARKABLE_PLUGIN") or Path(__file__).resolve().parents[2]
    return Path(plugin) / "bin" / "omarchy-remarkable"


def providers_dir() -> Path:
    # As Strata resolves it: a relative XDG_CONFIG_HOME is ignored.
    base = os.environ.get("XDG_CONFIG_HOME", "")
    root = Path(base) if os.path.isabs(base) else Path.home() / ".config"
    return root / "strata" / "providers"


def registration_dir() -> Path:
    return providers_dir() / PROVIDER_ID


def interpreter() -> str | None:
    return next((p for p in INTERPRETERS if os.access(p, os.X_OK)), None)


def manifest(python: str) -> dict:
    target = registration_dir()
    return {
        "version": 1,
        "id": PROVIDER_ID,
        "name": "reMarkable",
        "category": "devices",
        # -I: nothing from the environment or the current folder is imported.
        "command": [python, "-I", "-B", str(target / "provider.py"), "--helper", str(launcher())],
        "icon": "logo",
        "icons": dict(ICONS),
        OWNER_KEY: PLUGIN_ID,
    }


def _stored() -> dict | None:
    try:
        value = json.loads((registration_dir() / "provider.json").read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _ours() -> bool:
    stored = _stored()
    return bool(stored) and stored.get(OWNER_KEY) == PLUGIN_ID


def _current() -> bool:
    """The registration is what `add` would write now."""
    stored = _stored()
    python = interpreter()
    if not stored or not python or stored != manifest(python):
        return False
    try:
        return all((registration_dir() / name).read_bytes() == (source_dir() / name).read_bytes()
                   for name in FILES)
    except OSError:
        return False


def status() -> dict:
    target = registration_dir()
    ours = _ours()
    return {
        "strata": bool(shutil.which("strata")) or providers_dir().parent.is_dir(),
        "sendTo": ours,
        "sendToTaken": (target.exists() or target.is_symlink()) and not ours,
        "sendToCurrent": ours and _current(),
        "sendToOff": ours and (target / "disabled").exists(),
    }


def _write(path: Path, data: bytes) -> None:
    """Whole file or nothing, owner-only: Strata skips a registration that
    group or others could change."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def add() -> dict:
    target = registration_dir()
    if (target.exists() or target.is_symlink()) and not _ours():
        return {"ok": False, "error": f"{target} exists and isn't ours; leaving it alone"}
    python = interpreter()
    if not python:
        return {"ok": False, "error": "no system python3 (looked in /usr/bin, /bin and /usr/local/bin)"}
    missing = [name for name in FILES if not (source_dir() / name).is_file()]
    if missing:
        return {"ok": False, "error": f"{source_dir() / missing[0]} is missing from the plugin"}
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    target.chmod(0o700)
    for name in FILES:
        _write(target / name, (source_dir() / name).read_bytes())
    # Last, so Strata never loads a manifest whose program isn't there yet.
    _write(target / "provider.json", (json.dumps(manifest(python), indent=2) + "\n").encode())
    return {"ok": True, **status()}


def remove() -> dict:
    target = registration_dir()
    removed: list[str] = []
    if _ours():
        # provider.json first: without it Strata no longer runs the rest.
        for name in ("provider.json", *FILES, "disabled"):
            try:
                (target / name).unlink()
                removed.append(str(target / name))
            except FileNotFoundError:
                pass
        try:
            target.rmdir()
        except OSError:
            pass  # something else was put in there; it stays
    return {"ok": True, "removed": removed, **status()}


def register(sub) -> None:
    p = sub.add_parser("strata", help="optional reMarkable menus and badges in the Strata file manager")
    ssub = p.add_subparsers(dest="action", required=True)
    s = ssub.add_parser("status")
    s.set_defaults(func=lambda a: {"ok": True, **status()})
    s = ssub.add_parser("add", help="add it, or refresh it after a plugin update")
    s.set_defaults(func=lambda a: add())
    s = ssub.add_parser("remove", help="remove what this plugin added")
    s.set_defaults(func=lambda a: remove())
