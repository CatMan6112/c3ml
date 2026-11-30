import sys
import tkinter as tk
import tkinter.font as tkfont

# the hand drawn widgets. same look as the macos-unknown launcher so both feel like one thing.

INK, FILL, DIM, LINK, RED, BG = "#000000", "#0000cc", "#a0a0a0", "#0000ee", "#ff0000", "#ffffff"
HAND = "pointinghand" if sys.platform == "darwin" else "hand2"


class Fonts:
    def __init__(self):
        base = tkfont.nametofont("TkDefaultFont")
        self.small = base.copy()
        self.bold = base.copy()
        self.bold.configure(weight="bold")
        self.under = base.copy()
        self.under.configure(underline=True)
        self.tiny = base.copy()
        self.tiny.configure(size=max(9, abs(base.cget("size")) - 3))
        self.big = base.copy()
        self.big.configure(weight="bold", size=22)


class Button:
    def __init__(self, cv, fonts, x, y, w, text, cmd):
        self.cv, self.cmd, self.enabled = cv, cmd, True
        self.box = cv.create_rectangle(x, y, x + w, y + 24, outline=INK, fill=BG)
        self.txt = cv.create_text(x + w / 2, y + 12, text=text, font=fonts.bold, fill=INK)
        for item in (self.box, self.txt):
            cv.tag_bind(item, "<ButtonPress-1>", self.press)
            cv.tag_bind(item, "<ButtonRelease-1>", self.release)

    def press(self, _):
        if self.enabled:
            self.cv.itemconfig(self.box, fill=INK)
            self.cv.itemconfig(self.txt, fill=BG)

    def release(self, _):
        if not self.enabled:
            return
        self.cv.itemconfig(self.box, fill=BG)
        self.cv.itemconfig(self.txt, fill=INK)
        later(self.cv, self.cmd)

    def set(self, enabled):
        self.enabled = enabled
        c = INK if enabled else DIM
        self.cv.itemconfig(self.box, outline=c, fill=BG)
        self.cv.itemconfig(self.txt, fill=c)


def checkbox(cv, font, x, y, text, cmd, tags=()):
    box = cv.create_rectangle(x, y - 6, x + 12, y + 6, outline=INK, fill=BG, tags=tags)
    mark = cv.create_line(x + 3, y, x + 5, y + 3, x + 9, y - 3, fill=INK, width=2, tags=tags)
    label = cv.create_text(x + 18, y, text=text, font=font, fill=INK, anchor="w", tags=tags)
    for item in (box, mark, label):
        cv.tag_bind(item, "<Button-1>", lambda _e: later(cv, cmd))
    return box, mark, label


def arrow(cv, x, y, tags=()):
    # the up arrow on a mod with a newer version. the white box behind it is so the click isnt only the thin stem
    hit = cv.create_rectangle(x - 6, y - 8, x + 6, y + 8, outline="", fill=BG, tags=tags)
    up = cv.create_polygon(x - 5, y, x, y - 6, x + 5, y, x + 2, y, x + 2, y + 6, x - 2, y + 6, x - 2, y,
                           fill=FILL, outline="", tags=tags)
    return hit, up


def later(cv, cmd):
    # tk 9.0.3 on mac crashed freeing fonts when a click deleted the item or window it came from.
    # running the click right after the event keeps that cleanup out of tks hands
    cv.after_idle(cmd)


def link(cv, item, cmd):
    cv.tag_bind(item, "<Button-1>", lambda _e: later(cv, cmd))
    cv.tag_bind(item, "<Enter>", lambda _e: cv.configure(cursor=HAND))
    cv.tag_bind(item, "<Leave>", lambda _e: cv.configure(cursor=""))


def fit(text, width, font):
    if font.measure(text) <= width:
        return text
    while text and font.measure(text + "..") > width:
        text = text[:-1]
    return text + ".."


