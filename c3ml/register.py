import os, pathlib, plistlib, shlex, subprocess, sys

from . import games

ROOT = pathlib.Path(__file__).resolve().parent.parent
LAUNCHER = games.config_dir() / "c3ml-link"
APPLET = games.config_dir() / "C3ML Links.app"
BUNDLE_ID = "dev.catman6112.c3ml.links"
DESKTOP = pathlib.Path(os.environ.get("XDG_DATA_HOME", pathlib.Path.home() / ".local/share")) \
    / "applications" / "c3ml-nxm.desktop"
LSREGISTER = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework" \
    "/Support/lsregister"


def command():
    """how to start this C3ML without the link"""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    py = pathlib.Path(sys.executable)
    if sys.platform == "win32" and (w := py.with_name("pythonw.exe")).is_file():
        py = w  # no console window flashing up
    return [str(py), "-c", f"import sys; sys.path.insert(0, {str(ROOT)!r}); from c3ml.app import main; main()"]


def _write_launcher():
    # rewritten every start so moving the folder or updating python doesnt break the links
    text = "#!/bin/sh\nexec " + " ".join(shlex.quote(a) for a in command()) + ' "$@"\n'
    LAUNCHER.parent.mkdir(parents=True, exist_ok=True)
    if not LAUNCHER.is_file() or LAUNCHER.read_text() != text:
        LAUNCHER.write_text(text)
    LAUNCHER.chmod(0o755)


# mac

def _cf():
    import ctypes, ctypes.util
    cf = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreFoundation"))
    cs = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreServices"))
    cf.CFStringCreateWithCString.restype = ctypes.c_void_p
    cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    cs.LSCopyDefaultHandlerForURLScheme.restype = ctypes.c_void_p
    cs.LSCopyDefaultHandlerForURLScheme.argtypes = [ctypes.c_void_p]
    cs.LSSetDefaultHandlerForURLScheme.restype = ctypes.c_int32
    cs.LSSetDefaultHandlerForURLScheme.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    return ctypes, cf, cs


UTF8 = 0x08000100


def _mac_handler():
    ctypes, cf, cs = _cf()
    scheme = cf.CFStringCreateWithCString(None, b"nxm", UTF8)
    ref = cs.LSCopyDefaultHandlerForURLScheme(scheme)
    cf.CFRelease(scheme)
    if not ref:
        return None
    buf = ctypes.create_string_buffer(512)
    cf.CFStringGetCString(ref, buf, 512, UTF8)
    cf.CFRelease(ref)
    return buf.value.decode()


# mac wont hand a link to a python script
# so C3ML builds a tiny AppleScript app in its config folder
# that catches the link and passes it on
def _mac_register():
    script = (
        "on open location u\n"
        f"  do shell script quoted form of {_applescript(str(LAUNCHER))} & \" \" & quoted form of u"
        " & \" > /dev/null 2>&1 &\"\n"
        "end open location\n")
    if not APPLET.is_dir():
        subprocess.run(["osacompile", "-o", str(APPLET), "-e", script], check=True, capture_output=True)
        plist = APPLET / "Contents" / "Info.plist"
        info = plistlib.loads(plist.read_bytes())
        info.update(CFBundleIdentifier=BUNDLE_ID, CFBundleName="C3ML Links", LSUIElement=True,
                    CFBundleURLTypes=[{"CFBundleURLName": "Nexus Mods", "CFBundleURLSchemes": ["nxm"]}])
        plist.write_bytes(plistlib.dumps(info))
        # editing the plist breaks osacompile's signature so it gets signed again
        subprocess.run(["codesign", "--force", "--sign", "-", str(APPLET)], check=True, capture_output=True)
    subprocess.run([LSREGISTER, "-f", str(APPLET)], check=True, capture_output=True)
    ctypes, cf, cs = _cf()
    scheme = cf.CFStringCreateWithCString(None, b"nxm", UTF8)
    bundle = cf.CFStringCreateWithCString(None, BUNDLE_ID.encode(), UTF8)
    err = cs.LSSetDefaultHandlerForURLScheme(scheme, bundle)
    cf.CFRelease(scheme)
    cf.CFRelease(bundle)
    if err:
        raise OSError(f"macOS wouldnt set the nxm handler ({err})")


def _applescript(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


# windows

KEY = r"Software\Classes\nxm"


def _win_command():
    return subprocess.list2cmdline(command()) + ' "%1"'


def _win_handler():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY + r"\shell\open\command") as k:
            return winreg.QueryValueEx(k, "")[0]
    except OSError:
        return None


def _win_register():
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, KEY) as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "URL:NXM Protocol")
        winreg.SetValueEx(k, "URL Protocol", 0, winreg.REG_SZ, "")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, KEY + r"\shell\open\command") as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, _win_command())


# linux

def _linux_handler():
    try:
        out = subprocess.run(["xdg-mime", "query", "default", "x-scheme-handler/nxm"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out or None


def _linux_register():
    DESKTOP.parent.mkdir(parents=True, exist_ok=True)
    DESKTOP.write_text(
        "[Desktop Entry]\nType=Application\nName=C3ML\n"
        f'Exec="{LAUNCHER}" %u\n'
        "NoDisplay=true\nMimeType=x-scheme-handler/nxm;\n")
    subprocess.run(["xdg-mime", "default", DESKTOP.name, "x-scheme-handler/nxm"], check=True,
                   capture_output=True, timeout=10)
    subprocess.run(["update-desktop-database", str(DESKTOP.parent)], capture_output=True, timeout=30)


# the three together

def ours():
    try:
        if sys.platform == "darwin":
            return (_mac_handler() or "").lower() == BUNDLE_ID
        if sys.platform == "win32":
            return _win_handler() == _win_command()
        return _linux_handler() == DESKTOP.name
    except Exception:
        return False


# this only runs after the player says yes
# cause Vortex and MO2 want the same nxm links
def register():
    if sys.platform != "win32":
        _write_launcher()
    if sys.platform == "darwin":
        _mac_register()
    elif sys.platform == "win32":
        _win_register()
    else:
        _linux_register()


def refresh():
    """keeps an existing hookup pointing at this copy of C3ML. never takes the links back from
    something else the player picked later"""
    try:
        if sys.platform == "win32":
            h = _win_handler()
            if h and "c3ml" in h.lower() and h != _win_command():
                _win_register()
        elif sys.platform == "darwin":
            if (_mac_handler() or "").lower() == BUNDLE_ID:
                _write_launcher()
        elif _linux_handler() == DESKTOP.name:
            _write_launcher()
    except Exception:
        pass
