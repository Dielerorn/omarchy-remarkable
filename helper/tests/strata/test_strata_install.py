"""`omarchy-remarkable strata add|remove|status`: the registration Strata
loads, written on request and removed only if it is ours.

`strata_loads` restates what Strata 1.2.1 requires of a registration before
it will run it (src/services/file_providers.rs, `load`)."""

from __future__ import annotations

import json
import os
import stat
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from strata_support import PLUGIN
from rmbridge import cli, strata


def _trusted(path: Path, directory: bool) -> bool:
    try:
        m = os.lstat(path)
    except OSError:
        return False
    return (not stat.S_ISLNK(m.st_mode) and stat.S_ISDIR(m.st_mode) == directory
            and (directory or stat.S_ISREG(m.st_mode)) and m.st_uid in (os.getuid(), 0)
            and m.st_mode & 0o022 == 0)


def strata_loads(directory: Path) -> bool:
    if not _trusted(directory, True) or not _trusted(directory / "provider.json", False):
        return False
    m = json.loads((directory / "provider.json").read_text())
    command = m.get("command", [])
    if (m.get("version") != 1 or m.get("id") != directory.name or not m.get("name", "x").strip()
            or len(m.get("name", "").encode()) > 64 or not command or len(command) > 16
            or len(m.get("icons", {})) > 16 or (m.get("icon") and m["icon"] not in m.get("icons", {}))
            or any(len(c) > 4096 or "\0" in c for c in command)):
        return False
    if not os.path.isabs(command[0]) or not _trusted(Path(os.path.realpath(command[0])), False):
        return False
    for name in m.get("icons", {}).values():
        icon = directory / name
        if "/" in name or not name.endswith(".png") or not _trusted(icon, False):
            return False
        data = icon.read_bytes()
        width, height = struct.unpack(">II", data[16:24])
        if len(data) > 65536 or not data.startswith(b"\x89PNG\r\n\x1a\n") or not (1 <= width <= 256 and 1 <= height <= 256):
            return False
    return True


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("OMARCHY_REMARKABLE_PLUGIN", str(tmp_path / "plugin"))
    return home


def reg(home: Path) -> Path:
    return home / ".config/strata/providers/remarkable"


def test_nothing_until_asked(env):
    st = strata.status()
    assert st["sendTo"] is False and st["sendToTaken"] is False and st["sendToCurrent"] is False
    assert not reg(env).exists()


def test_add_writes_a_registration_strata_accepts(env, tmp_path):
    os.umask(0o022)  # even when run outside the helper's own 077
    r = strata.add()
    assert r["ok"] and r["sendTo"] and r["sendToCurrent"] and not r["sendToOff"]
    d = reg(env)
    assert strata_loads(d)
    assert sorted(p.name for p in d.iterdir()) == ["changed.png", "logo.png", "provider.json", "provider.py", "synced.png"]
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in d.iterdir())
    m = json.loads((d / "provider.json").read_text())
    assert m["id"] == "remarkable" and m["name"] == "reMarkable" and m["category"] == "devices"
    python, *flags, script, option, helper = m["command"]
    assert python in strata.INTERPRETERS and flags == ["-I", "-B"]
    assert script == str(d / "provider.py") and option == "--helper"
    assert helper == f"{tmp_path}/plugin/bin/omarchy-remarkable"
    assert (d / "provider.py").read_bytes() == (PLUGIN / "integrations/strata/provider.py").read_bytes()
    assert m["icon"] == "logo" and m["icons"] == {"logo": "logo.png", "synced": "synced.png", "changed": "changed.png"}


def test_the_registered_command_answers_strata(env, tmp_path):
    strata.add()
    command = json.loads((reg(env) / "provider.json").read_text())["command"]
    request = {"version": 1, "id": 1, "method": "menu", "paths": [str(tmp_path)], "background": True}
    proc = subprocess.run(command, input=json.dumps(request) + "\n", capture_output=True, text=True,
                          cwd="/", timeout=20)
    assert json.loads(proc.stdout) == {"version": 1, "id": 1, "actions": []}


