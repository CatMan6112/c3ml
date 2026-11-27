import json, os, pathlib, tempfile, time, urllib.request

from . import games

# Nexus and Thunderstore mods from jimmyking9999999/Metadata-generator. it checks both sites about
# every 8 hours, downloads new versions and reads the dlls, so every entry comes with its BepInPlugin
# guids, versions and hashes. C3ML keeps a copy of each feed in its config folder and only fetches again
# when that copy is an hour old. a failed fetch just keeps the old copy.
# Nexus wont hand out download links without Premium, so a Nexus mod still opens its files page,
# but the Mod Manager Download button there now sends the file back to C3ML through an nxm link.
# Thunderstore lets anyone download, so those install like GitHub ones.

BASE = "https://jimmyking9999999.github.io/Metadata-generator/"
NAMES = ("nexusmods.json", "thunderstore.json")
CACHE = games.config_dir() / "feeds"
MAX_AGE = 3600
# what loads first wins a tie so a direct download beats a page you have to click through
ORDER = {"github": 0, "thunderstore": 1, "nexus": 2}


def refresh(force=False):
    """fetches any feed thats missing or old. True when something new came down"""
    from .catalog import TLS
    got = False
    CACHE.mkdir(parents=True, exist_ok=True)
    for name in NAMES:
        dest = CACHE / name
        if not force and dest.is_file() and time.time() - dest.stat().st_mtime < MAX_AGE:
            continue
        req = urllib.request.Request(BASE + name, headers={"User-Agent": "C3ML"})
        try:
            with urllib.request.urlopen(req, context=TLS, timeout=30) as r:
                data = r.read()
            json.loads(data)  # half a file or an error page never replaces a good copy
        except (OSError, ValueError):
            continue
        fd, tmp = tempfile.mkstemp(dir=CACHE, suffix=".part")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
        got = True
    return got


class FeedMod:
    """one Nexus or Thunderstore entry, shaped like catalog.Mod so the app treats both the same"""

    def __init__(self, e, guid):
        self.source = "nexus" if e.get("SourceName") == "Nexus" else "thunderstore"
        self.repo = e["Id"]  # the key in state.json
        self.guid = guid
        self.name = e.get("Name") or guid
        self.version = (e.get("bepinexPlugins") or {}).get(guid) or e.get("Version") or ""
        self.author = e.get("Author") or ""
        self.desc = e.get("Summary") or ""
        self.first_seen = (e.get("ReleaseDate") or "")[:10]
        self.warn = None
        # Nexus hasnt said adult or not yet so the list puts a yellow ! on it
        self.unrated = e.get("ContainsAdultContent") is not False
        self.sha256 = e.get("SHA256")
        self.url = e.get("DownloadUrl") or ""
        self.asset = f"{self.name}-{e.get('Version')}.zip"
        self.dll = dll_for(e, guid)
        self.page = (e.get("Links") or {}).get("NexusMods") or ""
        self.depends = e.get("Dependencies") or []
        if self.source == "nexus" and self.url.startswith("nexus://"):
            file_id = self.url.rsplit("/", 1)[1]
            self.page = f"{self.page}?tab=files&file_id={file_id}"

    def for_edition(self, _edition):
        return self


def dll_for(e, guid):
    """which dll holds guid. the feed lists both by version so a version thats unique picks it"""
    names = e.get("dllNames") or []
    want = (e.get("bepinexPlugins") or {}).get(guid)
    hits = [d for d, v in (e.get("dllVersions") or {}).items() if v == want]
    return hits[0] if len(hits) == 1 else (names[0] if names else "")


def _read(name):
    try:
        data = json.loads((CACHE / name).read_text())
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _who(e):
    return (e.get("Author") or "").strip().lower()


def load(blocked):
    """every usable entry from the cached feeds. adult ones are out. anything Nexus hasnt
    flagged yet stays in as unrated"""
    entries = [e for name in NAMES for e in _read(name)]
    entries = [e for e in entries if e.get("ContainsAdultContent") is not True and e.get("bepinexPlugins")]
    # a zip that carries CUCoreLib or another library besides its own plugin lists both guids.
    # a guid that another author ships on its own is theirs and not this mod. the same author
    # counts as the owner so a mod uploaded to both sites or twice still owns its guid
    owners = {}
    for e in entries:
        if len(e["bepinexPlugins"]) == 1:
            owners.setdefault(next(iter(e["bepinexPlugins"])), set()).add(_who(e))
    out = []
    for e in entries:
        guids = list(e["bepinexPlugins"])
        mine = [g for g in guids if _who(e) in owners.get(g, {_who(e)})]
        # nothing of its own or two or more mods somebody else ships means its a modpack.
        # its rows would fight the real mods for their guids
        if not mine or len(guids) - len(mine) >= 2:
            continue
        m = FeedMod(e, mine[0])
        words = " ".join([m.name, m.desc, m.guid] + guids)
        if not blocked(words):
            out.append(m)
    return out
