import hashlib, json, os, pathlib, re, shutil, struct, subprocess, sys, time, urllib.request, zipfile

RELEASES = "https://api.github.com/repos/BepInEx/BepInEx/releases?per_page=20"
# what gets used when github cant be asked. bump it after trying a new one on both editions
PIN = ("5.4.23.6", {"win_x64": "6c57a714a892efb4e9e1fef63d608a3391f30ec984031c465404e4ee381a0755",
                    "win_x86": "a4024dafaca5d3784097e34b3c2921415030c0b461e52f30053ed8914be9622d"})
# the doorstop half of BepInEx. its the only part that has to sit next to the exe
GAME_FILES = ("winhttp.dll", "doorstop_config.ini", ".doorstop_version")
# steam app id for each folder in case the appmanifest is gone. proton keeps one prefix per id
APPIDS = {"Casualties Unknown": "4576490", "Casualties Unknown Demo": "4576510"}
EDITION = {"4576490": "full game", "4576510": "demo"}
RECORD = "loader.json"
CROSSOVER = [pathlib.Path(p) / "CrossOver.app/Contents/SharedSupport/CrossOver/bin/wine"
             for p in ("/Applications", pathlib.Path.home() / "Applications")]


def tls():
    # catalog pulls in games and games needs this module first
    from .catalog import TLS
    return TLS


def pe_machine(exe):
    with open(exe, "rb") as f:
        head = f.read(64)
        if head[:2] != b"MZ":
            return None
        f.seek(struct.unpack_from("<I", head, 0x3C)[0])
        pe = f.read(6)
    return struct.unpack_from("<H", pe, 4)[0] if pe[:4] == b"PE\0\0" else None


def kind(root):
    """(zip kind, exe name) for the game in root, read off the games own files.
    the demo and the full game each get looked at on their own so one can move
    unity versions without the other"""
    root = pathlib.Path(root)
    data = next((d for d in sorted(root.glob("*_Data")) if (d / "Managed").is_dir()), None)
    if not data:
        raise RuntimeError("theres no game in that folder")
    exe = root / (data.name[:-len("_Data")] + ".exe")
    if not exe.is_file():
        raise RuntimeError(f"theres no {exe.name}, and C3ML only sets BepInEx up on the windows build")
    if (root / "GameAssembly.dll").exists():
        raise RuntimeError("this build is IL2CPP and BepInEx 5 only loads into mono games")
    k = {0x8664: "win_x64", 0x14C: "win_x86"}.get(pe_machine(exe))
    if not k:
        raise RuntimeError(f"{exe.name} isnt a windows exe BepInEx has a build for")
    return k, exe.name


def missing(root):
    """True for a windows copy of the game with no doorstop at all, so BepInEx can go in"""
    root = pathlib.Path(root)
    if any((root / n).exists() for n in GAME_FILES[:2]):
        return False
    try:
        kind(root)
    except (OSError, RuntimeError):
        return False
    return True


def appid(root):
    root = pathlib.Path(root)
    for acf in sorted(root.parent.parent.glob("appmanifest_*.acf")):
        try:
            text = acf.read_text(errors="replace")
        except OSError:
            continue
        m = re.search(r'"installdir"\s+"([^"]+)"', text)
        if m and m.group(1).lower() == root.name.lower():
            return acf.stem.split("_", 1)[1]
    return APPIDS.get(root.name)


