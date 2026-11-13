"""the mods C3ML can get by itself. reads index/candidates.json for now til theres a hosted index"""
import json, pathlib, ssl, tempfile, urllib.request

INDEX = pathlib.Path(__file__).resolve().parent.parent / "index" / "candidates.json"
# python.org builds on mac ship without CA certs
TLS = ssl.create_default_context(cafile="/etc/ssl/cert.pem") if pathlib.Path("/etc/ssl/cert.pem").is_file() \
    else ssl.create_default_context()


class Mod:
    def __init__(self, repo, c, dll):
        p = dll["plugins"][0]
        self.repo, self.tag, self.asset = repo, c["release"], dll["asset"]
        self.dll = pathlib.PurePosixPath(dll["dll"].replace("\\", "/")).name
        self.guid, self.name, self.version = p["guid"], p["name"] or repo.split("/")[1], p["version"]
        self.author, self.desc = repo.split("/")[0], c.get("description", "")
        self.first_seen = c.get("first_seen", "")

    @property
    def url(self):
        return f"https://github.com/{self.repo}/releases/download/{self.tag}/{self.asset}"


def load():
    try:
        data = json.loads(INDEX.read_text())
    except (OSError, ValueError):
        return []
    mods = []
    for repo, c in data.items():
        if c.get("verdict") != "mod" or c.get("reviewed") == "no":
            continue
        dll = next((d for d in c.get("dlls", []) if d["plugins"] and d["assembly_csharp"]), None)
        if dll:
            mods.append(Mod(repo, c, dll))
    return sorted(mods, key=lambda m: m.name.lower())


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
    return dest


def install(mod, layout, progress):
    with tempfile.TemporaryDirectory(prefix="c3ml-") as t:
        path = download(mod, lambda v: progress(v * 0.8), t)
        names = layout.add_file(path, lambda v: progress(0.8 + v * 0.2), name=mod.name, key=mod.repo)
    s = layout.state()
    s["installed"][mod.repo].update(guid=mod.guid, version=mod.version)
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
