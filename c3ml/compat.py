import hashlib, pathlib

from . import meta, search

# does a mod fit the game thats installed and the mods next to it. reads dlls and runs nothing.
# game side looks up every game type and member a mod names and every harmony patch target in
# the games own Assembly-CSharp. mod side checks BepInDependency, BepInIncompatibility,
# BepInProcess and two copies of one guid. patches done in code with harmony.Patch dont show up yet.

GAME = "Assembly-CSharp"


class World:
    """a games Managed folder. dlls get read the first time something asks for them"""

    def __init__(self, managed, process=None):
        self.dir, self.process = pathlib.Path(managed), process
        self._dlls = {}
        g = self.dir / f"{GAME}.dll"
        self._stamp = g.stat().st_mtime
        # what the index will store as a tested build. same bytes means same game code
        self.build = hashlib.sha1(g.read_bytes()).hexdigest()[:12]

    def stale(self):
        try:
            return (self.dir / f"{GAME}.dll").stat().st_mtime != self._stamp
        except OSError:
            return True

    def dll(self, asm):
        if asm not in self._dlls:
            try:
                self._dlls[asm] = meta.Dll.open(self.dir / f"{asm}.dll")
            except (OSError, meta.BadImage):
                self._dlls[asm] = None
        return self._dlls[asm]

    @property
    def game(self):
        return self.dll(GAME)


class Verdict:
    """missing is patch targets the game or a needed mod doesnt have anymore so the mod wont load.
    partly is stuff its code uses that is gone and only that code breaks. unsure is stuff that cant be
    checked from the dll. overlaps dont change the state cause two mods on one method can still work"""

    def __init__(self, dll=""):
        self.missing, self.unsure, self.needs, self.conflicts, self.overlaps = [], [], [], [], []
        self.partly = []
        # the same findings as dicts with a kind so the ui can word them its own way
        self.dll, self.items = dll, []
        self.checked = True

    def add(self, group, text, kind, **info):
        if text not in getattr(self, group):
            getattr(self, group).append(text)
            self.items.append(dict(kind=kind, **info))

    @property
    def state(self):
        if self.missing:
            return "broken"
        if self.conflicts:
            return "conflict"
        if self.needs:
            return "needs"
        if self.partly:
            return "partly"
        return "ok" if self.checked else "unknown"

    def reasons(self):
        return self.missing + self.conflicts + self.needs + self.partly + self.overlaps


def _short(t):
    # System.Collections.Generic.List`1<System.String> reads as List<String>
    out, word = [], ""
    for ch in t + "\0":
        if ch.isalnum() or ch in "._`+":
            word += ch
            continue
        if word:
            word = word.rsplit(".", 1)[-1]
            out.append(word.split("`", 1)[0])
            word = ""
        if ch != "\0":
            out.append(ch)
    return "".join(out).replace(",", ", ")


def _label(owner, name, params, kind):
    if kind == "field" or params is None:
        return f"{owner}.{name}"
    return f"{owner}.{name}({', '.join(_short(p) for p in params)})"


def _has(world, dlls, asm, type, name, params, kind):
    """True or False or None when it cant tell. walks up base types into other assemblies"""
    seen = set()
    while type and (asm, type) not in seen:
        seen.add((asm, type))
        d = dlls.get(asm) or (world.dll(asm) if world and asm else None)
        if d is None:
            return None
        t = d.types.get(type)
        if t is None and type in d.forwards:
            asm = d.forwards[type]
            continue
        if t is None:
            # only the game is trusted to have every type it ever will
            return False if asm == GAME else None
        if kind == "field":
            if name in t.fields:
                return True
        elif any(m.name == name and (params is None or m.params == tuple(params)) for m in t.methods):
            return True
        if not t.base:
            return False
        type, asm = meta.open_head(t.base), t.base_asm
    return False


def _owner(world, dlls, type):
    # typeof writes no assembly for types in the same dll and AccessTools.TypeByName looks everywhere
    for asm, d in dlls.items():
        if type in d.types:
            return asm
    if world and world.game and type in world.game.types:
        return GAME
    return None


# harmony calls that patch a whole assembly in one go. the first target thats gone throws and stops
# the plugin. patching one class at a time lets a mod catch that for each class
WHOLE = {"PatchAll": [(), ("System.Reflection.Assembly",)], "PatchAllUncategorized": None,
         "PatchCategory": None, "CreateAndPatchAll": [("System.Reflection.Assembly",)]}
ONE = {"PatchAll": [("System.Type",)], "CreateClassProcessor": None}


def _calls(dll, table):
    for m in dll.member_refs:
        if m.asm == "0Harmony" and m.name in table and m.owner in ("HarmonyLib.Harmony", "Harmony.HarmonyInstance"):
            sigs = table[m.name]
            if sigs is None or m.params in sigs:
                return True
    return False


