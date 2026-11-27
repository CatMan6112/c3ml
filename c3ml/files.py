"""where mods live on disk and how they get moved around

a Layout is one BepInEx install plus the C3ML folder next to it. BepInEx/plugins is what BepInEx
loads. C3ML/disabled has the unticked plugins and sits outside BepInEx cause it scans plugins/ all
the way down. C3ML/disabled-patchers has the unticked patchers. C3ML/old
gets anything a mod replaced or that got taken out in folders by time so nothing gets straight up
deleted. C3ML/state.json has every mod C3ML put in with its version and each file it wrote

files in state.json are paths under BepInEx/ like plugins/Foo/Foo.dll. they stay that way while
the mod is unticked. locate() knows where an unticked one actually is

an entry is one thing in the list. a plugin entry is the bare name of a dll or folder in plugins/.
a patcher entry is the same thing in patchers/ with patchers/ in front so the two never clash
"""
import json, pathlib, shutil, time, zipfile

from . import meta

KINDS = ("plugins", "patchers", "config")
PATCHER = "patchers/"


class Layout:
    def __init__(self, root, disabled=None, keep=()):
        self.root = pathlib.Path(root)
        # plugin entries the host owns. they stay put when profiles get swapped
        self.keep = set(keep)
        self.bepinex = self.root / "BepInEx"
        self.plugins = self.bepinex / "plugins"
        self.c3ml = self.root / "C3ML"
        self.disabled = pathlib.Path(disabled) if disabled else self.c3ml / "disabled"
        self.disabled_patchers = self.c3ml / "disabled-patchers"
        self.old = self.c3ml / "old"
        self.state_file = self.c3ml / "state.json"
        self._dlls = {}

    @property
    def patchers(self):
        return self.bepinex / "patchers"

    def sides(self, name):
        """(live folder, parked folder, name in them) for an entry"""
        if name.startswith(PATCHER):
            return self.patchers, self.disabled_patchers, name[len(PATCHER):]
        return self.plugins, self.disabled, name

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
        """(name, on) for every dll or folder in plugins/ and patchers/ and their parked folders.
        sorted by the name without the patchers/ part so a patcher sits next to its plugin"""
        out = []
        for pre, live, parked in (("", self.plugins, self.disabled),
                                  (PATCHER, self.patchers, self.disabled_patchers)):
            for on, d in ((True, live), (False, parked)):
                if not d.is_dir():
                    continue
                for p in d.iterdir():
                    if not p.name.startswith(".") and (p.is_dir() or p.suffix.lower() == ".dll"):
                        out.append((pre + p.name, on))
        return sorted(out, key=lambda t: (t[0].removeprefix(PATCHER).lower(), t[0].startswith(PATCHER)))

    def path(self, name):
        """where an entry is right now or None"""
        live, parked, bare = self.sides(name)
        for d in (live, parked):
            if (d / bare).exists():
                return d / bare
        return None

    def where(self, name):
        live, parked, bare = self.sides(name)
        for on, d in ((True, live), (False, parked)):
            if (d / bare).exists():
                return on
        return None

    def set_entry(self, name, on):
        live, parked, bare = self.sides(name)
        src, dst = (parked, live) if on else (live, parked)
        if (dst / bare).exists():
            raise RuntimeError("theres a copy on both sides already")
        dst.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src / bare), str(dst / bare))
        if name.startswith(PATCHER):
            return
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
        """the state key of the mod that put an entry in or None"""
        want = name.split("/", 1) if name.startswith(PATCHER) else ["plugins", name]
        for key, mod in self.state().get("installed", {}).items():
            if any(f.split("/")[:2] == want for f in mod.get("files", [])):
                return key
        return None

    def dlls(self, name):
        """assembly name to meta.Dll for every .NET dll in an entry cached by mtime. native ones get skipped"""
        p = self.path(name)
        files = [] if not p else [p] if p.is_file() else sorted(p.rglob("*.dll"))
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
        """takes a mod out by its state key. returns False when C3ML never tracked its files.
        its config stays where it is so putting the mod back in gets the old settings"""
        s = self.state()
        mod = s.get("installed", {}).get(key)
        if not mod or "files" not in mod:
            return False
        self.retire_files([f for f in mod["files"] if not f.startswith("config/")])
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
            plan = [(None, [kind_of(path.read_bytes()), path.name])]
        elif ext == ".zip":
            zf = zipfile.ZipFile(path)
            files = [m for m in zf.namelist() if not m.endswith("/")]
            plan = [(m, r) for m in files if (r := route(m))]
            if not any(r[0] != "config" and r[-1].lower().endswith(".dll") for _m, r in plan):
                # a zip that brings a whole BepInEx install can have the mod sitting next to it
                # loose. the install only gave up configs so the loose files are the mod
                rest = [m for m in files if not inside_loader(m, files)]
                extra = loose(rest, name) if rest else []
                # loose patchers would sit in plugins/ where the preloader never looks
                if extra and all(kind_of(zf.read(m)) == "patchers" for m, r in extra if r[-1].lower().endswith(".dll")):
                    extra = [(m, ["patchers"] + r[1:]) for m, r in extra]
                plan = [(m, r) for m, r in plan if r[0] == "config"] + extra
            if not plan:
                raise RuntimeError(f"theres no mod in {path.name}")
        else:
            raise RuntimeError(f"{path.name} isnt a dll or a zip")

        names, tops = [], []
        for _m, r in plan:
            if r[0] == "plugins" and r[1] not in names:
                names.append(r[1])
            if r[0] == "patchers" and len(r) > 1 and PATCHER + r[1] not in tops:
                tops.append(PATCHER + r[1])
        # whatever this replaces gets moved to old/. configs the player already has stay
        # an older version of the same mod goes all the way and its patchers too
        state = self.state()
        inst = state.setdefault("installed", {})
        prev = inst.get(key, {})
        self.retire_files([f for f in prev.get("files", []) if not f.startswith("config/")])
        for n in names + tops:
            live, parked, bare = self.sides(n)
            for old in (live / bare, parked / bare):
                if old.exists():
                    self.retire(old)
            # anything else that claimed that folder doesnt own it anymore
            want = live.name, bare
            for other, mod in inst.items():
                if other != key and "files" in mod:
                    mod["files"] = [f for f in mod["files"] if tuple(f.split("/")[:2]) != want]
        # BepInEx.cfg is the loaders own. an older C3ML could have handed it to a mod
        wrote = [f for f in prev.get("files", []) if f.startswith("config/") and not loader_file(f.split("/"))]
        for i, (m, r) in enumerate(plan):
            dest = self.bepinex.joinpath(*r)
            if not dest.parent.resolve().is_relative_to(self.bepinex.resolve()):
                continue
            rel = "/".join(r)
            if r[0] == "config" and dest.exists():
                # the players own copy wins but the mod owns it again
                if rel not in wrote:
                    wrote.append(rel)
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


