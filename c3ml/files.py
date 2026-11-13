"""where mods live on disk and how they get moved around

a Layout is one BepInEx install plus the C3ML folder next to it. BepInEx/plugins is what BepInEx
loads. C3ML/disabled has the unticked plugins and sits outside BepInEx cause it scans plugins/ all
the way down. C3ML/disabled-patchers has the patchers that came with an unticked plugin. C3ML/old
gets anything a mod replaced or that got taken out in folders by time so nothing gets straight up
deleted. C3ML/state.json has every mod C3ML put in with its version and each file it wrote

files in state.json are paths under BepInEx/ like plugins/Foo/Foo.dll. they stay that way while
the mod is unticked. locate() knows where an unticked one actually is
"""
import json, pathlib, shutil, time, zipfile

from . import meta

KINDS = ("plugins", "patchers", "config")


class Layout:
    def __init__(self, root, disabled=None):
        self.root = pathlib.Path(root)
        self.bepinex = self.root / "BepInEx"
        self.plugins = self.bepinex / "plugins"
        self.c3ml = self.root / "C3ML"
        self.disabled = pathlib.Path(disabled) if disabled else self.c3ml / "disabled"
        self.disabled_patchers = self.c3ml / "disabled-patchers"
        self.old = self.c3ml / "old"
        self.state_file = self.c3ml / "state.json"
        self._dlls = {}

    # state

    def state(self):
        try:
            return json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return {"installed": {}}

    def save_state(self, s):
        self.c3ml.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(s, indent=1))

    # the list

    def entries(self):
        """(name, on) for every dll or folder in plugins/ and disabled/ sorted by name"""
        out = []
        for on, d in ((True, self.plugins), (False, self.disabled)):
            if not d.is_dir():
                continue
            for p in d.iterdir():
                if not p.name.startswith(".") and (p.is_dir() or p.suffix.lower() == ".dll"):
                    out.append((p.name, on))
        return sorted(out, key=lambda t: t[0].lower())

    def where(self, name):
        for on, d in ((True, self.plugins), (False, self.disabled)):
            if (d / name).exists():
                return on
        return None

    def set_entry(self, name, on):
        src, dst = (self.disabled, self.plugins) if on else (self.plugins, self.disabled)
        if (dst / name).exists():
            raise RuntimeError("theres a copy on both sides already")
        dst.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src / name), str(dst / name))
        # a plugins own patchers go off and on with it
        owner = self.owner(name)
        for rel in (self.state().get("installed", {}).get(owner, {}).get("files", []) if owner else []):
            if rel.startswith("patchers/"):
                a, b = self.live(rel), self.parked(rel)
                frm, to = (b, a) if on else (a, b)
                if frm.exists() and not to.exists():
                    to.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(frm), str(to))
                    prune(frm.parent, self.disabled_patchers if on else self.bepinex / "patchers")

    # where each tracked file is

    def live(self, rel):
        return self.bepinex.joinpath(*rel.split("/"))

    def parked(self, rel):
        kind, *rest = rel.split("/")
        if kind == "plugins":
            return self.disabled.joinpath(*rest)
        if kind == "patchers":
            return self.disabled_patchers.joinpath(*rest)
        return self.live(rel)

    def locate(self, rel):
        for p in (self.live(rel), self.parked(rel)):
            if p.exists():
                return p
        return None

    def owner(self, name):
        """the state key of the mod that put a plugins/ entry in or None"""
        for key, mod in self.state().get("installed", {}).items():
            if any(f.split("/")[:2] == ["plugins", name] for f in mod.get("files", [])):
                return key
        return None

    def dlls(self, name):
        """assembly name to meta.Dll for every .NET dll in an entry cached by mtime. native ones get skipped"""
        p = (self.plugins / name) if (self.plugins / name).exists() else (self.disabled / name)
        files = [p] if p.is_file() else sorted(p.rglob("*.dll")) if p.is_dir() else []
        key = tuple((str(d), d.stat().st_mtime) for d in files if d.is_file())
        hit = self._dlls.get(name)
        if hit and hit[0] == key:
            return hit[1]
        found = {}
        for d in files:
            if d.is_file():
                try:
                    dll = meta.Dll.open(d)
                except meta.BadImage:
                    continue
                found.setdefault(dll.name, dll)
        self._dlls[name] = (key, found)
        return found

    def guids(self, name):
        """guid to version for every BepInPlugin in an entry"""
        return {p["guid"]: p["version"] for d in self.dlls(name).values() for p in d.plugins()}

    def find_guid(self, guid):
        """the entry whose dlls carry a plugin GUID or None"""
        for name, _on in self.entries():
            try:
                if guid in self.guids(name):
                    return name
            except OSError:
                continue
        return None

    # installing

    def retire(self, p):
        stamp = self.old / time.strftime("%Y-%m-%d %H%M%S")
        stamp.mkdir(parents=True, exist_ok=True)
        shutil.move(str(p), str(stamp / p.name))

    def retire_files(self, rels):
        """moves tracked files to old/<time>/ keeping their BepInEx paths and then clears empty folders"""
        stamp = self.old / time.strftime("%Y-%m-%d %H%M%S")
        for rel in rels:
            p = self.locate(rel)
            if not p or not p.is_file():
                continue
            dest = stamp.joinpath(*rel.split("/"))
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(dest))
            for top in (self.bepinex / rel.split("/")[0], self.disabled, self.disabled_patchers):
                if p.parent.is_relative_to(top):
                    prune(p.parent, top)

    def remove(self, key):
        """takes a mod out by its state key. returns False when C3ML never tracked its files"""
        s = self.state()
        mod = s.get("installed", {}).get(key)
        if not mod or "files" not in mod:
            return False
        self.retire_files(mod["files"])
        del s["installed"][key]
        self.save_state(s)
        return True

    def add_file(self, path, progress=None, name=None, key=None):
        """copies a dll or unpacks a zip into BepInEx. returns the names that landed in plugins/.
        name is what loose files get grouped under. its the files own name if not given.
        every file written goes into state.json under key so the mod can come out exactly"""
        path = pathlib.Path(path)
        name = name or path.stem
        key = key or "file:" + path.name
        ext = path.suffix.lower()
        zf = None
        if ext == ".dll":
            plan = [(None, ["plugins", path.name])]
        elif ext == ".zip":
            zf = zipfile.ZipFile(path)
            files = [m for m in zf.namelist() if not m.endswith("/")]
            plan = [(m, r) for m in files if (r := route(m))]
            if not plan:
                plan = loose(files, name)
            if not plan:
                raise RuntimeError(f"theres no mod in {path.name}")
        else:
            raise RuntimeError(f"{path.name} isnt a dll or a zip")

        names = []
        for _m, r in plan:
            if r[0] == "plugins" and r[1] not in names:
                names.append(r[1])
        # whatever this replaces gets moved to old/. configs the player already has stay
        # an older version of the same mod goes all the way and its patchers too
        state = self.state()
        inst = state.setdefault("installed", {})
        prev = inst.get(key, {})
        self.retire_files([f for f in prev.get("files", []) if not f.startswith("config/")])
        for n in names:
            for old in (self.plugins / n, self.disabled / n):
                if old.exists():
                    self.retire(old)
            # anything else that claimed that folder doesnt own it anymore
            for other, mod in inst.items():
                if other != key and "files" in mod:
                    mod["files"] = [f for f in mod["files"] if f.split("/")[:2] != ["plugins", n]]
        wrote = [f for f in prev.get("files", []) if f.startswith("config/")]
        for i, (m, r) in enumerate(plan):
            dest = self.bepinex.joinpath(*r)
            if not dest.parent.resolve().is_relative_to(self.bepinex.resolve()):
                continue
            rel = "/".join(r)
            if r[0] == "config" and dest.exists():
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            if m is None:
                shutil.copy2(path, dest)
            else:
                with zf.open(m) as s, open(dest, "wb") as d:
                    shutil.copyfileobj(s, d)
            if rel not in wrote:
                wrote.append(rel)
            if progress:
                progress((i + 1) / len(plan))
        inst[key] = dict(prev, names=names, files=wrote, source=path.name)
        self.save_state(state)
        return names