def per_class(dll):
    """True when a dll patches class by class and never the whole assembly at once. then a target
    thats gone only loses that one patch. Casualties Together does this"""
    return _calls(dll, ONE) and not _calls(dll, WHOLE)


def optional_deps(dlls):
    """hard dependencies only some of a mods plugins have. BepInEx skips just the plugins that are
    missing one, so the rest of the mod still loads. Gunsaw Genetics ships an MP bridge like that"""
    plugins, wants = {}, {}
    for d in dlls:
        for p in d.plugins():
            plugins[d.name, p["class"]] = p["guid"]
        for x in d.dependencies():
            if x["hard"]:
                wants.setdefault((d.name, x["plugin"]), set()).add(x["guid"])
    if len(plugins) < 2:
        return set()
    own = set(plugins.values())
    out = set()
    for g in {g for w in wants.values() for g in w} - own:
        dead = {k for k in plugins if g in wants.get(k, ())}
        while True:
            gone = own - {plugins[k] for k in plugins if k not in dead}
            more = {k for k in plugins if k not in dead and wants.get(k, set()) & gone}
            if not more:
                break
            dead |= more
        if len(dead) < len(plugins):
            out.add(g)
    return out


_cache = {}


def game_check(world, dlls, alts=()):
    """(findings, unsure) for one mods dlls against the game. a finding has what and patch and alts.
    patch is True when a harmony patch target is gone. alts is the other game copies that do have it"""
    key = (world.build, tuple(a.build for _, a in alts), frozenset(id(d) for d in dlls.values()))
    hit = _cache.get(key)
    if hit:
        return hit[1]
    game = world.game
    found, unsure = {}, []

    def miss(what, patch, look, fatal=None):
        if (what, patch) not in found:
            found[what, patch] = {"what": what, "patch": patch, "fatal": False,
                                  "alts": [l for l, a in alts if a.game and look(a)]}
        found[what, patch]["fatal"] |= patch if fatal is None else fatal

    if game is None:
        unsure.append(f"cant read {GAME}.dll")
    else:
        for d in dlls.values():
            types, members = d.refs_into(GAME)
            # a mod class built on a game class that is gone cant even load
            bases = {meta.open_head(t.base) for t in d.types.values() if t.base_asm == GAME}
            for t in types:
                if t not in game.types:
                    miss(t, t in bases, lambda a, t=t: t in a.game.types)
            for m in members:
                if m.owner in game.types and _has(world, dlls, GAME, m.owner, m.name, m.params, m.kind) is False:
                    miss(_label(m.owner, m.name, m.params, m.kind), False,
                         lambda a, m=m: _has(a, dlls, GAME, m.owner, m.name, m.params, m.kind))
            for p in d.patches():
                name = meta.patched_method(p)
                if p["dynamic"] or not p.get("type") or not name:
                    unsure.append(f"{p['cls']} picks what it patches while the game runs")
                    continue
                asm = p.get("asm") or _owner(world, dlls, p["type"])
                if asm != GAME:
                    continue  # its own stuff or unity or another mod. review() covers mods
                if _has(world, dlls, GAME, p["type"], name, p.get("args"), "method") is False:
                    miss(_label(p["type"], name, p.get("args"), "method"), True,
                         lambda a, p=p, name=name: _has(a, dlls, GAME, p["type"], name, p.get("args"), "method"),
                         not per_class(d))
    out = (list(found.values()), list(dict.fromkeys(unsure)))
    # keeping the dlls in the value means their ids cant get reused while the entry is here
    _cache[key] = (list(dlls.values()), out)
    return out


def dll_label(dlls):
    """file name for a mod in messages. the dll with the BepInPlugin on it wins"""
    if not dlls:
        return ""
    main = next((d for d in dlls.values() if d.plugins()), next(iter(dlls.values())))
    return f"{main.name}.dll"


def _stem(proc):
    # BepInEx drops .exe before it compares process names
    return proc[:-4] if proc.lower().endswith(".exe") else proc


