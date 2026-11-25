"""finding C:U installs on mac, windows and linux"""
import hashlib, json, os, pathlib, re, subprocess, sys

from . import compat
from .files import Layout
from .hook import Hook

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


def steam_roots():
    if sys.platform == "win32":
        pf = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        return [pathlib.Path(pf) / "Steam"]
    if sys.platform == "darwin":
        return [HOME / "Library/Application Support/Steam"]
    return [HOME / ".steam/steam", HOME / ".local/share/Steam",
            HOME / ".var/app/com.valvesoftware.Steam/.local/share/Steam"]


def steam_libraries():
    libs = []
    for root in steam_roots():
        vdf = root / "steamapps/libraryfolders.vdf"
        found = [root]
        try:
            found += [pathlib.Path(p.replace("\\\\", "\\")) for p in re.findall(r'"path"\s+"([^"]+)"', vdf.read_text())]
        except OSError:
            pass
        for lib in found:
            if lib.is_dir() and lib.resolve() not in [l.resolve() for l in libs]:
                libs.append(lib)
    return libs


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
            return subprocess.run(["pgrep", "-x", exe], capture_output=True).returncode == 0
        except OSError:
            return False

    def has_bepinex(self):
        b = self.layout.bepinex
        if self.layout.root != self.root and self.hook.present() and not self.hook.hooked():
            return False
        return (b / "core").is_dir() or (b / "plugins").is_dir()


def find(extra=()):
    out = []
    # MOS:U is mac only so nobody else gets offered it
    if sys.platform == "darwin" and MOSU.is_dir():
        # the launcher puts its own plugin in macos-unknown/ every time so it belongs to no profile
        out.append(Install("MOS:U", MOSU, MOSU / "disabled", profile=MOSU, game=MOSU_APP,
                           keep={"macos-unknown"}))
    for lib in steam_libraries():
        for name in FOLDERS:
            d = lib / "steamapps/common" / name
            if d.is_dir():
                out.append(Install(name, d))
    for p in extra:
        p = pathlib.Path(p)
        if p.is_dir() and all(i.root.resolve() != p.resolve() for i in out):
            out.append(Install(p.name, p))
    return out