def prune(d, top):
    """removes empty folders from d up to but not including top"""
    d, top = pathlib.Path(d), pathlib.Path(top)
    while d != top and d.is_relative_to(top):
        try:
            d.rmdir()
        except OSError:
            return
        d = d.parent


def parts_of(member):
    return [x for x in member.replace("\\", "/").split("/") if x]


def junk(parts):
    return not parts or any(x == "__MACOSX" or x.startswith(".") or x == ".." for x in parts)


def route(member):
    """where a zip member goes under BepInEx/. None to skip it. mods ship as
    BepInEx/plugins/... or plugins/... or loose files and all three get sorted out"""
    parts = parts_of(member)
    if junk(parts):
        return None
    low = [x.lower() for x in parts]
    if "bepinex" in low:
        rest = parts[low.index("bepinex") + 1:]
        # core belongs to the loader so a zip that brings its own BepInEx only gets its mods taken
        if len(rest) > 1 and rest[0].lower() in KINDS:
            return [rest[0].lower()] + rest[1:]
        return None
    for i, x in enumerate(low[:-1]):
        if x in KINDS:
            return [x] + parts[i + 1:]
    return None


def loose(files, name):
    # one top folder keeps its name and a single dll stays a single dll. anything else goes under name
    keep = [parts_of(m) for m in files if not junk(parts_of(m))]
    if not keep:
        return []
    dlls = [p for p in keep if p[-1].lower().endswith(".dll")]
    tops = {p[0] for p in keep}
    if len(tops) == 1 and all(len(p) > 1 for p in keep):
        return [(m, ["plugins"] + parts_of(m)) for m in files if not junk(parts_of(m))]
    if len(dlls) == 1 and len(dlls[0]) == 1 and all(len(p) == 1 for p in keep):
        # one dll and maybe a readme. just the dll
        return [(m, ["plugins", parts_of(m)[0]]) for m in files if parts_of(m) == dlls[0]]
    return [(m, ["plugins", name] + parts_of(m)) for m in files if not junk(parts_of(m))]
