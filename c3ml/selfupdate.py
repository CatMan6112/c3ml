import hashlib, json, os, pathlib, re, shutil, subprocess, sys, tempfile, time, urllib.request, zipfile

from .catalog import TLS

VERSION = "1.0.2"
RELEASES = "https://api.github.com/repos/CatMan6112/c3ml/releases/latest"
# which release zip goes with which build
SUFFIX = {"darwin": "-mac.zip", "win32": "-windows.zip"}
FINISH = "--finish-update"


def ver(tag):
    return tuple(int(n) for n in re.findall(r"\d+", tag))


def fetch(url, accept="application/vnd.github+json"):
    req = urllib.request.Request(url, headers={"User-Agent": "C3ML", "Accept": accept})
    return urllib.request.urlopen(req, timeout=15, context=TLS)


def here():
    """the C3ML.app or C3ML folder thats running. none from source cause theres nothing to swap"""
    if not getattr(sys, "frozen", False) or sys.platform not in SUFFIX:
        return None
    exe = pathlib.Path(sys.executable).resolve()
    if sys.platform == "darwin":
        app = exe.parents[2]
        return app if app.suffix == ".app" else None
    return exe.parent


def pick(rel, platform=sys.platform):
    """the update in a github release if its newer than us and has a zip for this os. none otherwise"""
    tag = rel.get("tag_name", "")
    if rel.get("draft") or rel.get("prerelease") or not ver(tag) or ver(tag) <= ver(VERSION):
        return None
    zips = [a for a in rel.get("assets", []) if a.get("name", "").endswith(SUFFIX.get(platform, "\0"))]
    if not zips:
        return None
    a = zips[0]
    digest = a.get("digest") or ""
    return {"tag": tag, "title": (rel.get("name") or "").strip() or tag,
            "summary": summary(rel.get("body") or ""),
            "url": a["browser_download_url"], "size": a.get("size") or 0,
            "sha256": digest.split(":", 1)[1] if digest.startswith("sha256:") else None}


def newer_release():
    if not here():
        return None
    with fetch(RELEASES) as r:
        return pick(json.load(r))


def summary(body, cap=300):
    # first paragraph of the release notes without the markdown. long ones get cut so the popup stays small
    para = body.replace("\r", "").strip().split("\n\n")[0]
    para = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", para)
    para = " ".join(para.replace("**", "").replace("*", "").replace("`", "").split())
    if len(para) > cap:
        para = para[:cap].rsplit(" ", 1)[0] + ".."
    return para


def download(rel, dest, progress):
    with fetch(rel["url"], accept="application/octet-stream") as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or rel["size"] or 0)
        got = 0
        h = hashlib.sha256()
        while chunk := r.read(1 << 16):
            f.write(chunk)
            h.update(chunk)
            got += len(chunk)
            if total:
                progress(0.85 * got / total)
    if rel.get("sha256") and h.hexdigest() != rel["sha256"].lower():
        raise RuntimeError("the download was damaged")


def trash(path):
    """old copies go where you can still get them back"""
    path = pathlib.Path(path)
    if sys.platform == "darwin":
        bin_ = pathlib.Path.home() / ".Trash"
        dest = bin_ / path.name
        if dest.exists():
            dest = bin_ / f"{path.stem} {time.strftime('%H%M%S')}{path.suffix}"
        shutil.move(str(path), str(dest))
        return
    import ctypes
    from ctypes import wintypes

    class Op(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("aborted", wintypes.BOOL),
                    ("names", ctypes.c_void_p), ("title", wintypes.LPCWSTR)]
    # FO_DELETE with FOF_ALLOWUNDO so it goes to the recycle bin and shows no dialogs
    op = Op(None, 3, str(path) + "\0", None, 0x40 | 0x10 | 0x04 | 0x400, False, None, None)
    if ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) or op.aborted:
        raise OSError(f"couldnt move {path.name} to the recycle bin")