def review(world, layout, known=None, alts=()):
    """entry name to Verdict for every plugin and patcher entry in a Layout. off entries get judged as if they
    were turned on next to whats on now. world can be None when the game files cant be found.
    known is guid to dll name for mods that arent installed so a missing one still gets its name.
    alts is (label, World) for other copies of the game like the demo so it can tell which one a mod fits"""
    entries = []
    for name, on in layout.entries():
        try:
            entries.append((name, on, layout.dlls(name)))
        except OSError:
            entries.append((name, on, {}))
    live = [(n, d) for n, on, d in entries if on]
    label = {n: dll_label(d) or n for n, _, d in entries}

    by_guid, banned, others, targets = {}, {}, {}, {}
    names = dict(known or {})
    for n, d in live:
        for asm, dll in d.items():
            others.setdefault(asm, dll)
            for p in dll.plugins():
                by_guid.setdefault(p["guid"], []).append((n, p["version"]))
                names[p["guid"]] = label[n]
            for x in dll.incompatibilities():
                banned.setdefault(x["guid"], []).append(n)
            for p in dll.patches():
                key = _patch_key(p)
                if key:
                    targets.setdefault(key, []).append((n, p))

    guids_of = {e: {p["guid"] for dll in d.values() for p in dll.plugins()} for e, _, d in entries}
    out = {}
    for n, on, d in entries:
        v = out[n] = Verdict(label[n])
        if not d:
            v.checked = False
            continue
        if world:
            found, unsure = game_check(world, d, alts)
            v.unsure = list(unsure)
            for f in found:
                text = f"game has no {f['what']}" + (" to patch" if f["patch"] else "")
                text += "".join(f" ({l} has it)" for l in f["alts"])
                v.add("missing" if f["fatal"] else "partly", text, "game", **f)
        else:
            v.checked = False
        mine = {p["guid"] for dll in d.values() for p in dll.plugins()}
        extra = optional_deps(d.values())
        for dll in d.values():
            for dep in dll.dependencies():
                if not dep["hard"] or dep["guid"] in mine or dep["guid"] in extra:
                    continue
                have = [ver for e, ver in by_guid.get(dep["guid"], []) if e != n]
                want = dep["min_version"]
                dep_dll = names.get(dep["guid"], dep["guid"])
                if not have:
                    v.add("needs", f"needs {dep_dll}", "needs", dll=dep_dll, want=None)
                elif want and max(search.vtuple(h) for h in have) < search.vtuple(want):
                    v.add("needs", f"needs {dep_dll} {want} or newer, has {max(have, key=search.vtuple)}",
                          "needs", dll=dep_dll, want=want)
            for x in dll.incompatibilities():
                for e, _ in by_guid.get(x["guid"], []):
                    if e != n:
                        v.add("conflicts", f"cant run with {label[e]}", "cant", dll=label[e])
            procs = dll.processes()
            if procs and world and world.process and not any(
                    _stem(p).lower() == world.process.lower() for p in procs):
                v.add("conflicts", f"only loads in {' or '.join(procs)}", "process", procs=procs)
            for p in dll.patches():
                key = _patch_key(p)
                for e, q in targets.get(key, []) if key else []:
                    if e == n or mine & guids_of.get(e, set()):
                        continue  # a second copy of the same mod already shows up as a conflict
                    # shared prefixes and postfixes are everywhere and nearly always fine. two transpilers
                    # rewriting one method is what breaks cause the second one cant find the code it expects
                    if "Transpiler" in p["hooks"] and "Transpiler" in q["hooks"]:
                        v.add("overlaps", f"{label[e]} also rewrites {key[0]}.{key[1]}", "overlap",
                              dll=label[e], what=f"{key[0]}.{key[1]}")
                asm = p.get("asm")
                name = meta.patched_method(p)
                if asm and asm != GAME and asm in others and asm not in d and name and not p["dynamic"]:
                    if _has(world, others, asm, p["type"], name, p.get("args"), "method") is False:
                        what = _label(p["type"], name, p.get("args"), "method")
                        v.add("missing", f"{asm} has no {what} to patch", "mod", what=what, dll=f"{asm}.dll")
        for g in mine:
            for e, _ in by_guid.get(g, []):
                if e != n:
                    v.add("conflicts", f"{label[n]} is in {e} too", "twice", entry=e)
            for e in banned.get(g, []):
                if e != n:
                    v.add("conflicts", f"cant run with {label[e]}", "cant", dll=label[e])
    return out


def _patch_key(p):
    name = meta.patched_method(p)
    if p["dynamic"] or not p.get("type") or not name:
        return None
    return p["type"], name, tuple(p["args"]) if "args" in p else None


def main():
    from . import catalog, games
    known = {m.guid: m.dll for m in catalog.load()}
    for g in games.find(games.load_settings().get("folders", [])):
        world = g.world()
        alts = games.alternates(world)
        print(f"{g.label}  {g.game}" + (f"  build {world.build} process {world.process}" if world else "  no game files"))
        if alts:
            print("  also checked against " + ", ".join(f"{l} {a.build}" for l, a in alts))
        for name, v in review(world, g.layout, known, alts).items():
            print(f"  {v.state:8} {name}")
            for r in v.reasons():
                print(f"           {r}")
            if v.unsure:
                print(f"           {len(v.unsure)} patches cant be checked from the dll")


# python3 -m c3ml.compat prints a verdict for every mod in every install it finds
if __name__ == "__main__":
    main()
