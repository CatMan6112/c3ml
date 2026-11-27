import json, shutil, time

# more than one set of mods per install. the active profile is whatever is in the Layout right now.
# the others wait in C3ML/profiles/<name>/ with the same parts: plugins, patchers, config, disabled,
# disabled-patchers and state.json. switching moves the active ones out and the other ones in.
#
# BepInEx/core, C3ML/old and the doorstop hook are shared and stay put, so this works the same for a
# Steam install and for MOS:U where the launcher decides where BepInEx is.
#
# a switch writes C3ML/switch.json first. every move only happens when the file is still on the old
# side and the new side is free, so recover() can just run the whole thing again after a crash.

DEFAULT = "default"
BAD = set('/\\:*?"<>|')


def parts(layout):
    """(name in a stored profile, live folder) for each folder a profile owns"""
    return (("plugins", layout.plugins), ("patchers", layout.patchers),
            ("config", layout.bepinex / "config"), ("disabled", layout.disabled),
            ("disabled-patchers", layout.disabled_patchers))


def store(layout):
    return layout.c3ml / "profiles"


def _info_file(layout):
    return layout.c3ml / "profiles.json"


def _journal(layout):
    return layout.c3ml / "switch.json"


def active(layout):
    try:
        return json.loads(_info_file(layout).read_text())["active"]
    except (OSError, ValueError, KeyError, TypeError):
        return DEFAULT


def _set_active(layout, name):
    layout.c3ml.mkdir(parents=True, exist_ok=True)
    _info_file(layout).write_text(json.dumps({"active": name}, indent=1))


def names(layout):
    """every profile with the active one first and the rest by name"""
    now = active(layout)
    d = store(layout)
    rest = sorted((p.name for p in d.iterdir() if p.is_dir() and not p.name.startswith(".")),
                  key=str.lower) if d.is_dir() else []
    return [now] + [n for n in rest if n != now]


def count(layout, name):
    """how many plugins and patchers a profile has, on or off"""
    if name == active(layout):
        return sum(1 for n, _on in layout.entries() if n not in layout.keep)
    d = store(layout) / name
    n = 0
    for part in ("plugins", "patchers", "disabled", "disabled-patchers"):
        if (d / part).is_dir():
            n += sum(1 for p in (d / part).iterdir()
                     if not p.name.startswith(".") and (p.is_dir() or p.suffix.lower() == ".dll"))
    return n


def check_name(layout, name, old=None):
    """None if a name is fine for a new profile or why it isnt"""
    name = name.strip()
    if not name or name in (".", "..") or name.startswith("."):
        return "That name wont work"
    if BAD & set(name):
        return "Names cant have / \\ : * ? \" < > |"
    if any(n.lower() == name.lower() and n != old for n in names(layout)):
        return f"Theres already a profile called {name}"
    return None


def _move(src, dst):
    """moves src to dst only when src is there and dst isnt. safe to run twice"""
    if src.exists() and not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))


def _park(layout, name):
    """moves the live parts into profiles/<name>/"""
    d = store(layout) / name
    for part, live in parts(layout):
        if not live.is_dir():
            continue
        for p in list(live.iterdir()):
            if part == "plugins" and p.name in layout.keep:
                continue
            _move(p, d / part / p.name)
    _move(layout.state_file, d / "state.json")


def _unpark(layout, name):
    """moves profiles/<name>/ into the live folders and removes what is left of it"""
    d = store(layout) / name
    for part, live in parts(layout):
        if not (d / part).is_dir():
            continue
        for p in list((d / part).iterdir()):
            _move(p, live / p.name)
    _move(d / "state.json", layout.state_file)
    for part, live in parts(layout):
        live.mkdir(parents=True, exist_ok=True)
        try:
            (d / part).rmdir()
        except OSError:
            pass
    try:
        d.rmdir()
    except OSError:
        pass


def switch(layout, to):
    now = active(layout)
    if to == now:
        return
    if not (store(layout) / to).is_dir():
        raise RuntimeError(f"theres no profile called {to}")
    layout.c3ml.mkdir(parents=True, exist_ok=True)
    _journal(layout).write_text(json.dumps({"from": now, "to": to}))
    _finish(layout, now, to)


def _finish(layout, frm, to):
    _park(layout, frm)
    _unpark(layout, to)
    d = store(layout) / to
    if d.exists():
        # only a pinned entry can be in the way. the profiles copy goes to old/ so the switch still lands
        stamp = layout.old / time.strftime("%Y-%m-%d %H%M%S")
        stamp.mkdir(parents=True, exist_ok=True)
        shutil.move(str(d), str(stamp / f"profile {to} leftovers"))
    _set_active(layout, to)
    _journal(layout).unlink(missing_ok=True)
    layout._dlls.clear()


def recover(layout):
    """finishes a switch that got cut off. True if there was one"""
    try:
        j = json.loads(_journal(layout).read_text())
    except (OSError, ValueError):
        return False
    _finish(layout, j["from"], j["to"])
    return True


def create(layout, name, copy_of=None):
    """a new profile. empty except for the loaders own BepInEx.cfg, or a copy of another one"""
    name = name.strip()
    why = check_name(layout, name)
    if why:
        raise RuntimeError(why)
    d = store(layout) / name
    if copy_of is None:
        cfg = layout.bepinex / "config" / "BepInEx.cfg"
        (d / "config").mkdir(parents=True)
        if cfg.is_file():
            shutil.copy2(cfg, d / "config" / cfg.name)
        return
    if copy_of != active(layout):
        shutil.copytree(store(layout) / copy_of, d)
        return
    d.mkdir(parents=True)
    for part, live in parts(layout):
        if not live.is_dir():
            continue
        for p in live.iterdir():
            if part == "plugins" and p.name in layout.keep:
                continue
            dst = d / part / p.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            if p.is_dir():
                shutil.copytree(p, dst)
            else:
                shutil.copy2(p, dst)
    if layout.state_file.is_file():
        shutil.copy2(layout.state_file, d / "state.json")


def rename(layout, old, new):
    new = new.strip()
    if new == old:
        return
    why = check_name(layout, new, old)
    if why:
        raise RuntimeError(why)
    if old == active(layout):
        _set_active(layout, new)
    else:
        (store(layout) / old).rename(store(layout) / new)


def retire(layout, name):
    """moves a profile to C3ML/old so nothing is gone for real. not the active one"""
    if name == active(layout):
        raise RuntimeError("thats the profile in use")
    stamp = layout.old / time.strftime("%Y-%m-%d %H%M%S")
    stamp.mkdir(parents=True, exist_ok=True)
    shutil.move(str(store(layout) / name), str(stamp / f"profile {name}"))
