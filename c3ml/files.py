import json, pathlib, shutil, time, zipfile

from . import meta

# where mods live on disk and how they get moved around. a Layout is one BepInEx install plus the
# C3ML folder next to it. BepInEx/plugins is what BepInEx loads. C3ML/disabled has the unticked
# plugins and sits outside BepInEx cause it scans plugins/ all the way down. C3ML/disabled-patchers
# has the unticked patchers. C3ML/old gets anything a mod replaced or that got taken out, sorted
# into folders by time, so nothing gets straight up deleted. C3ML/state.json has every mod C3ML
# put in with its version and each file it wrote.
#
# files in state.json are paths under BepInEx/ like plugins/Foo/Foo.dll. they stay that way while
# the mod is unticked. locate() knows where an unticked one actually is.
#
# an entry is one thing in the list. a plugin entry is the bare name of a dll or folder in plugins/.
# a patcher entry is the same thing in patchers/ with patchers/ in front so the two never clash.

KINDS = ("plugins", "patchers", "config")
PATCHER = "patchers/"
# the new version gets unpacked here first and update.json lists the moves of a swap in progress
STAGING, JOURNAL = "staging", "update.json"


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

    def delete(self, name):
        """takes one entry out of the list. a mod C3ML put in comes out whole like remove does and
        anything else moves to old/ as it is. so nothing is gone for real"""
        if name in self.keep:
            raise RuntimeError("the game needs that one")
        key = self.owner(name)
        if key and self.remove(key):
            return
        p = self.path(name)
        if p:
            self.retire(p)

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

    # swapping in a new version

    def copies(self, key, guid=None):
        """the entries the mod under key has right now plus any other entry carrying its guid"""
        out = {e for f in self.state().get("installed", {}).get(key, {}).get("files", []) if (e := entry_of(f))}
        for name, _on in self.entries() if guid else ():
            try:
                if guid in self.guids(name):
                    out.add(name)
            except OSError:
                continue
        return {e for e in out if self.path(e)}

    def swap(self, path, progress=None, name=None, key=None, guid=None):
        """add_file for a mod that might be in already. the new version gets unpacked off to the side
        first and only moves in once all of it came out. the old one goes to old/ and if any
        move fails everything goes back where it was"""
        self.recover()
        path = pathlib.Path(path)
        key = key or "file:" + path.name
        name = name or path.stem
        tick = progress or (lambda _v: None)
        stage = Layout(self.c3ml / STAGING)
        shutil.rmtree(stage.root, ignore_errors=True)
        try:
            stage.add_file(path, lambda v: tick(v * 0.6), name, key)
            old = self.copies(key, guid)
            if not old:
                return self.add_file(path, lambda v: tick(0.6 + v * 0.4), name, key)
            # a download without the plugin in it would swap a working mod for a readme
            if guid and not stage.find_guid(guid):
                raise RuntimeError(f"the new download doesnt have {name} in it")
            # when another key put the old copy in, whatever else came with it that the new one ships again
            # is the old version too. like its patcher
            owners = {self.owner(e) for e in old} - {None, key}
            old |= {e for e, _on in stage.entries() if self.path(e) and self.owner(e) in owners}
            moves, s = self._plan(stage, key, guid, old)
            self._commit(moves, s, lambda v: tick(0.6 + v * 0.4))
            return s["installed"][key]["names"]
        finally:
            shutil.rmtree(stage.root, ignore_errors=True)
            self._dlls.clear()

    def _plan(self, stage, key, guid, old):
        """the moves that take the old version out and put the staged one in plus the state after"""
        s = self.state()
        inst = s.setdefault("installed", {})
        prev = inst.get(key, {})
        staged = stage.state()["installed"][key]
        was = {e: self.where(e) for e in old}
        plug = [on for e, on in was.items() if not e.startswith(PATCHER)]
        on = any(plug) if plug else any(was.values())
        ours = {entry_of(f) for f in prev.get("files", [])}
        # a copy found by guid that another key put in is the old version too. the rest of that key stays
        others = {k: m for k, m in inst.items() if k != key and "files" in m}
        taken = {k: [f for f in m["files"] if entry_of(f) in old - ours] for k, m in others.items()}
        shared = {f for k, m in others.items() for f in m["files"] if f not in taken[k]}
        mine = [f for f in prev.get("files", []) if not f.startswith("config/")]
        gone = [f for f in dict.fromkeys(mine + [f for fs in taken.values() for f in fs]) if f not in shared]
        stamp = self._stamp()
        moves, out = [], []

        def leaving(p):
            return any(p == o or p.is_relative_to(o) for o in out)
        for f in gone:
            p = self.locate(f)
            if p and p.is_file():
                moves.append((p, stamp.joinpath(*f.split("/"))))
                out.append(p)
        # nobody tracked it so all of it is the old version
        known = {entry_of(f) for m in inst.values() for f in m.get("files", [])}
        for e in sorted(old - known):
            live, _parked, bare = self.sides(e)
            p = self.path(e)
            moves.append((p, stamp / live.name / bare))
            out.append(p)

        foreign, claim = set(), []
        for f in staged["files"]:
            e = entry_of(f)
            src = stage.bepinex.joinpath(*f.split("/"))
            if e is None:
                # config the player already has wins like it does in add_file
                if not self.live(f).exists():
                    moves.append((src, self.live(f)))
                claim.append(f)
                continue
            if e not in old and self.path(e):
                foreign.add(e)  # some other mod sits there. it keeps its copy
                continue
            here = self.locate(f)
            if here and not leaving(here):
                if f in shared:
                    claim.append(f)
                    continue
                # a file the old version never listed thats in the way of a new one
                moves.append((here, stamp.joinpath(*f.split("/"))))
                out.append(here)
            moves.append((src, self.live(f) if was.get(e, on) else self.parked(f)))
            claim.append(f)
        own = {guid} if guid else {g for e in old for g in guids_in(self, e)}
        for e in sorted(foreign):
            if own & guids_in(stage, e):
                raise RuntimeError(f"theres something else called {e.removeprefix(PATCHER)} in the way")
        if not any(entry_of(f) for f in claim):
            raise RuntimeError("theres nothing of the new version left to put in")

        keep = [f for f in prev.get("files", []) if f.startswith("config/") and not loader_file(f.split("/"))]
        for k, fs in taken.items():
            if not fs:
                continue
            m = inst[k]
            m["files"] = [f for f in m["files"] if f not in fs]
            m["names"] = [n for n in m.get("names", []) if n not in old]
            if not any(entry_of(f) for f in m["files"]):
                # only its config is left so the new version owns that now
                keep += [f for f in m["files"] if not loader_file(f.split("/"))]
                del inst[k]
        names = [n for n in staged["names"] if n not in foreign]
        inst[key] = dict(prev, names=names, files=list(dict.fromkeys(keep + claim)), source=staged["source"])
        return moves, s

    def _commit(self, moves, s, tick):
        # the journal lists every move before the first one so recover() can undo a crash too
        before = self.state_file.read_text() if self.state_file.is_file() else None
        self.c3ml.mkdir(parents=True, exist_ok=True)
        journal = self.c3ml / JOURNAL
        journal.write_text(json.dumps({"moves": [[str(a), str(b)] for a, b in moves], "state": before}))
        try:
            for i, (a, b) in enumerate(moves):
                b.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(a), str(b))
                tick((i + 1) / len(moves))
            self.save_state(s)
        except BaseException:
            self.recover()
            raise
        journal.unlink()
        for a, _b in moves:
            self._tidy(a.parent)

    def recover(self):
        """undoes a swap that got cut off so the old version is back. True if there was one"""
        journal = self.c3ml / JOURNAL
        try:
            j = json.loads(journal.read_text())
        except (OSError, ValueError):
            return False
        for a, b in reversed(j["moves"]):
            a, b = pathlib.Path(a), pathlib.Path(b)
            if b.exists() and not a.exists():
                a.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(b), str(a))
            self._tidy(b.parent)
        if j["state"] is None:
            self.state_file.unlink(missing_ok=True)
        else:
            self.state_file.write_text(j["state"])
        shutil.rmtree(self.c3ml / STAGING, ignore_errors=True)
        journal.unlink()
        self._dlls.clear()
        return True

    def _stamp(self):
        base = self.old / time.strftime("%Y-%m-%d %H%M%S")
        stamp, n = base, 1
        while stamp.exists():
            n += 1
            stamp = base.with_name(f"{base.name} {n}")
        return stamp

    def _tidy(self, d):
        # clears the empty folders a move left behind. plugins/ and the rest stay but an empty old/ can go
        for top in (self.plugins, self.patchers, self.bepinex / "config", self.disabled,
                    self.disabled_patchers, self.old):
            if d.is_relative_to(top):
                prune(d, self.c3ml if top == self.old else top)
                return


def entry_of(rel):
    """the list entry a tracked file belongs to. None for config"""
    kind, *rest = rel.split("/")
    if kind == "plugins" and rest:
        return rest[0]
    if kind == "patchers" and rest:
        return PATCHER + rest[0]
    return None


def guids_in(layout, name):
    try:
        return set(layout.guids(name))
    except OSError:
        return set()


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
