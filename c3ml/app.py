import datetime, os, queue, re, subprocess, sys, threading, webbrowser
import tkinter as tk
from tkinter import filedialog

from . import catalog, compat, feeds, files, games, nxm, profiles, register, search, selfupdate
from .profilewin import ProfileWindow
from .ui import BG, DIM, FILL, INK, LINK, RED, Bar, Button, Dropdown, Fonts, KeyWindow, Notice, ProgressWindow, arrow, \
    checkbox, fit, later, link

# C3ML on its own. the same window works for any install and MOS:U is one of them.

W, ROWS, RH = 420, 12, 20
AMBER = "#e6a800"
LX, LY = 16, 224
NEW_DAYS = 14
BAD = ("broken", "conflict", "needs")
# partly gets the question mark but stays on. only the code that touches the missing stuff breaks
ASK = BAD + ("partly",)
IS_VALUES = list(dict.fromkeys(search.IS.values()))
# only the installed tab has compat results and patchers and external mods
COMPAT = ("broken", "conflict", "needs", "partly", "unchecked", "patcher", "external")
SY = 192
SITE = "https://catman6112.dev"
NXM_ASK = "Should Nexus mod manager downloads open in C3ML?"
UNRATED_NOTE = "Hey! This mod hasnt been set as NSFW or SFW yet.. It could contain adult content..."
PATCHER_NOTE = (
    "Hey! This is a patcher. This runs separately from the mod. If you toggle off, for example, "
    "Casualties Together, its patcher would still run as it is more deeply integrated into BepInEx "
    "than this program disables by default. If you added this mod by hand, then there is no easy way "
    "to toggle off a patcher if its sister mod is disabled. (at least that I know of.) However, if the "
    "main/sister mod was added through C3ML, it will be disabled automatically. If you download "
    "a mod with a patcher, and disable that mod, be sure to disable its patcher. You can search "
    "\"is:patcher\" in the launcher to see all patchers installed.")


class Said(Exception):
    """a job that finished but has something to say. the text goes on the error line as is"""


