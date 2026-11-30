import os, pathlib, re, shutil, sys

# points a games doorstop at a C3ML profile so the game folder never gets mods in it. the only
# file C3ML changes in the game folder is doorstop_config.ini. the first time it does the original
# gets copied to <profile>/C3ML/doorstop_config.ini.orig.
#
# BepInEx works out its own root from where the preloader is. so with target_assembly pointing into
# the profile, the plugins and patchers and config and logs all live there too. putting the old ini
# back is the whole uninstall.

INI = "doorstop_config.ini"
# doorstop 4 says target_assembly and doorstop 3 said targetAssembly
KEY = re.compile(r"^(\s*target_?assembly\s*=\s*)(.*?)\s*$", re.I)
# stuff BepInEx makes by itself that isnt worth copying into a profile
SKIP = ("cache", "LogOutput.log", "LogOutput.log.1", "LogOutput.log.2")


def unix_path(p):
    """where a path really is when the windows C3ML runs under wine. None on real windows"""
    if sys.platform != "win32":
        return None
    import ctypes
    try:
        k = ctypes.WinDLL("kernel32")
        f = k.wine_get_unix_file_name
    except (OSError, AttributeError):
        return None
    f.restype, f.argtypes = ctypes.c_void_p, [ctypes.c_wchar_p]
    k.HeapFree.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    # wine only maps folders that are there, so the bit that isnt made yet gets tacked on after
    p, rest = pathlib.PureWindowsPath(p), []
    while not os.path.exists(p) and p.parent != p:
        p, rest = p.parent, [p.name] + rest
    r = f(str(p))
    if not r:
        return None
    try:
        return "/".join([ctypes.string_at(r).decode("utf-8", "surrogateescape").rstrip("/")] + rest)
    finally:
        k.HeapFree(k.GetProcessHeap(), 0, ctypes.c_void_p(r))


def win_path(p):
    """how the game sees a path. under proton or crossover thats the Z: drive. C3ML under wine has
    to say Z: too since its own C: is a different prefix than the one proton runs the game in"""
    p = pathlib.Path(p).resolve()
    if sys.platform == "win32":
        u = unix_path(p)
        return "Z:" + u.replace("/", "\\") if u else str(p)
    return "Z:" + str(p).replace("/", "\\")


def tail(target):
    """the part of a target path from BepInEx on, as parts. None if theres no BepInEx in it"""
    parts = [x for x in re.split(r"[\\/]", target) if x]
    low = [x.lower() for x in parts]
    return parts[low.index("bepinex"):] if "bepinex" in low else None


class Hook:
    def __init__(self, game, layout):
        self.game = pathlib.Path(game)
        self.layout = layout
        self.ini = self.game / INI
        self.orig = layout.c3ml / (INI + ".orig")

    def present(self):
        return self.ini.is_file()

    def target(self):
        try:
            for line in self.ini.read_text(errors="replace").splitlines():
                if m := KEY.match(line):
                    return m.group(2).strip().strip('"')
        except OSError:
            pass
        return None

    def ours(self, target=None):
        t = target if target is not None else self.target()
        # under wine older builds wrote the C: path. thats still ours, so attach swaps it for Z:
        forms = {win_path(self.layout.root)}
        if sys.platform == "win32":
            forms.add(str(pathlib.Path(self.layout.root).resolve()))
        low = t.replace("/", "\\").lower() if t else ""
        return any(low.startswith(f.lower().rstrip("\\") + "\\") for f in forms)

    def hooked(self):
        return self.present() and self.ours()

    def attach(self):
        """returns None when the game now loads from the profile, or why it doesnt"""
        if not self.present():
            return "no doorstop in the game folder"
        t = self.target()
        if t is None:
            return f"{INI} has no target_assembly line"
        rest = tail(t)
        if self.ours(t):
            new = win_path(self.layout.root.joinpath(*rest)) if rest else t
            if new.lower() == t.replace("/", "\\").lower():
                return None
            self.point(new)
            return None
        if not rest:
            return f"doorstop loads {t}, thats not BepInEx"
        if pathlib.PureWindowsPath(t).is_absolute() or t.startswith("/"):
            # some other manager already moved it. leave theirs alone
            return f"doorstop already points somewhere else ({t})"
        self.seed()
        self.layout.c3ml.mkdir(parents=True, exist_ok=True)
        if not self.orig.exists():
            shutil.copy2(self.ini, self.orig)
        self.point(win_path(self.layout.root.joinpath(*rest)))
        return None

    def point(self, new):
        with open(self.ini, encoding="utf-8", errors="replace", newline="") as f:
            lines = f.read().splitlines(keepends=True)
        out = []
        for line in lines:
            m = KEY.match(line.rstrip("\r\n"))
            end = line[len(line.rstrip("\r\n")):]
            out.append(m.group(1) + new + end if m else line)
        with open(self.ini, "w", encoding="utf-8", newline="") as f:
            f.write("".join(out))

    def detach(self):
        """puts the original ini back. the profile stays where it is"""
        if self.orig.is_file():
            shutil.copy2(self.orig, self.ini)

    def seed(self):
        """copies the games own BepInEx into the profile but never over a file the profile already has.
        the games copy stays put so detaching gets the player exactly what they had"""
        src = self.game / "BepInEx"
        if not src.is_dir():
            return
        dst = self.layout.bepinex
        for f in src.rglob("*"):
            rel = f.relative_to(src)
            if rel.parts[0] in SKIP or not f.is_file():
                continue
            d = dst / rel
            if not d.exists():
                d.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, d)