def kind_of(data):
    """patchers for a dll the preloader runs and plugins for anything else"""
    try:
        d = meta.Dll(data)
    except meta.BadImage:
        return "plugins"
    return "patchers" if d.patchers() and not d.plugins() else "plugins"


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
        if len(rest) > 1 and rest[0].lower() in KINDS and not loader_file(rest):
            return [rest[0].lower()] + rest[1:]
        return None
    for i, x in enumerate(low[:-1]):
        if x in KINDS:
            return [x] + parts[i + 1:]
    return None


# files a zip carries for the loader itself. they belong to whatever installed BepInEx
LOADER = ("winhttp.dll", "doorstop_config.ini", "libdoorstop.dylib", "libdoorstop.so",
          "run_bepinex.sh")


def loader_file(rest):
    return [x.lower() for x in rest] == ["config", "bepinex.cfg"]


def inside_loader(member, files):
    """true for anything in the folder a bundled BepInEx sits in and for any loose loader file"""
    parts = parts_of(member)
    if parts and parts[-1].lower() in LOADER:
        return True
    roots = {tuple(p[:[x.lower() for x in p].index("bepinex")]) for p in map(parts_of, files)
             if "bepinex" in [x.lower() for x in p]}
    # at the top of the zip only BepInEx/ itself is the loader. deeper the whole folder is
    low = tuple(x.lower() for x in parts)
    return any(low[:len(r) + 1] == tuple(x.lower() for x in r) + ("bepinex",) or
               (r and tuple(parts[:len(r)]) == r) for r in roots)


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
