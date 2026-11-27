"""the mods C3ML can get by itself. GitHub mods come from index/candidates.json til theres a hosted
index, and only repos marked yes in index/reviewed.json get offered. Nexus and Thunderstore mods come
from feeds.py, where the Nexus adult flag does the reviewing and unflagged ones show as unrated"""
import copy, hashlib, json, pathlib, ssl, tempfile, urllib.request

from . import feeds, search

HERE = pathlib.Path(__file__).resolve().parent.parent / "index"
INDEX = HERE / "candidates.json"
REVIEWED = HERE / "reviewed.json"
# never offered even if reviewed.json says yes. matches the repo name and description and plugin names.
# stems so vibrator and vibration both hit
BLOCKED = ("buttplug", "vibrat", "intiface", "inflation", "bellycarry", "belly carry")
# python.org builds on mac ship without CA certs
TLS = ssl.create_default_context(cafile="/etc/ssl/cert.pem") if pathlib.Path("/etc/ssl/cert.pem").is_file() \
    else ssl.create_default_context()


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


def install(mod, layout, progress):
    with tempfile.TemporaryDirectory(prefix="c3ml-") as t:
        path = download(mod, lambda v: progress(v * 0.8), t)
        names = layout.add_file(path, lambda v: progress(0.8 + v * 0.2), name=mod.name, key=mod.repo)
    s = layout.state()
    # a Nexus file the feed hasnt read yet has no guid til the dll gets looked at
    s["installed"][mod.repo].update({k: v for k, v in (("guid", mod.guid), ("version", mod.version)) if v})
    layout.save_state(s)
    return names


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