class App:
    def __init__(self, nxm_link=None):
        self.root = root = tk.Tk()
        root.title("C3ML")
        root.configure(bg=BG)
        root.resizable(False, False)
        # dock icon on mac, taskbar icon on windows and linux
        self.icon = tk.PhotoImage(file=os.path.join(os.path.dirname(__file__), "assets", "logo.png"))
        root.iconphoto(True, self.icon)
        self.f = Fonts()
        self.settings = games.load_settings()
        self.installs = games.find(self.settings.get("folders", []))
        self.at = 0
        last = self.settings.get("last")
        for i, g in enumerate(self.installs):
            if str(g.root) == last:
                self.at = i
        self.tab = "installed"
        self.mods = catalog.load()
        self.top = {"installed": 0, "get": 0}
        self.seen = None
        self.busy = False
        self.todo = []  # catalog mods with a newer version than the one thats in
        self.pages = []  # Nexus pages to open once whats running is done
        # Nexus pages waiting for their button to be pressed. only the first one opens in the browser,
        # the next opens when its nxm link comes back, so Update all doesnt open a tab per mod
        self.nexus_queue = []
        self.nexus_shown = set()  # already open, so it doesnt open twice
        self.link_mod = None  # the Nexus mod the running job came from a link for
        self.q = queue.Queue()
        threading.Thread(target=lambda: feeds.refresh() and self.q.put(("feeds", None)), daemon=True).start()
        self.popup = None
        self.pwin = None
        self.just_on = None
        # nxm links wait here til nothing else is going in
        self.links = [nxm_link] if nxm_link else []
        self.listener = None
        try:
            self.listener = nxm.Listener(lambda url: self.q.put(("nxm", url)))
        except OSError:
            pass  # links just start their own window then
        threading.Thread(target=register.refresh, daemon=True).start()
        self.release = None  # a newer C3ML waiting for a quiet moment to ask about
        threading.Thread(target=self.check_update, daemon=True).start()

        self.LW = W - 2 * LX
        self.bottom = LY + ROWS * RH + 4
        h = self.bottom + 76
        cv = self.cv = tk.Canvas(root, width=W, height=h, bg=BG, highlightthickness=0, bd=0)
        cv.pack()
        mid = W / 2
        self.logo = tk.PhotoImage(file=os.path.join(os.path.dirname(__file__), "assets", "logo-96.png"))
        cv.create_image(mid, 14, image=self.logo, anchor="n")
        cv.create_text(mid, 128, text="Cat's Casual Casualties Mod Loader", font=self.f.small, fill=INK)

        site = cv.create_text(W - 8, 8, text="catman6112", font=self.f.under, fill=LINK, anchor="ne")
        cv.create_text(cv.bbox(site)[0], 8, text="made by ", font=self.f.small, fill=INK, anchor="ne")
        link(cv, site, lambda: webbrowser.open(SITE))

        # game name and its profile sit side by side. draw_game centers the pair
        self.game = cv.create_text(mid, 152, text="", font=self.f.under, fill=LINK, anchor="w")
        link(cv, self.game, self.next_install)
        self.prof = cv.create_text(mid, 152, text="", font=self.f.under, fill=LINK, anchor="w")
        link(cv, self.prof, self.open_profiles)

        self.tabs = {}
        for key, text, x in (("installed", "Installed", mid - 50), ("get", "Get mods", mid + 50)):
            t = cv.create_text(x, 178, text=text, font=self.f.bold, fill=INK)
            link(cv, t, lambda k=key: self.show(k))
            self.tabs[key] = t
        # only there while something has a newer version
        up = cv.create_text(LX + self.LW, 178, text="Update all", font=self.f.under, fill=LINK, anchor="e",
                            tags="upall")
        for item in (up,) + arrow(cv, cv.bbox(up)[0] - 8, 178, tags="upall"):
            link(cv, item, lambda: self.update(self.todo))
        cv.itemconfig("upall", state="hidden")

        # search box. a real Entry for the typing with a drawn box around it so it matches the rest
        sy = SY
        cv.create_rectangle(LX, sy, LX + self.LW, sy + 22, outline=INK, fill=BG)
        cv.create_oval(LX + 7, sy + 5, LX + 15, sy + 13, outline=INK, width=1.5)
        cv.create_line(LX + 14, sy + 12, LX + 18, sy + 16, fill=INK, width=1.5)
        self.query = tk.StringVar()
        self.entry = tk.Entry(root, textvariable=self.query, font=self.f.small, bg=BG, fg=INK,
                              insertbackground=INK, relief="flat", bd=0, highlightthickness=0)
        cv.create_window(LX + 24, sy + 11, window=self.entry, anchor="w", width=self.LW - 48, height=18)
        self.clear = cv.create_text(LX + self.LW - 11, sy + 11, text="\u00d7", font=self.f.bold, fill=DIM,
                                    state="hidden")
        link(cv, self.clear, lambda: (self.query.set(""), self.entry.focus_set()))
        self.typed = None
        self.query.trace_add("write", self.on_type)
        self.drop = Dropdown(cv, self.f, self.completed, LX + self.LW)
        for key in ("<Down>", "<Up>", "<Return>", "<Tab>", "<Escape>"):
            self.entry.bind(key, self.drop_key)
        for key in ("<KeyRelease-Left>", "<KeyRelease-Right>", "<KeyRelease-Home>", "<KeyRelease-End>",
                    "<ButtonRelease-1>"):
            self.entry.bind(key, self.complete)
        cv.bind("<Button-1>", self.click_away, add="+")
        self.menu, self.menu_for, self.on_screen = Dropdown(cv, self.f, self.menu_pick, LX + self.LW - 4, "menu"), None, []
        # tk on mac called the right button 2 until 8.7
        cv.bind("<Button-2>" if sys.platform == "darwin" and tk.TkVersion < 8.7 else "<Button-3>", self.context)

        cv.create_rectangle(LX, LY, LX + self.LW, self.bottom, outline=INK, fill=BG)
        self.err = cv.create_text(mid, self.bottom + 8, text="", font=self.f.small, fill=RED,
                                  width=W - 32, justify="center", anchor="n")
        # buttons start right of the dune so it gets the corner to itself
        bw, gap = 74, 8
        bx = LX + self.LW - (4 * bw + 3 * gap)
        by = self.bottom + 36
        self.add_btn = Button(cv, self.f, bx, by, bw, "Add mod", self.add)
        Button(cv, self.f, bx + bw + gap, by, bw, "Game", self.pick_game)
        Button(cv, self.f, bx + 2 * (bw + gap), by, bw, "Folder", self.open_folder)
        Button(cv, self.f, bx + 3 * (bw + gap), by, bw, "Done", root.destroy)

        self.h = h
        self.dune = tk.PhotoImage(file=os.path.join(os.path.dirname(__file__), "assets", "dune.png"))
        self.dune_id = cv.create_image(-120, h + 12, image=self.dune, anchor="sw")
        cv.tag_lower(self.dune_id)
        root.after(400, self.slide_dune, 0)

        cv.bind("<MouseWheel>", lambda e: self.scroll(-1 if e.delta > 0 else 1))
        # tk 9 on mac sends trackpad scrolling as its own event in pixels
        self.px = 0
        try:
            cv.bind("<TouchpadScroll>", self.touch)
        except tk.TclError:
            pass  # older tk doesnt have it
        cv.bind("<Button-4>", lambda _e: self.scroll(-1))  # linux wheel
        cv.bind("<Button-5>", lambda _e: self.scroll(1))
        root.bind("<Escape>", self.escape)
        root.bind("<Command-f>" if sys.platform == "darwin" else "<Control-f>",
                  lambda _e: (self.entry.focus_set(), self.entry.select_range(0, "end")))
        self.show("installed")
        why = self.settings.pop("update_error", None)
        if why:
            games.save_settings(self.settings)
            self.error(f"Update failed: {why}")
        self.poll()
        root.after(100, self.pump)
        root.after(50, lambda: (root.lift(), root.focus_force()))
        root.after(300, self.next_link)

    # which install

    @property
    def install(self):
        return self.installs[self.at] if self.installs else None

    def draw_game(self):
        g = self.install
        prof = f"({fit(profiles.active(g.layout), 130, self.f.under)})" if g else ""
        pw = self.f.under.measure(prof)
        game = fit(g.label if g else "No game found", W - 48 - pw, self.f.under)
        gw = self.f.under.measure(game)
        gap = 6 if prof else 0
        x = (W - gw - gap - self.f.under.measure(prof)) / 2
        self.cv.coords(self.game, x, 152)
        self.cv.itemconfig(self.game, text=game)
        self.cv.coords(self.prof, x + gw + gap, 152)
        self.cv.itemconfig(self.prof, text=prof)

    def open_profiles(self):
        if self.busy or not self.install:
            return
        if self.pwin:
            self.pwin.win.lift()
            return
        self.pwin = ProfileWindow(self.root, self.f, self.install, lambda: self.busy, self.profiles_changed)

    def profiles_changed(self, closed=False):
        if closed:
            self.pwin = None
        self.top["installed"] = 0
        self.redraw()

    def close_profiles(self):
        if self.pwin:
            self.pwin.win.destroy()
            self.pwin = None

    def next_install(self):
        if self.busy or len(self.installs) < 2:
            return
        self.close_profiles()
        self.at = (self.at + 1) % len(self.installs)
        self.remember()
        self.redraw()

    def pick_game(self):
        if self.busy:
            return
        d = filedialog.askdirectory(parent=self.root, title="Game folder")
        if not d:
            return
        folders = self.settings.setdefault("folders", [])
        if d not in folders:
            folders.append(d)
        self.close_profiles()
        self.installs = games.find(folders)
        self.at = next((i for i, g in enumerate(self.installs) if str(g.root) == d), 0)
        self.remember()
        self.redraw()

    def remember(self):
        if self.install:
            self.settings["last"] = str(self.install.root)
        games.save_settings(self.settings)

    # drawing

    def show(self, tab):
        self.tab = tab
        self.drop.hide()
        self.menu.hide()
        for k, t in self.tabs.items():
            self.cv.itemconfig(t, font=self.f.bold if k == tab else self.f.under,
                               fill=INK if k == tab else LINK)
        self.add_btn.set(tab == "installed")
        self.redraw()

    def redraw(self):
        self.error("")
        if self.install:
            try:
                profiles.recover(self.install.layout)
                self.install.layout.recover()
                why = self.install.ready()
            except OSError as e:
                why = str(e)
            if why:
                self.error(f"The game wont load mods from C3ML: {why}")
        self.draw_game()
        self.seen = None
        self.draw_list()

    def error(self, msg):
        self.cv.itemconfig(self.err, text=msg)

    # search

    def on_type(self, *_):
        self.cv.itemconfig(self.clear, state="normal" if self.query.get() else "hidden")
        self.complete()
        if self.typed:
            self.root.after_cancel(self.typed)
        self.typed = self.root.after(80, self.searched)

    def searched(self):
        self.typed = None
        self.top[self.tab] = 0
        self.draw_list()

    def token(self):
        """(start, end, key, typed value) for an is: or not: filter under the cursor or None"""
        text = self.query.get()
        # setting the text from code runs this before the entry moves its cursor back in range
        cur = min(self.entry.index("insert"), len(text))
        start, end = cur, cur
        while start and not text[start - 1].isspace():
            start -= 1
        while end < len(text) and not text[end].isspace():
            end += 1
        m = re.fullmatch(r"(-?(?:is|not):)(\S*)", text[start:cur], re.I)
        return (start, end, m.group(1), m.group(2).lower()) if m else None

    def complete(self, *_):
        t = self.token()
        if not t:
            self.drop.hide()
            return
        vals = [v for v in IS_VALUES if self.tab == "installed" or v not in COMPAT]
        items = [v for v in vals if v.startswith(t[3])] or [v for v in vals if t[3] in v]
        if not items or items == [t[3]]:
            self.drop.hide()
            return
        x = LX + 24 + self.f.small.measure(self.query.get()[:t[0]]) - 6
        self.drop.show(x, SY + 22, items)

    def completed(self, value):
        t = self.token()
        if not t:
            return
        text = self.query.get()
        before, after = text[:t[0]] + t[2] + value, text[t[1]:]
        self.query.set(before + ("" if after.startswith(" ") else " ") + after)
        self.entry.icursor(len(before) + 1)
        self.drop.hide()
        self.entry.focus_set()

    def drop_key(self, e):
        if not self.drop.open:
            return None
        if e.keysym == "Down":
            self.drop.move(1)
        elif e.keysym == "Up":
            self.drop.move(-1)
        elif e.keysym in ("Return", "Tab"):
            self.drop.pick()
        else:
            self.drop.hide()
        return "break"

    def click_away(self, _e):
        if self.drop.open and "ac" not in self.cv.gettags("current"):
            self.drop.hide()
        if self.menu.open and "menu" not in self.cv.gettags("current"):
            self.menu.hide()

    def context(self, e):
        self.menu.hide()
        if self.busy or self.tab != "installed" or not LX <= e.x <= LX + self.LW:
            return
        r = int((e.y - LY - 2) // RH)
        if 0 <= r < len(self.on_screen) and e.y >= LY + 2:
            self.menu_for = self.on_screen[r]
            self.menu.show(e.x, e.y, ["Delete"])

    def menu_pick(self, _item):
        row, self.menu_for = self.menu_for, None
        if not row or self.busy or not self.install:
            return
        try:
            self.install.layout.delete(row["entry"])
            self.error("")
        except (OSError, RuntimeError) as e:
            self.error(f"Could not delete {row['name']}: {e}")
        self.draw_list()

    def escape(self, _e):
        if self.menu.open:
            self.menu.hide()
        elif self.query.get():
            self.query.set("")
        else:
            self.root.destroy()

    def rows(self):
        """every row for the tab as a dict. search reads the same dicts"""
        g = self.install
        self.todo = []
        if not g:
            return []
        lay = g.layout
        by_guid = {m.guid: m for m in self.mods}
        old = catalog.outdated(self.mods, lay)
        self.todo = list(old.values())
        new_since = (datetime.date.today() - datetime.timedelta(days=NEW_DAYS)).isoformat()
        entries = []
        for name, on in lay.entries():
            try:
                guids = lay.guids(name)
            except OSError:
                guids = {}
            entries.append((name, on, guids))
        if self.tab == "installed":
            owned = {f.split("/")[1] if f.startswith("plugins/") else "/".join(f.split("/")[:2])
                     for mod in lay.state().get("installed", {}).values() for f in mod.get("files", [])
                     if f.count("/")}
            try:
                verdicts = self.verdicts()
            except OSError:
                verdicts = {}
            out = []
            for name, on, guids in entries:
                v = verdicts.get(name)
                state = v.state if v else "unknown"
                mod = next((by_guid[x] for x in guids if x in by_guid), None)
                have_v = next(iter(guids.values()), "")
                shown = name.removeprefix(files.PATCHER)
                out.append({
                    "name": shown[:-4] if shown.lower().endswith(".dll") else shown, "ver": "",
                    "patcher": name.startswith(files.PATCHER), "external": name not in owned,
                    "on": on, "cmd": lambda n=name, o=on: self.flip(n, o), "mod": mod, "entry": name,
                    "guids": guids, "version": have_v,
                    "author": mod.author if mod else "", "desc": mod.desc if mod else "",
                    "installed": True, "notinstalled": False, "enabled": on, "disabled": not on,
                    "upgradeable": bool(mod and mod.guid in old),
                    "new": bool(mod and mod.first_seen >= new_since), "unrated": bool(mod and mod.unrated),
                    "verdict": v, "broken": state == "broken", "conflict": state == "conflict",
                    "needs": state == "needs", "partly": state == "partly", "unchecked": state == "unknown"})
            return out
        state = lay.state().get("installed", {})
        where = {}
        for name, on, guids in entries:
            for x, v in guids.items():
                where[x] = (on, v)
        out = []
        for m in self.mods:
            on, have_v = where.get(m.guid, (None, state.get(m.repo, {}).get("version")))
            have = m.guid in where or m.repo in state
            out.append({
                "name": m.name, "ver": m.version, "on": have, "cmd": lambda m=m, h=have: self.get(m, h), "mod": m,
                "guids": {m.guid: m.version}, "version": m.version, "author": m.author, "desc": m.desc,
                "installed": have, "notinstalled": not have, "enabled": bool(on), "disabled": have and on is False,
                "upgradeable": have and m.guid in old,
                "new": m.first_seen >= new_since, "unrated": m.unrated})
        return out

    def verdicts(self):
        g = self.install
        world = g.world()
        return compat.review(world, g.layout, {m.guid: m.dll for m in self.mods}, games.alternates(world))

    def park_bad(self):
        """moves broken mods to disabled one at a time and checks again after each.
        that way two copies or two mods that hate each other only lose one side"""
        g = self.install
        if not g or self.busy:
            return
        lay, tried = g.layout, set()
        while True:
            try:
                verdicts = self.verdicts()
                live = {n for n, on in lay.entries() if on}
            except OSError:
                return
            # whatever got ticked last goes last so turning on one side of a conflict keeps it on
            bad = sorted((n for n, v in verdicts.items() if n in live and n not in tried and v.state in BAD),
                         key=lambda n: (n == self.just_on, n.lower()))
            if not bad:
                return
            tried.add(bad[0])
            try:
                lay.set_entry(bad[0], False)
            except (OSError, RuntimeError) as e:
                self.error(f"Could not move {bad[0]}: {e}")

    def draw_list(self, force=True):
        if self.tab == "installed":
            self.park_bad()
        try:
            rows = search.apply(self.rows(), self.query.get())
        except OSError:
            rows = []
        self.cv.itemconfig("upall", state="normal" if self.todo else "hidden")
        key = [(r["name"], r["ver"], r["on"], r.get("verdict") and r["verdict"].state, r["upgradeable"])
               for r in rows]
        if key == self.seen and not force:
            return
        self.seen = key
        cv = self.cv
        cv.delete("row")
        top = self.top[self.tab] = max(0, min(self.top[self.tab], len(rows) - ROWS))
        self.on_screen = rows[top:top + ROWS]
        g = self.install
        # names go grey when theres no BepInEx since nothing would load them
        live = INK if g and g.has_bepinex() else DIM
        for r, row in enumerate(rows[top:top + ROWS]):
            name, ver, on, cmd = row["name"], row["ver"], row["on"], row["cmd"]
            v = row.get("verdict")
            bad = bool(v and v.state in BAD)
            ask = bool(v and v.state in ASK)
            pat = bool(row.get("patcher"))
            y = LY + 2 + r * RH + RH / 2
            vw = self.f.small.measure(ver) + 24 if ver else 0
            un = bool(row.get("unrated"))
            up = bool(row["upgradeable"] and row.get("mod"))
            qm = self.f.bold.measure("?") + 6
            bm = self.f.bold.measure("!") + 6
            qw = qm * (ask + pat) + bm * un + 16 * up
            room = self.LW - 48 - vw - qw
            tag = row["author"] or ("patcher" if row.get("patcher") else "")
            who = fit(tag, min(110, room // 3), self.f.tiny) if tag else ""
            aw = self.f.tiny.measure(who) + 8 if who else 0
            shown = fit(name, room - aw, self.f.small)
            box, mark, label = checkbox(cv, self.f.small, LX + 8, y, shown, cmd, tags="row")
            end = LX + 26 + self.f.small.measure(shown)
            if bad:
                slash = cv.create_line(LX + 25, y + 1, end + 1, y + 1, fill=RED, width=2, tags="row")
                cv.tag_bind(slash, "<Button-1>", lambda _e, c=cmd: later(cv, c))
            if ask:
                q = cv.create_text(end + 6, y, text="?", font=self.f.bold, fill=RED, anchor="w", tags="row")
                link(cv, q, lambda v=v: self.why(v))
            if pat:
                q = cv.create_text(end + 6 + qm * ask, y, text="?", font=self.f.bold, fill=FILL,
                                   anchor="w", tags="row")
                link(cv, q, lambda: Notice(self.root, self.f, PATCHER_NOTE))
            if un:
                q = cv.create_text(end + 6 + qm * (ask + pat), y, text="!", font=self.f.bold, fill=AMBER,
                                   anchor="w", tags="row")
                link(cv, q, lambda: Notice(self.root, self.f, UNRATED_NOTE))
            if up:
                for item in arrow(cv, end + 11 + qm * (ask + pat) + bm * un, y, tags="row"):
                    link(cv, item, lambda m=row["mod"]: self.update([m]))
            if who:
                a = cv.create_text(end + 6 + qw, y + 1, text=who, font=self.f.tiny,
                                   fill=DIM, anchor="w", tags="row")
                q = "@" + row["author"] if row["author"] else "is:patcher"
                link(cv, a, lambda q=q: (self.query.set(q), self.entry.icursor("end")))
            cv.itemconfig(mark, state="normal" if on and not bad else "hidden")
            cv.itemconfig(label, fill=DIM if bad else (FILL if pat and live == INK else live) if on
                          else (INK if self.tab == "get" else DIM))
            if bad:
                cv.itemconfig(box, outline=DIM)
            if ver:
                cv.create_text(LX + self.LW - 20, y, text=ver, font=self.f.small, fill=DIM, anchor="e", tags="row")
        if len(rows) > ROWS:
            x, t, h = LX + self.LW - 10, LY + 4, ROWS * RH - 4
            size = max(12, h * ROWS / len(rows))
            y = t + (h - size) * top / (len(rows) - ROWS)
            cv.create_rectangle(x, y, x + 6, y + size, outline="", fill="#0000cc", tags="row")
        cv.tag_raise("ac")
        cv.tag_raise("menu")

    def touch(self, e):
        _dx, dy = (int(v) for v in self.root.tk.splitlist(self.root.tk.call("tk::PreciseScrollDeltas", e.delta)))
        self.px += dy
        rows = int(self.px / RH)
        if rows:
            self.px -= rows * RH
            self.scroll(-rows)

    def scroll(self, d):
        self.menu.hide()
        if self.drop.open:
            self.drop.scroll(d)
            return
        self.top[self.tab] += d
        self.draw_list()

    def poll(self):
        # catches dlls dragged into the folder while the window is up
        if not self.busy:
            self.draw_list(force=False)
        self.root.after(1500, self.poll)

    def why(self, v):
        me = v.dll or "This mod"
        lines, alts = [], []
        for it in v.items:
            k = it["kind"]
            if k == "needs":
                lines.append(f"{me} requires {it['dll']}" + (f" {it['want']} or newer" if it["want"] else "") + "! :(")
            elif k == "game":
                alts += it["alts"]
                if it["fatal"]:
                    lines.append(f"{me} patches {it['what']} but the game doesnt have it! :(")
                elif it["patch"]:
                    lines.append(f"{me} patches {it['what']} but the game doesnt have it, so that bit wont work :(")
                else:
                    lines.append(f"{me} wants {it['what']} but the game doesnt have it, so some of it wont work :(")
            elif k == "mod":
                lines.append(f"{me} wants {it['what']} but {it['dll']} doesnt have it! :(")
            elif k == "cant":
                lines.append(f"{me} refuses to run with {it['dll']}! :(")
            elif k == "twice":
                lines.append(f"{me} is in here twice! :(")
            elif k == "process":
                lines.append(f"{me} only runs in {' or '.join(it['procs'])}! :(")
        lines = list(dict.fromkeys(lines))
        if len(lines) > 6:
            lines = lines[:5] + [f"and {len(lines) - 5} more problems :("]
        lines += [f"It might have been built for the {a}?" for a in dict.fromkeys(alts)]
        Notice(self.root, self.f, "\n\n".join(lines))

    # doing stuff

    def loaded(self, job):
        """the job with MOS:U mod loading switched on first when its off, since nothing would load"""
        g = self.install
        if not g or not g.loader_off():
            return job

        def both(p):
            g.turn_on(lambda v: p(v * 0.3))
            job(lambda v: p(0.3 + v * 0.7))
        return both

    def flip(self, name, on):
        if self.busy:
            return
        if not on and self.install.loader_off():
            lay = self.install.layout
            self.just_on = name
            self.run(name, self.loaded(lambda p: lay.set_entry(name, True)))
            return
        try:
            self.install.layout.set_entry(name, not on)
            self.just_on = None if on else name
            self.error("")
        except (OSError, RuntimeError) as e:
            self.error(f"Could not move {name}: {e}")
        self.draw_list()

    def get(self, mod, have):
        if self.busy or not self.install:
            return
        lay = self.install.layout
        if have:
            try:
                catalog.remove(mod, lay)
            except OSError as e:
                self.error(f"Could not take out {mod.name}: {e}")
            self.draw_list()
            return
        if mod.source == "nexus":
            self.open_nexus([mod.page])
            return
        mod = mod.for_edition(games.edition_of(self.install.world()))
        go = lambda: self.run(mod.name, self.loaded(lambda p: catalog.install(mod, lay, p)))
        if mod.warn:
            Notice(self.root, self.f, mod.warn, title=mod.name, choices=[("Proceed", go), ("Cancel", None)])
        else:
            go()

    def add(self):
        if self.busy or not self.install:
            return
        paths = filedialog.askopenfilenames(parent=self.root, title="Add mod",
                                            filetypes=[("BepInEx mods", "*.dll *.zip")])
        if paths:
            lay = self.install.layout

            def job(p):
                for i, path in enumerate(paths):
                    lay.add_file(path, lambda v, i=i: p((i + v) / len(paths)))
            self.run("C3ML", self.loaded(job))

    def update(self, todo):
        if self.busy or not self.install or not todo:
            return
        g, mods = self.install, self.mods
        if all(m.source == "nexus" for m in todo):
            self.open_nexus([m.page for m in todo])
            return
        edition = games.edition_of(g.world())

        def job(p):
            self.report(*catalog.update_all(todo, g.layout, p, mods, edition))
        self.run(todo[0].name if len(todo) == 1 else "C3ML", self.loaded(job))

    def report(self, nexus, failed):
        # runs in the job. Nexus pages wait til its done and whatever broke goes on the error line
        if nexus:
            self.q.put(("pages", [m.page for m in nexus]))
        if len(failed) == 1:
            raise Said(f"{failed[0][0]} didnt go in: {failed[0][1]}")
        if failed:
            raise Said(f"{len(failed)} mods didnt go in: " + ", ".join(n for n, _ in failed))

    def open_nexus(self, pages):
        # nexus only gives download links to Premium so its own button has to be pressed, updates too
        # that button sends an nxm link and it comes back here if C3ML is the one taking them.
        # these go to the front so a row you just clicked opens now, even if older ones are waiting
        pages = list(dict.fromkeys(p for p in pages if p))
        if not pages:
            return
        self.nexus_queue = pages + [p for p in self.nexus_queue if p not in pages]
        self.nexus_shown -= set(pages)  # so clicking it again opens it again
        if "nxm" not in self.settings and not register.ours():
            Notice(self.root, self.f, NXM_ASK, title="Nexus",
                   choices=[("Yes", lambda: self.take_links(True)),
                            ("No", lambda: self.take_links(False))])
        else:
            self.next_page()

    def next_page(self):
        if not self.nexus_queue or self.nexus_queue[0] in self.nexus_shown:
            return
        # if C3ML isnt the one taking the links nothing comes back to open the next one, so they all open
        if not register.ours():
            pages, self.nexus_queue = self.nexus_queue, []
            for p in pages:
                webbrowser.open(p)
            return
        self.nexus_shown.add(self.nexus_queue[0])
        webbrowser.open(self.nexus_queue[0])

    def link_done(self, mod, pages):
        # the link for that mod came back, so its page is done even if the update didnt go in. the
        # error says why and the arrow stays. Nexus mods an update needs go to the back of the queue
        self.nexus_queue = [p for p in self.nexus_queue if nxm.mod_of(p) != mod]
        self.nexus_queue += [p for p in dict.fromkeys(pages) if p and p not in self.nexus_queue]
        self.next_page()

    def take_links(self, yes):
        self.settings["nxm"] = yes
        games.save_settings(self.settings)
        if yes:
            try:
                register.register()
            except Exception as e:  # noqa: BLE001 anything the OS throws means the links stay where they were
                self.error(f"Could not hook up Nexus links: {e}")
        self.next_page()

    def nexus_key(self, saved):
        self.settings["nexus_key"] = saved
        games.save_settings(self.settings)
        self.next_link()

    def next_link(self):
        if self.busy or not self.links:
            return
        root = self.root
        root.deiconify()
        root.lift()
        root.focus_force()
        if not self.install:
            self.links.clear()
            self.error("Theres no game to put that mod in")
            return
        try:
            link = nxm.Link(self.links[0])
        except ValueError as e:
            self.links.pop(0)
            self.error(str(e))
            return
        key = nxm.api_key(self.settings)
        if not key:
            KeyWindow(root, self.f, self.nexus_key)
            return
        self.links.pop(0)
        known = feeds.load(catalog.blocked_text)
        hit = nxm.match(link, known)
        g, mods = self.install, self.mods
        lay, edition = g.layout, games.edition_of(g.world())

        def job(p):
            try:
                mod = nxm.fetch(link, key, known)
            except nxm.Refused as e:
                if "API key" in str(e) and self.settings.pop("nexus_key", None):
                    games.save_settings(self.settings)  # so the next link asks for a new one
                raise
            # the button on a mod thats already in is its update so the dependencies come too
            if catalog.installed(mod, lay):
                self.report(*catalog.install(mod, lay, p, mods, edition))
            else:
                catalog.install(mod, lay, p)
        self.show("installed")
        self.link_mod = link.mod
        self.run(hit.name if hit else "Nexus", self.loaded(job))

    def slide_dune(self, f):
        # comes in past the bottom left corner and stays there staring
        t = min(1.0, f / 18)
        ease = 1 - (1 - t) ** 3
        self.cv.coords(self.dune_id, -120 + 96 * ease, self.h + 12)
        if t < 1:
            self.root.after(16, self.slide_dune, f + 1)

    def run(self, title, job):
        self.busy = True
        self.error("")
        self.popup = ProgressWindow(self.root, self.f, title)

        def work():
            try:
                job(lambda v: self.q.put(("prog", v)))
                self.q.put(("done", None))
            except Said as e:
                self.q.put(("done", str(e)))
            except Exception as e:  # dead link or a broken zip. nothing to do but say so
                self.q.put(("done", f"{title} didnt go in: {e}"))
        threading.Thread(target=work, daemon=True).start()

    def pump(self):
        try:
            while True:
                kind, v = self.q.get_nowait()
                if kind == "prog" and self.popup:
                    self.popup.set(v)
                elif kind == "nxm":
                    self.links.append(v)
                    self.next_link()
                elif kind == "pages":
                    self.pages += v
                elif kind == "feeds":
                    self.mods = catalog.load()
                    if not self.busy:
                        self.draw_list()
                elif kind == "update":
                    self.release = v
                    self.offer_update()
                elif kind == "uprog" and self.popup:
                    self.popup.set(v)
                elif kind == "updated":
                    self.updated(v)
                elif kind == "upfail":
                    if self.popup:
                        self.popup.close()
                        self.popup = None
                    self.busy = False
                    self.error(f"Update failed: {v}")
                elif kind == "done":
                    if self.popup:
                        self.popup.close()
                        self.popup = None
                    self.busy = False
                    if v:
                        self.error(v)
                    self.draw_list()
                    pages, self.pages = self.pages, []
                    mod, self.link_mod = self.link_mod, None
                    if mod is not None:
                        self.link_done(mod, pages)
                    else:
                        self.open_nexus(pages)
                    self.root.after(50, self.next_link)
                    self.root.after(100, self.offer_update)
        except queue.Empty:
            pass
        self.root.after(100, self.pump)

    # updating C3ML itself

    def check_update(self):
        try:
            rel = selfupdate.newer_release()
        except Exception:  # noqa: BLE001 offline or github is down so it tries again next launch
            rel = None
        # after the check so the copy that just updated has had time to quit
        selfupdate.tidy()
        if rel and rel["tag"] != self.settings.get("skip_update"):
            self.q.put(("update", rel))

    def offer_update(self):
        # waits for whatever is going in and for nxm links so it never pops up over another box
        rel = self.release
        if not rel or self.busy or self.links or self.popup:
            return
        self.release = None
        Notice(self.root, self.f, f"{rel['title']}\n\n{rel['summary']}".strip(), title="Update",
               head="do u wanna update? :3",
               choices=[("No", lambda: self.skip_update(rel)), ("Yes", lambda: self.start_update(rel))])

    def skip_update(self, rel):
        # no is for this version. the next one asks again
        self.settings["skip_update"] = rel["tag"]
        games.save_settings(self.settings)

    def start_update(self, rel):
        if self.busy:
            return
        self.close_profiles()
        self.busy = True
        self.error("")
        self.popup = ProgressWindow(self.root, self.f, "Update")

        def work():
            try:
                self.q.put(("updated", selfupdate.install(rel, selfupdate.here(),
                                                          lambda v: self.q.put(("uprog", v)))))
            except Exception as e:  # noqa: BLE001 anything here leaves the old C3ML as it was
                self.q.put(("upfail", str(e)))
        threading.Thread(target=work, daemon=True).start()

    def updated(self, exe):
        # the new C3ML needs the nxm socket so this one lets go of it first
        if self.listener:
            self.listener.close()
            self.listener = None
        if exe:
            subprocess.Popen([str(exe), selfupdate.FINISH, str(selfupdate.here())], cwd=str(exe.parent),
                             close_fds=True)
        else:
            subprocess.Popen(["open", "-n", str(selfupdate.here())])
        self.root.after(300, self.root.destroy)

    def open_folder(self):
        g = self.install
        if not g:
            return
        d = g.layout.plugins if g.layout.plugins.is_dir() else g.root
        if sys.platform == "darwin":
            subprocess.run(["open", str(d)])
        elif sys.platform == "win32":
            os.startfile(d)
        else:
            subprocess.run(["xdg-open", str(d)])


def main():
    if len(sys.argv) == 3 and sys.argv[1] == selfupdate.FINISH:
        selfupdate.finish(sys.argv[2])
        return
    url = nxm.find(sys.argv[1:])
    if url and nxm.send(url):
        return  # the C3ML thats already open takes it
    app = App(url)
    try:
        app.root.mainloop()
    finally:
        if app.listener:
            app.listener.close()