def release(k):
    """newest stable BepInEx 5 with a zip for k, or the pin when github says no"""
    try:
        req = urllib.request.Request(RELEASES, headers={"User-Agent": "C3ML",
                                                        "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=15, context=tls()) as r:
            rels = json.load(r)
        for rel in rels:
            tag = rel.get("tag_name", "")
            if rel.get("draft") or rel.get("prerelease") or not tag.startswith("v5."):
                continue
            ver = tag[1:]
            for a in rel.get("assets", []):
                digest = a.get("digest") or ""
                if a.get("name") == f"BepInEx_{k}_{ver}.zip" and digest.startswith("sha256:"):
                    return {"version": ver, "name": a["name"], "url": a["browser_download_url"],
                            "sha256": digest.split(":", 1)[1]}
    except (OSError, ValueError):
        pass
    ver, sums = PIN
    name = f"BepInEx_{k}_{ver}.zip"
    return {"version": ver, "name": name, "sha256": sums[k],
            "url": f"https://github.com/BepInEx/BepInEx/releases/download/v{ver}/{name}"}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def fetch(rel, cache, progress=lambda v: None):
    """the zip from the cache or downloaded into it. a zip that doesnt match its hash never gets used"""
    cache = pathlib.Path(cache)
    dest = cache / rel["name"]
    if dest.is_file() and sha256(dest) == rel["sha256"]:
        progress(1)
        return dest
    cache.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(".part")
    req = urllib.request.Request(rel["url"], headers={"User-Agent": "C3ML"})
    with urllib.request.urlopen(req, context=tls(), timeout=30) as r, open(part, "wb") as f:
        total, got = int(r.headers.get("Content-Length") or 0), 0
        while chunk := r.read(64 * 1024):
            f.write(chunk)
            got += len(chunk)
            if total:
                progress(got / total)
    if sha256(part) != rel["sha256"]:
        part.unlink()
        raise RuntimeError(f"{rel['name']} didnt match the hash github has for it")
    os.replace(part, dest)
    return dest


def reg_add(path, exe):
    """puts winhttp=native,builtin for exe straight into a wine prefix user.reg.
    only safe while nothing in that prefix is running. the first time the old
    file gets kept as user.reg.c3ml-orig"""
    path = pathlib.Path(path)
    text = path.read_text(encoding="utf-8", errors="surrogateescape")
    key = f"[Software\\\\Wine\\\\AppDefaults\\\\{exe}\\\\DllOverrides]"
    line = '"winhttp"="native,builtin"'
    lines = text.split("\n")
    at = next((i for i, x in enumerate(lines) if x.lower().startswith(key.lower())), None)
    if at is None:
        if text and not text.endswith("\n"):
            text += "\n"
        text += f"\n{key} {int(time.time())}\n{line}\n"
    else:
        end = next((i for i in range(at + 1, len(lines)) if lines[i].startswith("[")), len(lines))
        old = next((i for i in range(at + 1, end) if lines[i].lower().startswith('"winhttp"=')), None)
        if old is not None and lines[old] == line:
            return
        if old is not None:
            lines[old] = line
        else:
            # after the #time line if theres one
            lines.insert(at + 2 if at + 1 < end and lines[at + 1].startswith("#") else at + 1, line)
        text = "\n".join(lines)
    backup = path.with_name(path.name + ".c3ml-orig")
    if not backup.exists():
        shutil.copy2(path, backup)
    tmp = path.with_name(path.name + ".c3ml-tmp")
    tmp.write_text(text, encoding="utf-8", errors="surrogateescape")
    os.replace(tmp, path)


def crossover(bottle, exe):
    key = f"HKCU\\Software\\Wine\\AppDefaults\\{exe}\\DllOverrides"
    wine = next((w for w in CROSSOVER if w.is_file()), None)
    if wine:
        # through wine so a bottle thats open right now doesnt write its old registry back over it
        env = dict(os.environ, CX_BOTTLE_PATH=str(pathlib.Path(bottle).parent))
        r = subprocess.run([str(wine), "--bottle", pathlib.Path(bottle).name, "--no-gui", "reg", "add", key,
                            "/v", "winhttp", "/d", "native,builtin", "/f"],
                           capture_output=True, text=True, env=env, timeout=120)
        if r.returncode == 0:
            return f"crossover bottle {pathlib.Path(bottle).name}"
    reg_add(pathlib.Path(bottle) / "user.reg", exe)
    return f"user.reg in bottle {pathlib.Path(bottle).name}"


def proton(root, exe):
    aid = appid(root)
    if not aid:
        raise RuntimeError("couldnt tell which steam app this is, so proton cant be told to load BepInEx")
    reg = pathlib.Path(root).parent.parent / "compatdata" / aid / "pfx" / "user.reg"
    if not reg.is_file():
        raise RuntimeError("proton hasnt made its prefix for the game yet, it does that on the first launch")
    reg_add(reg, exe)
    return f"proton prefix {aid}"


def here(exe):
    # the prefix the windows C3ML is running in under wine
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"Software\\Wine\\AppDefaults\\{exe}\\DllOverrides") as k:
        winreg.SetValueEx(k, "winhttp", 0, winreg.REG_SZ, "native,builtin")
    return "this wine prefix"


def override(g, exe):
    """wine skips a games own winhttp.dll unless its told not to and without it
    doorstop never runs. windows needs nothing. a mac folder outside a bottle
    has no prefix C3ML knows about"""
    if sys.platform == "win32":
        from .hook import unix_path
        if not unix_path(g.root):
            return None
        # the windows C3ML under wine. a steam game on linux runs in protons own prefix
        if (pathlib.Path(g.root).parent.parent / "compatdata").is_dir():
            return proton(g.root, exe)
        return here(exe)
    if getattr(g, "bottle", None):
        return crossover(g.bottle, exe)
    if sys.platform.startswith("linux"):
        return proton(g.root, exe)
    return None


def install(g, cache, progress=lambda v: None):
    """BepInEx for the game folder g.root. doorstop goes next to the exe and
    BepInEx/core into the profile. then the hook points doorstop at it. a game
    that already keeps BepInEx in its own folder gets core put there instead"""
    root, lay = g.root, g.layout
    k, exe = kind(root)
    for name in GAME_FILES:
        if (root / name).exists():
            raise RuntimeError(f"theres already a {name} in the game folder")
    rel = release(k)
    zp = fetch(rel, cache, lambda v: progress(v * 0.8))
    # before any file moves so a prefix that cant be set leaves the game how it was
    how = override(g, exe)
    placed = []
    with zipfile.ZipFile(zp) as z:
        for info in z.infolist():
            parts = pathlib.PurePosixPath(info.filename.replace("\\", "/")).parts
            if info.is_dir() or not parts or ".." in parts:
                continue
            if len(parts) == 1 and parts[0] in GAME_FILES:
                dest = root / parts[0]
            elif parts[0] == "BepInEx":
                dest = lay.root.joinpath(*parts)
            else:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
            placed.append(str(dest))
    lay.plugins.mkdir(parents=True, exist_ok=True)
    progress(0.9)
    if lay.root != root:
        why = g.hook.attach()
        if why:
            raise RuntimeError(why)
    aid = appid(root)
    lay.c3ml.mkdir(parents=True, exist_ok=True)
    (lay.c3ml / RECORD).write_text(json.dumps({
        "version": rel["version"], "zip": rel["name"], "sha256": rel["sha256"], "kind": k,
        "edition": EDITION.get(aid), "appid": aid, "override": how, "files": placed,
        "when": int(time.time())}, indent=1))
    progress(1)
    return rel["version"]


def installed(layout):
    try:
        return json.loads((layout.c3ml / RECORD).read_text())
    except (OSError, ValueError):
        return None