class Bar:
    BLOCK = 8

    def __init__(self, cv, font, x, y, w):
        self.cv, self.x, self.y, self.w = cv, x, y, w
        cv.create_rectangle(x, y, x + w, y + 18, outline=INK, fill=BG)
        self.blocks = []
        self.pct = cv.create_text(x + w + 6, y + 9, text="", font=font, fill=INK, anchor="w")

    def set(self, v):
        v = max(0.0, min(1.0, v))
        for b in self.blocks:
            self.cv.delete(b)
        n = int((self.w - 4) * v) // self.BLOCK
        self.blocks = [self.cv.create_rectangle(
            self.x + 3 + i * self.BLOCK, self.y + 3,
            self.x + 3 + i * self.BLOCK + self.BLOCK - 2, self.y + 15,
            outline="", fill=FILL) for i in range(n)]
        self.cv.itemconfig(self.pct, text=f"{round(v * 100)}%" if v else "")


class ProgressWindow:
    # pops up over the window while something downloads like windows does
    PW, PH = 360, 50

    def __init__(self, over, fonts, title):
        self.win = win = tk.Toplevel(over, bg=BG)
        win.title(title)
        win.resizable(False, False)
        win.transient(over)
        win.protocol("WM_DELETE_WINDOW", lambda: None)
        cv = tk.Canvas(win, width=self.PW, height=self.PH, bg=BG, highlightthickness=0, bd=0)
        cv.pack()
        self.bar = Bar(cv, fonts.small, 16, 16, self.PW - 70)
        over.update_idletasks()
        x = over.winfo_rootx() + (over.winfo_width() - self.PW) // 2
        y = over.winfo_rooty() + (over.winfo_height() - self.PH) // 2
        win.geometry(f"+{x}+{y}")

    def set(self, v):
        self.bar.set(v)

    def close(self):
        self.win.destroy()