def install(rel, target, progress):
    """gets the update ready. on mac its swapped in by the time this returns. on windows the running
    exe cant be replaced so this returns the new exe to start with FINISH and it does the swap"""
    target = pathlib.Path(target)
    if sys.platform == "darwin" and "/AppTranslocation/" in str(target):
        raise RuntimeError("move C3ML to Applications and open it again")
    if not os.access(target.parent, os.W_OK):
        raise RuntimeError(f"C3ML cant write to {target.parent}")
    work = pathlib.Path(tempfile.mkdtemp(prefix="c3ml-update-"))
    try:
        zp = work / "update.zip"
        download(rel, zp, progress)
        if sys.platform == "darwin":
            return swap_mac(zp, work, target, progress)
        return stage_win(zp, target, progress)
    finally:
        shutil.rmtree(work, ignore_errors=True)  # only our own temp folder


def swap_mac(zp, work, app, progress):
    out = work / "unpacked"
    # ditto keeps the code signature and symlinks. zipfile doesnt
    if subprocess.run(["ditto", "-x", "-k", str(zp), str(out)], capture_output=True).returncode:
        raise RuntimeError("the download was damaged")
    apps = list(out.glob("*.app"))
    if len(apps) != 1:
        raise RuntimeError("the release zip has no app in it")
    progress(0.92)
    # staged on the same disk so the swap is a plain rename
    staged = app.with_name(app.stem + ".update.app")
    if staged.exists():
        trash(staged)
    shutil.move(str(apps[0]), str(staged))
    old = app.with_name(f"{app.stem} {VERSION}.app")
    if old.exists():
        old = app.with_name(f"{app.stem} {VERSION} {time.strftime('%H%M%S')}.app")
    app.rename(old)
    try:
        staged.rename(app)
    except OSError:
        old.rename(app)
        raise
    progress(0.97)
    try:
        trash(old)
    except OSError:
        pass  # it stays next to the new one then
    progress(1.0)
    return None


def stage_win(zp, folder, progress):
    staged = folder.with_name(folder.name + ".update")
    if staged.exists():
        trash(staged)
    with zipfile.ZipFile(zp) as z:
        z.extractall(staged)
    progress(0.95)
    exes = list(staged.glob("*/C3ML.exe"))
    if len(exes) != 1:
        raise RuntimeError("the release zip has no C3ML.exe in it")
    progress(1.0)
    return exes[0]


def finish(target, launch=True):
    """runs from the new copy in C3ML.update once the old C3ML quits. the old folder moves to C3ML.old
    and the new files go where it was. if anything goes wrong the old one goes back"""
    target = pathlib.Path(target)
    new = pathlib.Path(sys.executable).resolve().parent
    old = target.with_name(target.name + ".old")
    if old.exists():
        old = target.with_name(f"{target.name}.old {time.strftime('%H%M%S')}")
    # windows wont rename the folder while the old exe is still running out of it
    for _ in range(120):
        try:
            target.rename(old)
            break
        except OSError:
            time.sleep(0.5)
    else:
        return fail(target, "the old C3ML never closed", launch)
    try:
        shutil.copytree(new, target)
    except OSError as e:
        shutil.rmtree(target, ignore_errors=True)  # the half copy we just made
        old.rename(target)
        return fail(target, str(e), launch)
    if launch:
        subprocess.Popen([str(target / "C3ML.exe")], cwd=str(target), close_fds=True)
    return True


def fail(target, why, launch):
    from . import games
    s = games.load_settings()
    s["update_error"] = why
    games.save_settings(s)
    if launch and (target / "C3ML.exe").exists():
        subprocess.Popen([str(target / "C3ML.exe")], cwd=str(target), close_fds=True)
    return False


def tidy():
    """the leftovers from the last update go to the trash. whatever cant go yet goes next time"""
    me = here()
    if not me:
        return
    if sys.platform == "darwin":
        left = [me.with_name(me.stem + ".update.app")]
    else:
        left = [me.with_name(me.name + ".update")] + list(me.parent.glob(me.name + ".old*"))
    for p in left:
        # only folders an update made. those always have C3ML in them
        if (p / "Contents/MacOS/C3ML").exists() or (p / "C3ML.exe").exists() or list(p.glob("*/C3ML.exe")):
            try:
                trash(p)
            except OSError:
                pass
