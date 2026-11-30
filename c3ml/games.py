import hashlib, json, os, pathlib, re, subprocess, sys

from . import compat, loader
from . import mosu as mosu_mod
from .files import Layout
from .hook import Hook

# finding C:U installs on mac, windows and linux.

FOLDERS = ("Casualties Unknown", "Casualties Unknown Demo")
HOME = pathlib.Path.home()
# MOS:U keeps BepInEx outside the app so plugins survive rebuilds
MOSU = HOME / "Library/Application Support/macos-unknown/mods"
# where the mac steam console drops download_depot files. MOS:U builds from these
STEAM_CONTENT = HOME / "Library/Application Support/Steam/Steam.AppBundle/Steam/Contents/MacOS/steamapps/content"
# label and steam folder and depot path for each copy of the game
EDITIONS = (("full game", "Casualties Unknown", "app_4576490/depot_4576491"),
            ("demo", "Casualties Unknown Demo", "app_4576510/depot_4576511"))
# the game itself. same env var the MOS:U launcher reads
MOSU_APP = pathlib.Path(os.environ.get("CUPORT_APP", HOME / "Applications/Casualties Unknown.app"))


def config_dir():
    if sys.platform == "darwin":
        return HOME / "Library/Application Support/C3ML"
    if sys.platform == "win32":
        return pathlib.Path(os.environ.get("APPDATA", HOME)) / "C3ML"
    return pathlib.Path(os.environ.get("XDG_CONFIG_HOME", HOME / ".config")) / "c3ml"


SETTINGS = config_dir() / "settings.json"
PROFILES = config_dir() / "profiles"


def profile_for(root):
    # the folder name to make it findable and a hash of the full path so two libraries dont share one
    root = pathlib.Path(root).resolve()
    return PROFILES / f"{root.name} {hashlib.sha1(str(root).encode()).hexdigest()[:8]}" / "default"


def load_settings():
    try:
        return json.loads(SETTINGS.read_text())
    except (OSError, ValueError):
        return {}


def save_settings(s):
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(s, indent=1))


class Steam:
    """one Steam install. inside a wine bottle its windows paths get turned into mac ones"""

    def __init__(self, root, bottle=None):
        self.root, self.bottle = pathlib.Path(root), bottle

    def local(self, path):
        if self.bottle is None:
            return pathlib.Path(path)
        return wine_path(self.bottle, path)


def wine_path(bottle, path):
    """C:\\Games\\x in a bottle as a real path, through the bottles dosdevices links"""
    path = path.replace("\\", "/")
    if len(path) < 2 or path[1] != ":":
        return pathlib.Path(path)
    drive = pathlib.Path(bottle) / "dosdevices" / (path[0].lower() + ":")
    try:
        drive = drive.resolve()  # c: is a link to drive_c and the real folder reads nicer
    except OSError:
        pass
    return drive.joinpath(*[x for x in path[2:].split("/") if x])