class Notice:
    # white box with a message and OK. same build as the BepInEx reminder in the MOS:U launcher
    # choices swaps OK for your own label and callback buttons. closing the window picks none of them
    NW = 340

    def __init__(self, over, fonts, text, title="C3ML", choices=None, head=None):
        self.win = win = tk.Toplevel(over, bg=BG)
        win.title(title)
        win.resizable(False, False)
        win.transient(over)
        win.protocol("WM_DELETE_WINDOW", self.close)
        cv = tk.Canvas(win, width=self.NW, height=10, bg=BG, highlightthickness=0, bd=0)
        cv.pack()
        mid = self.NW / 2
        top = 20
        if head:
            top = cv.bbox(cv.create_text(mid, 20, text=head, font=fonts.bold, fill=INK, anchor="n"))[3] + 10
        body = cv.create_text(mid, top, text=text, font=fonts.small, fill=INK,
                              width=self.NW - 40, justify="center", anchor="n")
        by = cv.bbox(body)[3] + 20
        choices = choices or [("OK", None)]
        bw, gap = 84, 12
        x = mid - (len(choices) * bw + (len(choices) - 1) * gap) / 2
        for label, cmd in choices:
            Button(cv, fonts, x, by, bw, label, lambda c=cmd: self.close(c))
            x += bw + gap
        height = by + 24 + 18
        cv.configure(height=height)
        over.update_idletasks()
        x = over.winfo_rootx() + (over.winfo_width() - self.NW) // 2
        y = over.winfo_rooty() + max(0, (over.winfo_height() - height) // 2)
        win.geometry(f"+{x}+{y}")
        # enter only means yes when theres nothing to say yes to
        win.bind("<Return>", lambda _e: self.close(choices[0][1] if len(choices) == 1 else None))
        win.bind("<Escape>", lambda _e: self.close())
        win.grab_set()
        win.after(50, lambda: (win.lift(), win.focus_force(), cv.focus_set()))

    def close(self, then=None):
        self.win.grab_release()
        self.win.destroy()
        if then:
            then()


class KeyWindow:
    # the Nexus API key box. built like Notice with a drawn field. saved gets the key and closing gets nothing
    NW = 340
    KEYS_PAGE = "https://www.nexusmods.com/settings/api-keys"

    def __init__(self, over, fonts, saved):
        import webbrowser
        self.saved = saved
        self.win = win = tk.Toplevel(over, bg=BG)
        win.title("Nexus")
        win.resizable(False, False)
        win.transient(over)
        win.protocol("WM_DELETE_WINDOW", self.close)
        cv = tk.Canvas(win, width=self.NW, height=10, bg=BG, highlightthickness=0, bd=0)
        cv.pack()
        mid = self.NW / 2
        cv.create_text(mid, 20, text="Nexus API key", font=fonts.bold, fill=INK, anchor="n")
        fx, fy, fw = 20, 44, self.NW - 40
        cv.create_rectangle(fx, fy, fx + fw, fy + 22, outline=INK, fill=BG)
        self.key = tk.StringVar()
        entry = tk.Entry(win, textvariable=self.key, font=fonts.small, bg=BG, fg=INK, show="•",
                         insertbackground=INK, relief="flat", bd=0, highlightthickness=0)
        cv.create_window(fx + 6, fy + 11, window=entry, anchor="w", width=fw - 12, height=18)
        page = cv.create_text(mid, fy + 34, text="nexusmods.com/settings/api-keys", font=fonts.under,
                              fill=LINK, anchor="n")
        link(cv, page, lambda: webbrowser.open(self.KEYS_PAGE))
        by = fy + 64
        bw, gap = 84, 12
        Button(cv, fonts, mid - bw - gap / 2, by, bw, "Save", self.save)
        Button(cv, fonts, mid + gap / 2, by, bw, "Cancel", self.close)
        height = by + 24 + 18
        cv.configure(height=height)
        over.update_idletasks()
        x = over.winfo_rootx() + (over.winfo_width() - self.NW) // 2
        y = over.winfo_rooty() + max(0, (over.winfo_height() - height) // 2)
        win.geometry(f"+{x}+{y}")
        win.bind("<Return>", lambda _e: self.save())
        win.bind("<Escape>", lambda _e: self.close())
        win.grab_set()
        win.after(50, lambda: (win.lift(), win.focus_force(), entry.focus_set()))

    def save(self):
        key = self.key.get().strip()
        if key:
            self.close()
            self.saved(key)

    def close(self):
        self.win.grab_release()
        self.win.destroy()


class Dropdown:
    # the autocomplete list under the search box and the right click menu on a row.
    # drawn on the canvas so it matches everything else
    LINES, LH = 6, 18

    def __init__(self, cv, fonts, on_pick, right, tag="ac"):
        self.cv, self.f, self.on_pick, self.right, self.tag = cv, fonts, on_pick, right, tag
        self.items, self.at, self.top, self.pos = [], 0, 0, None

    @property
    def open(self):
        return bool(self.items)

    def show(self, x, y, items):
        if items != self.items:
            self.at = self.top = 0
        self.items, self.pos = items, (x, y)
        self.draw()

    def hide(self):
        self.items = []
        self.cv.delete(self.tag)

    def move(self, d):
        self.at = (self.at + d) % len(self.items)
        # keep the picked line on screen
        self.top = min(max(self.top, self.at - self.LINES + 1), self.at)
        self.draw()

    def scroll(self, d):
        self.top = max(0, min(self.top + d, len(self.items) - self.LINES))
        self.draw()

    def pick(self, i=None):
        item = self.items[self.at if i is None else i]
        self.hide()
        self.on_pick(item)

    def draw(self):
        cv, tag = self.cv, self.tag
        cv.delete(tag)
        if not self.items:
            return
        n = min(self.LINES, len(self.items))
        more = len(self.items) > n
        w = max(self.f.small.measure(t) for t in self.items) + 20 + (10 if more else 0)
        x, y = self.pos
        x = min(x, self.right - w)
        cv.create_rectangle(x, y, x + w, y + n * self.LH + 4, outline=INK, fill=BG, tags=tag)
        for row, i in enumerate(range(self.top, self.top + n)):
            ty = y + 2 + row * self.LH
            sel = i == self.at
            hit = cv.create_rectangle(x + 2, ty, x + w - (10 if more else 2), ty + self.LH, outline="",
                                      fill=FILL if sel else BG, tags=tag)
            t = cv.create_text(x + 8, ty + self.LH / 2, text=self.items[i], font=self.f.small,
                               fill=BG if sel else INK, anchor="w", tags=tag)
            for item in (hit, t):
                link(cv, item, lambda i=i: self.pick(i))
        if more:
            h = n * self.LH
            size = max(10, h * n / len(self.items))
            ty = y + 2 + (h - size) * self.top / (len(self.items) - n)
            cv.create_rectangle(x + w - 8, ty, x + w - 3, ty + size, outline="", fill=FILL, tags=tag)
        cv.tag_raise(tag)