def test_respects_xdg_config_home(env, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert strata.add()["ok"]
    assert strata_loads(tmp_path / "cfg/strata/providers/remarkable")
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative/ignored")  # Strata ignores a relative one too
    assert strata.registration_dir() == env / ".config/strata/providers/remarkable"


def test_a_copy_from_an_older_plugin_is_noticed_and_refreshed(env):
    strata.add()
    (reg(env) / "provider.py").write_text("# an older provider\n")
    st = strata.status()
    assert st["sendTo"] and not st["sendToCurrent"]
    assert strata.add()["sendToCurrent"]


def test_moving_the_plugin_is_noticed(env, tmp_path, monkeypatch):
    strata.add()
    monkeypatch.setenv("OMARCHY_REMARKABLE_PLUGIN", str(tmp_path / "elsewhere"))
    assert not strata.status()["sendToCurrent"]
    strata.add()
    assert json.loads((reg(env) / "provider.json").read_text())["command"][-1] == f"{tmp_path}/elsewhere/bin/omarchy-remarkable"


def test_switched_off_in_strata_stays_off(env):
    strata.add()
    (reg(env) / "disabled").touch()
    assert strata.status()["sendToOff"]
    assert strata.add()["sendToOff"]  # refreshing doesn't turn it back on
    strata.remove()
    assert not reg(env).exists()


def test_someone_elses_registration_is_left_alone(env):
    d = reg(env)
    d.mkdir(parents=True)
    theirs = json.dumps({"version": 1, "id": "remarkable", "command": ["/usr/bin/true"]})
    (d / "provider.json").write_text(theirs)
    st = strata.status()
    assert st["sendToTaken"] and not st["sendTo"]
    assert strata.add()["ok"] is False
    assert strata.remove()["removed"] == []
    assert (d / "provider.json").read_text() == theirs


def test_remove_takes_only_our_files(env):
    strata.add()
    (reg(env) / "notes.txt").write_text("mine")
    r = strata.remove()
    assert r["ok"] and not r["sendTo"] and len(r["removed"]) == 5
    assert [p.name for p in reg(env).iterdir()] == ["notes.txt"]


def test_remove_then_nothing_is_left(env):
    strata.add()
    strata.remove()
    assert not reg(env).exists()
    assert strata.remove() == {"ok": True, "removed": [], **strata.status()}


def test_commands_are_wired_into_the_cli(env, capsys):
    assert cli.main(["strata", "add"]) == 0
    assert json.loads(capsys.readouterr().out)["sendTo"] is True
    assert cli.main(["strata", "status"]) == 0
    assert json.loads(capsys.readouterr().out)["sendToCurrent"] is True
    assert cli.main(["strata", "remove"]) == 0
    assert json.loads(capsys.readouterr().out)["sendTo"] is False


def test_the_folder_setting_exists_and_defaults_on():
    from rmbridge import config
    assert config.DEFAULTS["strataFolders"] is True
    assert config.coerce("strataFolders", "false") is False


@pytest.mark.parametrize("name", sorted(strata.ICONS.values()))
def test_shipped_icons_are_within_stratas_limits(name):
    data = (PLUGIN / "integrations/strata" / name).read_bytes()
    width, height = struct.unpack(">II", data[16:24])
    assert data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) <= 65536 and width <= 256 and height <= 256


def test_the_provider_only_names_badges_the_registration_declares():
    from strata_support import provider
    assert {provider.SYNCED, provider.CHANGED} <= set(strata.ICONS)


def test_provider_runs_on_the_system_python_alone():
    """Strata starts it with the system interpreter in isolated mode: no
    plugin environment, so nothing outside the standard library."""
    code = ("import ast, sys\n"
            f"tree = ast.parse(open({str(PLUGIN / 'integrations/strata/provider.py')!r}).read())\n"
            "names = {a.name.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}\n"
            "names |= {n.module.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}\n"
            "print(sorted(names - set(sys.stdlib_module_names)))\n")
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "[]"