def _registry_steam():
    import winreg
    out = []
    for hive, key, value in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                             (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                             (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath")):
        try:
            with winreg.OpenKey(hive, key) as k:
                out.append(pathlib.Path(winreg.QueryValueEx(k, value)[0]))
        except OSError:
            pass
    return out


BOTTLES = HOME / "Library/Application Support/CrossOver/Bottles"


def bottles():
    """CrossOver bottles on a mac. each is a little windows with its own C: drive"""
    if sys.platform != "darwin" or not BOTTLES.is_dir():
        return []
    return sorted(b for b in BOTTLES.iterdir() if (b / "dosdevices").is_dir())


def _bottle_steams(bottle):
    spots = [r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"]
    # Steam remembers where it went in the bottles registry, which catches a custom folder
    try:
        reg = (bottle / "user.reg").read_text(errors="replace")
        spots += [m.replace("\\\\", "\\") for m in re.findall(r'^"SteamPath"="([^"]+)"', reg, re.M)]
    except OSError:
        pass
    return [Steam(wine_path(bottle, s), bottle) for s in spots]


def steams():
    if sys.platform == "win32":
        pf = [os.environ.get(v) for v in ("ProgramFiles(x86)", "ProgramFiles")]
        roots = _registry_steam() + [pathlib.Path(p) / "Steam" for p in pf if p]
        out = [Steam(r) for r in roots]
    elif sys.platform == "darwin":
        out = [Steam(HOME / "Library/Application Support/Steam")]
        for b in bottles():
            out += _bottle_steams(b)
    else:
        out = [Steam(r) for r in (HOME / ".steam/steam", HOME / ".steam/root", HOME / ".local/share/Steam",
                                  HOME / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
                                  HOME / "snap/steam/common/.local/share/Steam")]
    return [s for s in out if s.root.is_dir()]


def libraries():
    """(Steam, library folder) for every Steam library on this machine, bottles included"""
    libs, seen = [], set()
    for steam in steams():
        found = [steam.root]
        try:
            vdf = (steam.root / "steamapps/libraryfolders.vdf").read_text(errors="replace")
            found += [steam.local(p.replace("\\\\", "\\")) for p in re.findall(r'"path"\s+"([^"]+)"', vdf)]
        except OSError:
            pass
        for lib in found:
            key = same(lib)
            if key and lib.is_dir() and key not in seen:
                seen.add(key)
                libs.append((steam, lib))
    return libs


def same(path):
    """what makes two paths the same folder. inside a bottle the case can differ and still be one"""
    try:
        st = os.stat(path)
    except OSError:
        return None
    if not st.st_ino:
        # some drives on windows give every file inode 0, so the spelled out path has to do
        return os.path.normcase(os.path.abspath(path))
    return st.st_dev, st.st_ino


def steam_libraries():
    return [lib for _steam, lib in libraries()]


def game_files(root):
    """(Managed folder, process name) for a game folder or a mac .app. (None, None) if theres no game there"""
    root = pathlib.Path(root)
    for app in [root] if root.suffix == ".app" else sorted(root.glob("*.app")):
        managed, macos = app / "Contents/Resources/Data/Managed", app / "Contents/MacOS"
        if managed.is_dir():
            exe = next((x.name for x in sorted(macos.iterdir()) if x.is_file()), None) if macos.is_dir() else None
            return managed, exe
    for data in sorted(root.glob("*_Data")):
        if (data / "Managed").is_dir():
            return data / "Managed", data.name[:-len("_Data")]
    return None, None


_worlds = {}


def world_for(managed, exe=None):
    """one compat.World per Managed folder, read again when the game updates"""
    w = _worlds.get(managed)
    if not w or w.stale():
        w = _worlds[managed] = compat.World(managed, exe)
    return w


def editions():
    """(label, World) for the first copy of each edition that can be found"""
    out = []
    for label, folder, depot in EDITIONS:
        for place in [STEAM_CONTENT / depot] + [lib / "steamapps/common" / folder for lib in steam_libraries()]:
            managed, exe = game_files(place)
            if managed:
                try:
                    out.append((label, world_for(managed, exe)))
                except OSError:
                    continue
                break
    return out


def edition_of(world):
    """demo or full game by matching game code against the copies found. None if its neither"""
    if not world:
        return None
    return next((label for label, w in editions() if w.build == world.build), None)


def alternates(world):
    """the other editions to check a mod against. the copy with the same code as world is skipped"""
    if not world:
        return []
    return [(label, w) for label, w in editions() if w.build != world.build]


class Install:
    """a game folder and the place its mods really live. with a doorstop ini thats a C3ML profile
    and the game folder stays clean. MOS:U passes its own folder cause its already outside the app.
    anything else with BepInEx in the game folder gets used where it is cause theres no way to move it"""

    def __init__(self, label, root, disabled=None, profile=None, game=None, keep=()):
        self.label, self.root = label, pathlib.Path(root)
        self.mosu = None  # the MOS:U game app when this is MOS:U
        self.bottle = None  # the CrossOver bottle the game sits in if its in one
        self.game = pathlib.Path(game) if game else self.root
        if profile is None:
            in_game = (self.root / "BepInEx").is_dir() and not (self.root / "doorstop_config.ini").is_file()
            profile = self.root if in_game else profile_for(self.root)
        self.layout = Layout(profile, disabled, keep)
        self.hook = Hook(self.root, self.layout)

    def ready(self):
        """hooks doorstop if theres one to hook. None or why it couldnt"""
        if self.layout.root == self.root or not self.hook.present():
            return None
        return self.hook.attach()

    def world(self):
        """the games own dlls for compat checks. None when the game cant be found"""
        managed, exe = game_files(self.game)
        if not managed:
            return None
        try:
            return world_for(managed, exe)
        except OSError:
            return None

    def running(self):
        """True while the game is open. a switch then would let BepInEx write config into the wrong profile"""
        _managed, exe = game_files(self.game)
        if not exe:
            return False
        try:
            if sys.platform == "win32":
                out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {exe}.exe", "/NH"],
                                     capture_output=True, text=True).stdout
                return exe.lower() + ".exe" in out.lower()
            if subprocess.run(["pgrep", "-x", exe], capture_output=True).returncode == 0:
                return True
            # under wine or proton its the .exe on some wine processes command line
            return subprocess.run(["pgrep", "-if", re.escape(exe + ".exe")], capture_output=True).returncode == 0
        except OSError:
            return False

    def loader_off(self):
        """True when nothing would load BepInEx as it is. a MOS:U app with mods off
        or a steam copy that never got BepInEx"""
        if self.mosu is not None:
            return not mosu_mod.enabled(self.mosu)
        return loader.missing(self.root)

    def turn_on(self, progress=lambda v: None):
        """switches MOS:U mod loading on the way its launcher does or puts BepInEx in a steam copy"""
        if self.mosu is not None:
            if self.running():
                raise RuntimeError("close the game first, it gets signed again")
            mosu_mod.turn_on(self.mosu, progress)
            return
        if self.running():
            raise RuntimeError("close the game first")
        loader.install(self, config_dir() / "bepinex", progress)

    def has_bepinex(self):
        b = self.layout.bepinex
        if self.loader_off():
            return False
        if self.layout.root != self.root and self.hook.present() and not self.hook.hooked():
            return False
        return (b / "core").is_dir() or (b / "plugins").is_dir()


def mosu():
    """the MOS:U install or None. it shows up even with mods off so they can be turned on from here"""
    if sys.platform != "darwin":
        return None
    app = MOSU_APP if mosu_mod.is_game(MOSU_APP) else mosu_mod.find_app()
    mods = mosu_mod.mods_dir(app) if app else MOSU
    if not app and not mods.is_dir():
        return None
    # the launcher puts its own plugin in macos-unknown/ every time so it belongs to no profile
    g = Install("MOS:U", mods, mods / "disabled", profile=mods, game=app or MOSU_APP, keep={"macos-unknown"})
    g.mosu = app
    return g


def find(extra=()):
    out = []
    # MOS:U is mac only so nobody else gets offered it
    if g := mosu():
        out.append(g)
    seen = set()
    for steam, lib in libraries():
        for name in FOLDERS:
            d = lib / "steamapps/common" / name
            key = same(d)
            if key and d.is_dir() and key not in seen:
                seen.add(key)
                g = Install(f"{name} ({steam.bottle.name} bottle)" if steam.bottle else name, d)
                g.bottle = steam.bottle
                out.append(g)
    for p in extra:
        p = pathlib.Path(p)
        key = same(p)
        if key and p.is_dir() and key not in seen and all(same(i.root) != key for i in out):
            seen.add(key)
            out.append(Install(p.name, p))
    return out
