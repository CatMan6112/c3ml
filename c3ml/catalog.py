import copy, hashlib, json, pathlib, ssl, tempfile, urllib.request

from . import compat, feeds, files, search

# the mods C3ML can get by itself. GitHub mods come from index/candidates.json til theres a hosted
# index, and only repos marked yes in index/reviewed.json get offered. Nexus and Thunderstore mods
# come from feeds.py, where the Nexus adult flag does the reviewing and unflagged ones show as
# unrated.

HERE = pathlib.Path(__file__).resolve().parent.parent / "index"
INDEX = HERE / "candidates.json"
REVIEWED = HERE / "reviewed.json"
# never offered even if reviewed.json says yes. matches the repo name and description and plugin names.
# stems so vibrator and vibration both hit
BLOCKED = ("buttplug", "vibrat", "intiface", "inflation", "bellycarry", "belly carry")


def tls():
    # python.org builds on mac ship without CA certs. windows only hands python the roots it already
    # fetched, so a pc that never needed github's root fails. certifi goes on top of the system ones,
    # system stays in so antivirus roots still work
    ctx = ssl.create_default_context()
    if pathlib.Path("/etc/ssl/cert.pem").is_file():
        ctx.load_verify_locations("/etc/ssl/cert.pem")
    try:
        import certifi
        ctx.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass
    return ctx


TLS = tls()


class Mod:
    """picks maps an edition label to the release dll to grab. None means any edition"""

    def __init__(self, repo, c, picks, guid=None, warn=None):
        dll = picks.get(None) or next(iter(picks.values()))
        p = next((p for p in dll["plugins"] if p["guid"] == guid), dll["plugins"][0])
        self.source, self.sha256, self.page = "github", None, f"https://github.com/{repo}"
        self.repo, self.tag, self.picks = repo, c["release"], picks
        self.links = c.get("links", {})  # assets that only exist as links in the release notes
        self.guid, self.name, self.version = p["guid"], p["name"] or repo.split("/")[1], p["version"]
        self.author, self.desc = repo.split("/")[0], c.get("description", "")
        self.first_seen = c.get("first_seen", "")
        self.warn = warn  # shown before install with proceed and cancel
        self.unrated = False  # reviewed.json already said yes
        self.use(dll)

    def use(self, dll):
        self.asset = dll["asset"]
        self.dll = pathlib.PurePosixPath(dll["dll"].replace("\\", "/")).name

    def for_edition(self, edition):
        """a copy set to the asset for that edition. the same mod when it only has one"""
        dll = self.picks.get(edition)
        if not dll or dll["asset"] == self.asset:
            return self
        m = copy.copy(self)
        m.use(dll)
        return m

    @property
    def url(self):
        return self.links.get(self.asset) or f"https://github.com/{self.repo}/releases/download/{self.tag}/{self.asset}"


