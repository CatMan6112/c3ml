"""the profiles window. the tick is the profile in use and clicking a name picks it for the buttons"""
import tkinter as tk

from . import profiles
from .ui import BG, DIM, FILL, INK, RED, Button, Notice, fit, later, link

PW, ROWS, RH = 360, 8, 20
LX, LY = 16, 16


class ProfileWindow:
    def __init__(self, over, fonts, install, blocked, changed):
        self.over, self.f, self.install = over, fonts, install
        self.blocked, self.changed = blocked, changed
        self.lay = install.layout
        self.sel = profiles.active(self.lay)
        self.top = 0
        self.mode = None
        self.win = win = tk.Toplevel(over, bg=BG)
        win.title(f"Profiles: {install.label}")
        win.resizable(False, False)
        win.transient(over)
        win.protocol("WM_DELETE_WINDOW", self.close)
        self.LW = PW - 2 * LX
        self.bottom = LY + ROWS * RH + 4
        ny = self.ny = self.bottom + 10
        h = ny + 22 + 34 + 24 + 16
        cv = self.cv = tk.Canvas(win, width=PW, height=h, bg=BG, highlightthickness=0, bd=0)
        cv.pack()
        cv.create_rectangle(LX, LY, LX + self.LW, self.bottom, outline=INK, fill=BG)

        # the name box only shows up for New, Copy and Rename
        self.name = tk.StringVar()
        self.entry = tk.Entry(win, textvariable=self.name, font=fonts.small, bg=BG, fg=INK,
                              insertbackground=INK, relief="flat", bd=0, highlightthickness=0)
        self.entry.bind("<Return>", lambda _e: self.commit())
        self.entry.bind("<Escape>", lambda _e: (self.ask(None), "break")[1])

        self.err = cv.create_text(PW / 2, ny + 28, text="", font=fonts.small, fill=RED,
                                  width=PW - 32, justify="center", anchor="n")
        bw, gap = 60, 7
        bx = LX + (self.LW - (5 * bw + 4 * gap)) / 2
        by = ny + 22 + 34
        Button(cv, fonts, bx, by, bw, "New", lambda: self.ask("new"))
        self.copy_btn = Button(cv, fonts, bx + (bw + gap), by, bw, "Copy", lambda: self.ask("copy"))
        self.rename_btn = Button(cv, fonts, bx + 2 * (bw + gap), by, bw, "Rename", lambda: self.ask("rename"))
        self.del_btn = Button(cv, fonts, bx + 3 * (bw + gap), by, bw, "Delete", self.delete)
        Button(cv, fonts, bx + 4 * (bw + gap), by, bw, "Done", self.close)

        cv.bind("<MouseWheel>", lambda e: self.scroll(-1 if e.delta > 0 else 1))
        cv.bind("<Button-4>", lambda _e: self.scroll(-1))
        cv.bind("<Button-5>", lambda _e: self.scroll(1))
        win.bind("<Escape>", lambda _e: self.close())

        over.update_idletasks()
        x = over.winfo_rootx() + (over.winfo_width() - PW) // 2
        y = over.winfo_rooty() + max(0, (over.winfo_height() - h) // 2)
        win.geometry(f"+{x}+{y}")
        self.draw()
        win.after(50, lambda: (win.lift(), win.focus_force()))

    def error(self, msg):
        self.cv.itemconfig(self.err, text=msg)

    def draw(self):
        cv = self.cv
        cv.delete("row")
        names = profiles.names(self.lay)
        if self.sel not in names:
            self.sel = names[0]
        now = profiles.active(self.lay)
        self.top = max(0, min(self.top, len(names) - ROWS))
        for r, name in enumerate(names[self.top:self.top + ROWS]):
            y = LY + 2 + r * RH + RH / 2
            sel = name == self.sel
            n = profiles.count(self.lay, name)
            num = f"{n} mod" + ("" if n == 1 else "s")
            hit = cv.create_rectangle(LX + 28, y - RH / 2, LX + self.LW - 14, y + RH / 2, outline="",
                                      fill=FILL if sel else BG, tags="row")
            box = cv.create_rectangle(LX + 8, y - 6, LX + 20, y + 6, outline=INK, fill=BG, tags="row")
            items = [box]
            if name == now:
                items.append(cv.create_line(LX + 11, y, LX + 13, y + 3, LX + 17, y - 3, fill=INK, width=2,
                                            tags="row"))
            for it in items:
                cv.tag_bind(it, "<Button-1>", lambda _e, n=name: later(cv, lambda: self.use(n)))
            nw = self.f.small.measure(num) + 12
            label = cv.create_text(LX + 32, y, text=fit(name, self.LW - 60 - nw, self.f.small),
                                   font=self.f.small, fill=BG if sel else INK, anchor="w", tags="row")
            cnt = cv.create_text(LX + self.LW - 20, y, text=num, font=self.f.small,
                                 fill=BG if sel else DIM, anchor="e", tags="row")
            for it in (hit, label, cnt):
                link(cv, it, lambda n=name: self.pick(n))
        if len(names) > ROWS:
            x, t, h = LX + self.LW - 10, LY + 4, ROWS * RH - 4
            size = max(12, h * ROWS / len(names))
            y = t + (h - size) * self.top / (len(names) - ROWS)
            cv.create_rectangle(x, y, x + 6, y + size, outline="", fill=FILL, tags="row")
        self.del_btn.set(self.sel != now)

    def scroll(self, d):
        self.top += d
        self.draw()

    def pick(self, name):
        self.sel = name
        if self.mode == "rename":
            self.name.set(name)
        self.draw()

    def use(self, name):
        if name == profiles.active(self.lay):
            return
        if self.blocked():
            return
        if self.install.running():
            self.error("Close the game first, it would write its config into the wrong profile")
            return
        try:
            profiles.switch(self.lay, name)
            self.error("")
        except (OSError, RuntimeError) as e:
            self.error(f"Could not switch to {name}: {e}")
        self.sel = name
        self.draw()
        self.changed()

    # new, copy and rename share the name box

    def ask(self, mode):
        self.mode = mode
        self.cv.delete("namebox")
        self.error("")
        if not mode:
            self.entry.place_forget()
            self.cv.focus_set()
            return
        ny = self.ny
        self.cv.create_rectangle(LX, ny, LX + self.LW, ny + 22, outline=INK, fill=BG, tags="namebox")
        self.cv.create_window(LX + 8, ny + 11, window=self.entry, anchor="w", width=self.LW - 16, height=18,
                              tags="namebox")
        self.name.set(self.sel if mode == "rename" else self.sel + " copy" if mode == "copy" else "")
        self.entry.focus_set()
        self.entry.select_range(0, "end")

    def commit(self):
        mode, name = self.mode, self.name.get().strip()
        try:
            if mode == "new":
                profiles.create(self.lay, name)
            elif mode == "copy":
                profiles.create(self.lay, name, copy_of=self.sel)
            elif mode == "rename":
                profiles.rename(self.lay, self.sel, name)
        except (OSError, RuntimeError) as e:
            self.error(str(e))
            return
        self.sel = name
        self.ask(None)
        self.draw()
        self.changed()

    def delete(self):
        name = self.sel
        if name == profiles.active(self.lay):
            return

        def go():
            try:
                profiles.retire(self.lay, name)
            except (OSError, RuntimeError) as e:
                self.error(f"Could not delete {name}: {e}")
            self.draw()
            self.changed()
        Notice(self.win, self.f, f"Delete {name}? Its mods go to the old folder in C3ML.",
               title=name, choices=[("Delete", go), ("Cancel", None)])

    def close(self):
        self.win.destroy()
        self.changed(closed=True)
