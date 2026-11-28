import json, os, pathlib, plistlib, shutil, subprocess, sys, tempfile

HOME = pathlib.Path.home()
SUPPORT = HOME / "Library/Application Support/macos-unknown"
# the MOS:U launcher always puts BepInEx here so plugins survive rebuilds of the game app
MODS = SUPPORT / "mods"
LAUNCHER_SETTINGS = SUPPORT / "launcher.json"
GAME_ID = "com.Orsoniks.CasualtiesUnknown"
LAUNCHER_ID = "dev.catman6112.macos-unknown"
LSREGISTER = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework" \
    "/Support/lsregister"

# everything below copies patcher/cupatch/mods.py from MOS:U (1.4.0) so turning mods on from here
# leaves the game exactly how the launchers Mods box would. if that file changes this has to too
BASE = {"com.apple.security.cs.allow-jit": True,
        "com.apple.security.cs.allow-unsigned-executable-memory": True,
        "com.apple.security.cs.disable-library-validation": True}
DYLD = "com.apple.security.cs.allow-dyld-environment-variables"
ENV = ("DOORSTOP_ENABLED", "DOORSTOP_TARGET_ASSEMBLY", "DYLD_INSERT_LIBRARIES")
OWN = "macos-unknown"


def _spotlight(bundle_id):
    if sys.platform != "darwin":
        return []
    try:
        out = subprocess.run(["mdfind", f"kMDItemCFBundleIdentifier == '{bundle_id}'"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    # an app inside another app is a build leftover, not something anyone plays
    return [pathlib.Path(p) for p in out.splitlines() if p.endswith(".app") and ".app/" not in p]


def _meta(app):
    try:
        return json.loads((pathlib.Path(app) / "Contents/Resources/cuport.json").read_text())
    except (OSError, ValueError):
        return None


def is_game(app):
    """a game app the MOS:U launcher built. its cuport.json gives it away"""
    return _meta(app) is not None


def find_app():
    """the MOS:U game app, wherever the player moved it. None if theres none"""
    spots = [pathlib.Path(os.environ["CUPORT_APP"])] if os.environ.get("CUPORT_APP") else []
    spots += [HOME / "Applications/Casualties Unknown.app", pathlib.Path("/Applications/Casualties Unknown.app")]
    for app in spots:
        if is_game(app):
            return app
    found = [a for a in _spotlight(GAME_ID) if is_game(a)]
    # the newest build if theres more than one
    return max(found, key=lambda a: str(_meta(a).get("built", "")), default=None)


def find_launcher():
    """the MacOS Unknown launcher, for the BepInEx and doorstop it carries. None if its not there"""
    spots = [pathlib.Path("/Applications/MacOS Unknown.app"), HOME / "Applications/MacOS Unknown.app"]
    for app in spots + _spotlight(LAUNCHER_ID):
        if payload(app):
            return app
    return None


def payload(launcher):
    for d in ("Resources", "Frameworks"):
        p = pathlib.Path(launcher) / "Contents" / d / "payload"
        if (p / "mods/libdoorstop.dylib").is_file() and (p / "mods/BepInEx/core").is_dir():
            return p
    return None


def _env(app):
    try:
        return plistlib.loads((pathlib.Path(app) / "Contents/Info.plist").read_bytes()).get("LSEnvironment", {})
    except (OSError, ValueError):
        return {}


def mods_dir(app):
    """the folder BepInEx sits in for this app. read from its doorstop setting and the usual one if its off"""
    target = _env(app).get("DOORSTOP_TARGET_ASSEMBLY") if app else None
    if target:
        parts = pathlib.Path(target).parts
        low = [x.lower() for x in parts]
        if "bepinex" in low:
            return pathlib.Path(*parts[:low.index("bepinex")])
    return MODS


def enabled(app):
    """True when the app would load BepInEx. both the launchers flag and the env have to say so"""
    meta = _meta(app) or {}
    env = _env(app)
    return bool(meta.get("mods")) and all(k in env for k in ENV)


def _install_loader(src, mods):
    # core gets replaced so it matches the launcher. plugins, patchers and config are the players
    core = mods / "BepInEx/core"
    if core.exists():
        shutil.rmtree(core)
    core.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ditto", str(src / "mods/BepInEx/core"), str(core)], check=True, capture_output=True)
    shutil.copy2(src / "mods/libdoorstop.dylib", mods / "libdoorstop.dylib")
    if (src / "mods/licenses").is_dir():
        subprocess.run(["ditto", str(src / "mods/licenses"), str(mods / "licenses")], check=True,
                       capture_output=True)
    for d in ("plugins", "patchers", "config"):
        (mods / "BepInEx" / d).mkdir(exist_ok=True)
    if (src / "ShaderSwap.dll").is_file():
        own = mods / "BepInEx/plugins" / OWN
        if own.exists():
            shutil.rmtree(own)
        own.mkdir()
        shutil.copy2(src / "ShaderSwap.dll", own / "ShaderSwap.dll")


def _configure(app, mods):
    info = app / "Contents/Info.plist"
    p = plistlib.loads(info.read_bytes())
    env = {k: v for k, v in p.get("LSEnvironment", {}).items() if k not in ENV}
    env.update(DOORSTOP_ENABLED="1",
               DOORSTOP_TARGET_ASSEMBLY=str(mods / "BepInEx/core/BepInEx.Preloader.dll"),
               DYLD_INSERT_LIBRARIES=str(mods / "libdoorstop.dylib"))
    env["MONO_IOMAP"] = "all"
    p["LSEnvironment"] = env
    info.write_bytes(plistlib.dumps(p))
    meta = app / "Contents/Resources/cuport.json"
    d = _meta(app) or {}
    d["mods"] = True
    meta.write_text(json.dumps(d, indent=1))


def _sign(app):
    with tempfile.NamedTemporaryFile(suffix=".plist", delete=False) as f:
        f.write(plistlib.dumps(dict(BASE, **{DYLD: True})))
    try:
        subprocess.run(["codesign", "--force", "--deep", "-s", "-", "-o", "runtime",
                        "--entitlements", f.name, str(app)], check=True, capture_output=True)
    finally:
        os.unlink(f.name)


def _tell_launcher():
    # or the launcher sees its box off next time Play is pressed and switches mods back off
    try:
        s = json.loads(LAUNCHER_SETTINGS.read_text())
    except (OSError, ValueError):
        s = {}
    if s.get("mods") is not True:
        s["mods"] = True
        LAUNCHER_SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        LAUNCHER_SETTINGS.write_text(json.dumps(s, indent=1))


def turn_on(app, progress=lambda v: None):
    """does what ticking Mods in the MOS:U launcher does. raises with the reason if it cant"""
    app = pathlib.Path(app)
    launcher = find_launcher()
    src = payload(launcher) if launcher else None
    if not src:
        raise RuntimeError("the MacOS Unknown launcher isnt installed, and thats where BepInEx comes from")
    mods = MODS
    _install_loader(src, mods)
    progress(0.4)
    _configure(app, mods)
    progress(0.5)
    _sign(app)
    progress(0.9)
    # launch services caches LSEnvironment so it has to read the plist again
    subprocess.run([LSREGISTER, "-f", str(app)], capture_output=True)
    _tell_launcher()
    progress(1.0)