def _read(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def blocked_text(text):
    text = text.lower()
    return any(b in text for b in BLOCKED)


def blocked(repo, c):
    words = [repo, c.get("description", "")]
    words += [p["name"] or "" for d in c.get("dlls", []) for p in d["plugins"]]
    return blocked_text(" ".join(words))


def _picks(c, how):
    """the dll for each edition. a pin is a bit of the asset name or one bit per edition"""
    dlls = [d for d in c.get("dlls", []) if d["plugins"]]
    pin = how.get("asset") if isinstance(how, dict) else None
    pins = pin if isinstance(pin, dict) else {None: pin}
    guid = how.get("guid") if isinstance(how, dict) else None
    out = {}
    for edition, bit in pins.items():
        fits = [d for d in dlls if not bit or bit.lower() in d["asset"].lower()]
        # a zip can hold more than one plugin. the pinned guid says which dll is the mod
        hit = next((d for d in fits if any(x["guid"] == guid for x in d["plugins"])), fits[0] if fits else None)
        if hit:
            out[edition] = hit
    return out


def load():
    data, reviewed = _read(INDEX), _read(REVIEWED)
    mods = []
    for repo, c in data.items():
        how = reviewed.get(repo)
        if how != "yes" and not isinstance(how, dict) or blocked(repo, c):
            continue
        if picks := _picks(c, how):
            pin = how if isinstance(how, dict) else {}
            mods.append(Mod(repo, c, picks, pin.get("guid"), pin.get("warn")))
    # one row per guid. the newest version wins and a tie goes to whichever needs the fewest clicks
    best = {}
    for m in mods + feeds.load(blocked_text):
        have = best.get(m.guid)
        if not have or (search.vtuple(m.version), -feeds.ORDER[m.source]) > \
                (search.vtuple(have.version), -feeds.ORDER[have.source]):
            best[m.guid] = m
    return sorted(best.values(), key=lambda m: m.name.lower())


def download(mod, progress, into):
    """pulls the release asset into a temp folder and returns its path"""
    req = urllib.request.Request(mod.url, headers={"User-Agent": "C3ML"})
    dest = pathlib.Path(into) / mod.asset
    with urllib.request.urlopen(req, context=TLS, timeout=30) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while chunk := r.read(64 * 1024):
            f.write(chunk)
            got += len(chunk)
            if total:
                progress(got / total)
    if mod.sha256:
        h = hashlib.sha256()
        with open(dest, "rb") as f:
            while chunk := f.read(1 << 20):
                h.update(chunk)
        if h.hexdigest().lower() != mod.sha256.lower():
            raise RuntimeError("the download doesnt match the file the index read, so it was left out")
    return dest


def install(mod, layout, progress, mods=None, edition=None, seen=None):
    """puts a mod in or swaps the copy thats in for this one. with mods the dependencies it doesnt
    have yet come along. returns (Nexus mods it needs that someone has to click, (name, why) for any that failed)"""
    with tempfile.TemporaryDirectory(prefix="c3ml-") as t:
        path = download(mod, lambda v: progress(v * 0.7), t)
        layout.swap(path, lambda v: progress(0.7 + v * 0.3), name=mod.name, key=mod.repo, guid=mod.guid)
    s = layout.state()
    # a Nexus file the feed hasnt read yet has no guid til the dll gets looked at.
    # ref is the file it came from so outdated can tell its the same one the catalog has
    ref = getattr(mod, "ref", None) or mod.url
    got = (("guid", mod.guid), ("version", mod.version), ("ref", ref))
    s["installed"][mod.repo].update({k: v for k, v in got if v})
    layout.save_state(s)
    if mods is None:
        return [], []
    seen = seen if seen is not None else set()
    seen.add(mod.guid)
    by_guid = {m.guid: m for m in mods}
    nexus, failed = [], []
    for g, have in needs(layout, mod.repo).items():
        dep = by_guid.get(g)
        # one the catalog doesnt have or doesnt have newer just stays a needs in the compat check.
        # so does one with a warning since that wants a yes from the player first
        if g in seen or not dep or dep.warn or have and search.vtuple(dep.version) <= search.vtuple(have):
            continue
        seen.add(g)
        if dep.source == "nexus":
            nexus.append(dep)
            continue
        try:
            n, f = install(dep.for_edition(edition), layout, progress, mods, edition, seen)
        except Exception as e:  # noqa: BLE001 the mod itself is in so a dep that breaks just gets said
            failed.append((dep.name, str(e)))
            continue
        nexus += n
        failed += f
    return nexus, failed


def update_all(todo, layout, progress, mods, edition=None):
    """updates each mod on its own so one bad download only costs that one. Nexus ones cant be
    downloaded from here so they come back with the Nexus mods the others need"""
    nexus = [m for m in todo if m.source == "nexus"]
    direct = [m for m in todo if m.source != "nexus"]
    failed, seen = [], {m.guid for m in todo}
    for i, m in enumerate(direct):
        try:
            n, f = install(m.for_edition(edition), layout, lambda v, i=i: progress((i + v) / len(direct)),
                           mods, edition, seen)
        except Exception as e:  # noqa: BLE001 dead link or a broken zip. the old version is still in
            failed.append((m.name, str(e)))
            continue
        nexus += n
        failed += f
    return list({m.guid: m for m in nexus}.values()), failed


def installed(mod, layout):
    """True when some copy of the mod is in the layout, tracked or not"""
    return bool(mod.repo in layout.state().get("installed", {}) or mod.guid and layout.find_guid(mod.guid))


def versions(layout):
    """guid to the newest version any entry has, on or off"""
    out = {}
    for name, _on in layout.entries():
        try:
            guids = layout.guids(name)
        except OSError:
            continue
        for g, v in guids.items():
            if g not in out or search.vtuple(v) > search.vtuple(out[g]):
                out[g] = v
    return out


def outdated(mods, layout):
    """guid to catalog mod for every mod thats in with an older version than the catalog has"""
    have = versions(layout)
    state = layout.state().get("installed", {})
    out = {}
    for m in mods:
        mine = state.get(m.repo, {})
        # the feed version and the one in the dll dont always match. so if the file thats in is
        # the exact file the catalog has, its up to date whatever the versions say
        if mine.get("ref") and mine["ref"] == m.url:
            continue
        # state.json has the version for one whose dll cant be read or has no guid
        v = have.get(m.guid) or mine.get("version")
        if v and search.vtuple(m.version) > search.vtuple(v):
            out[m.guid] = m
    return out


def needs(layout, key):
    """hard BepInDependency guids the mod under key has that nothing in the layout covers.
    guid to the version thats in now or None when its not in at all"""
    mine = {e for f in layout.state().get("installed", {}).get(key, {}).get("files", []) if (e := files.entry_of(f))}
    have = versions(layout)
    own, deps, every = set(), [], []
    for e in mine:
        try:
            dlls = layout.dlls(e).values()
        except OSError:
            continue
        for d in dlls:
            own |= {p["guid"] for p in d.plugins()}
            deps += d.dependencies()
            every.append(d)
    # a dependency only an add-on plugin in the mod has isnt pulled in. the mod works without it
    own |= compat.optional_deps(every)
    out = {}
    for d in deps:
        g, want, v = d["guid"], d["min_version"], have.get(d["guid"])
        if d["hard"] and g not in own and (v is None or want and search.vtuple(v) < search.vtuple(want)):
            out[g] = v
    return out


def remove(mod, layout):
    """moves the mod to C3ML/old so nothing is gone for real"""
    if layout.remove(mod.repo):
        return
    # put in before C3ML kept a file list so the plugin folder is all thats known
    s = layout.state()
    names = s.get("installed", {}).pop(mod.repo, {}).get("names") or []
    if not names and (hit := layout.find_guid(mod.guid)):
        names = [hit]
    for n in names:
        for d in (layout.plugins, layout.disabled):
            if (d / n).exists():
                layout.retire(d / n)
    layout.save_state(s)
