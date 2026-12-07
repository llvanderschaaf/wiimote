"""
Wiimote Hub – overzicht van verbonden Wiimotes, met geluidsbibliotheek
en event-triggers. Uiterlijk geïnspireerd op het Wii-menu: licht, blauwe
accenten, ronde 'kanaal'-tegels en tv-ruis op lege tegels (alles zelf
getekend, geen Nintendo-materiaal).

Starten:   dubbelklik 'Wiimote Hub.command'  (of: python3 wiimote_hub.py)
Koppelen:  druk op 1+2 en koppel via Bluetooth-instellingen.
Geluiden:  zet audio- of videobestanden in de map 'geluiden', of sleep ze
           in het venster. Omgezette versies komen in de verborgen map '.cache'.
Triggers:  koppel events (knoppen, schudden, sensorbar, ...) aan een geluid
           en/of trillen. Opgeslagen in 'triggers.json'.
"""
import glob
import json
import math
import os
import queue
import subprocess
import sys
import threading
import struct
import time
import tkinter as tk
import tkinter.font as tkfont
import zlib
from tkinter import filedialog

from wiimote_audio import MEDIA_EXT, Library, beep_samples, encode
from wiimote_core import EVENTS, FORMATS, MAX_PLAYERS, Manager

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
except Exception:  # noqa: BLE001 – slepen is optioneel
    TkinterDnD = None

APP_DIR = os.path.dirname(os.path.abspath(__file__))
SOUND_DIR = os.path.join(APP_DIR, "geluiden")
CACHE_DIR = os.path.join(APP_DIR, ".cache")
TRIGGER_FILE = os.path.join(APP_DIR, "triggers.json")
RUIS_DIR = os.path.join(APP_DIR, "beeldmateriaal")   # ruis_100.gif, ruis_150.gif, ...
RUIS_STEP = 2                                        # elk 2e beeld van de GIF (scheelt geheugen/CPU)
RUIS_MS = 30 * RUIS_STEP                             # GIF: 30 ms per beeld (zie snij_ruis.py)


HAND_FILE = os.path.join(RUIS_DIR, "hand.png")      # muiscursor (zie maak_hand.py)
CURSOR = ["hand2"]                                   # wordt bij het starten gezet


def pick_cursor(root):
    """Grijs Wii-handje als muis, als het plaatje er is (anders macOS-handje)."""
    if os.path.exists(HAND_FILE):
        spec = "{@" + HAND_FILE + "}"
        try:
            tk.Frame(root, cursor=spec).destroy()
            CURSOR[0] = spec
        except tk.TclError:
            pass
    root.configure(cursor=CURSOR[0])      # geldt voor alles in het venster


def ruis_scales():
    """Schalen waarvoor een kant-en-klare ruis-GIF bestaat (100 = 1.0)."""
    found = []
    for path in glob.glob(os.path.join(RUIS_DIR, "ruis_*.gif")):
        try:
            found.append(int(os.path.basename(path)[5:-4]) / 100)
        except ValueError:
            pass
    return sorted(found)

BEEP = "🔔 Piep (ingebouwd)"
EVENT_KEYS = {v: k for k, v in EVENTS.items()}
MAX_RULES = 12

# Wii-menu-achtig palet: lichtgrijs/wit met helderblauw
BG, CARD, LINE = "#eef1f4", "#ffffff", "#d5dbe1"
EDGE, PANEL, WHITE = "#c3cbd3", "#dde2e7", "#ffffff"
TEXT, DIM, ACCENT = "#4b5058", "#9aa2ab", "#29a8e0"
ACCENT_SOFT, SCREEN = "#9fdcf5", "#f4f6f8"
OK, WARN, CHIP = "#45b549", "#e5534b", "#eceff2"
PLAYER_COLORS = {1: "#29a8e0", 2: "#e5534b", 3: "#45b549", 4: "#efaa1f"}
FONT = "Helvetica"          # wordt bij het starten gekozen (zie pick_fonts)
FONT_R = "Helvetica"        # rond lettertype voor titels en klok
DAYS = ["ma", "di", "wo", "do", "vr", "za", "zo"]


def pick_fonts(root):
    """Zoek een rond, vriendelijk lettertype dat op deze Mac aanwezig is."""
    global FONT, FONT_R
    fams = set(tkfont.families(root))
    # Hiragino Maru Gothic: rond, licht lettertype dat dicht bij de Wii-letters zit
    FONT_R = next((f for f in ("Hiragino Maru Gothic ProN", "Arial Rounded MT Bold",
                               "Avenir Next") if f in fams), "Helvetica")
    FONT = FONT_R

_FONTS = {}
SCALE = [1.0]                # huidige schaal van de interface


def F(size, weight="normal"):
    """Gedeeld lettertype; alle teksten die het gebruiken schalen mee."""
    key = (size, weight)
    if key not in _FONTS:
        _FONTS[key] = tkfont.Font(family=FONT, size=max(1, round(size * SCALE[0])),
                                  weight=weight)
    return _FONTS[key]


def set_font_scale(s):
    SCALE[0] = s
    for (size, _), font in _FONTS.items():
        font.configure(size=max(1, round(size * s)))


_CAP = {}


def _cap_ratio(font):
    """Hoofdletterhoogte als deel van de lettergrootte. Exact via macOS
    (AppKit) als dat er is, anders een gangbare schatting."""
    fam, weight = font.actual("family"), font.actual("weight")
    if (fam, weight) not in _CAP:
        ratio = 0.72
        try:
            from AppKit import NSFontManager
            nsf = NSFontManager.sharedFontManager().fontWithFamily_traits_weight_size_(
                fam, 2 if weight == "bold" else 0, 5, 100.0)
            if nsf is not None and nsf.capHeight() > 0:
                ratio = nsf.capHeight() / 100.0
        except Exception:  # noqa: BLE001 – geen AppKit: schatting is goed genoeg
            pass
        _CAP[(fam, weight)] = ratio
    return _CAP[(fam, weight)]


def text_dy(font):
    """Verschuiving (px) om tekst optisch te centreren met anchor="center".

    Tk centreert het hele regelvak (ascent + descent). Bij dit lettertype zit
    er boven de letters veel lege ruimte, dus zakt de tekst. Wij centreren op
    het midden van de hoofdletters: dy = (descent - ascent + caphoogte) / 2."""
    asc, desc = font.metrics("ascent"), font.metrics("descent")
    cap = _cap_ratio(font) * abs(font.actual("size"))
    return (desc - asc + cap) / 2


def base_dy(font):
    """text_dy voor items die op basismaat getekend en daarna geschaald worden."""
    return text_dy(font) / SCALE[0]


def scale_canvas(c, s):
    """Schaal alles op een canvas (posities én lijndiktes) met factor s."""
    if s == 1:
        return
    c.scale("all", 0, 0, s, s)
    for item in c.find_all():
        if c.type(item) in ("text", "image"):
            continue
        try:
            w = float(c.itemcget(item, "width"))
        except (tk.TclError, ValueError):
            continue
        if w > 0:
            c.itemconfig(item, width=w * s)

# ------------------------------------------------------------------ triggers


class Triggers:
    """Koppelingen event -> geluid/trillen, bewaard in triggers.json."""

    def __init__(self, path):
        self.path = path
        self.enabled = True
        self.rules = [{"event": "btn:⌂", "sound": BEEP, "rumble": True},
                      {"event": "connect", "sound": BEEP, "rumble": True}]
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            self.enabled = bool(data.get("enabled", True))
            self.rules = [r for r in data.get("rules", []) if r.get("event") in EVENTS]
        except (OSError, ValueError):
            self.save()

    def save(self):
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump({"enabled": self.enabled, "rules": self.rules}, f,
                          ensure_ascii=False, indent=2)
        except OSError:
            pass

    def for_event(self, key):
        return [r for r in self.rules if r["event"] == key] if self.enabled else []

# ---------------------------------------------------------------- GUI-helpers


def _arc(cx, cy, r, a0, steps=8):
    """Punten op een kwartcirkel vanaf hoek a0 (graden, y naar beneden)."""
    pts = []
    for i in range(steps + 1):
        a = math.radians(a0 + 90 * i / steps)
        pts += [cx + r * math.cos(a), cy + r * math.sin(a)]
    return pts


def rr_points(x1, y1, x2, y2, r):
    r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    return (_arc(x2 - r, y1 + r, r, -90) + _arc(x2 - r, y2 - r, r, 0)
            + _arc(x1 + r, y2 - r, r, 90) + _arc(x1 + r, y1 + r, r, 180))


def round_rect(c, x1, y1, x2, y2, r=8, **kw):
    return c.create_polygon(rr_points(x1, y1, x2, y2, r), **kw)


def now_quiet(card):
    """Tegel helemaal onder de ruis (geen burst): inhoud hoeft niet bij."""
    return time.time() >= card._burst_until


def _mix(a, b, t):
    """Kleur tussen a en b (t = 0..1)."""
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{int(x + (y - x) * t):02x}" for x, y in zip(ca, cb))


def _png(w, h, rgba):
    """Minimale PNG (RGBA) maken, zodat Tk doorzichtige hoeken kan tonen."""
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    stride = w * 4
    raw = b"".join(b"\x00" + rgba[y * stride:(y + 1) * stride] for y in range(h))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b""))


def _round_alpha(w, h, r, inset=1.5):
    """Alfakanaal van een afgeronde rechthoek: buiten de hoeken doorzichtig."""
    rows = []
    for y in range(h):
        dy = max(r - y - 0.5, y + 0.5 - (h - r), 0)
        dx = r - math.sqrt(max(0.0, r * r - dy * dy)) if dy else 0
        cut = min(w // 2, math.ceil(dx + (inset if dy else 0)))
        rows.append(b"\x00" * cut + b"\xff" * (w - 2 * cut) + b"\x00" * cut)
    return b"".join(rows)


def make_static(w, h, frames=10, r=0):
    """Ruis zoals een leeg Wii-kanaal: licht, zacht grijs, laag contrast,
    fijne korrel die iets in de breedte is uitgerekt, met lichte scanlijnen
    en af en toe een vage horizontale streep. De hoeken (straal r) zijn
    doorzichtig, zodat de ruis precies in de ronde tegel past."""
    w, h = max(2, w), max(1, h)
    lw = w // 2                                 # korrel: 2 px breed, 1 px hoog
    w = lw * 2

    def table(lo, hi):
        return bytes(lo + (hi - lo) * i // 255 for i in range(256))
    rows_t = [table(203, 240), table(196, 232)]        # om en om: scanlijnen
    streak = table(214, 248)
    alpha = _round_alpha(w, h, r)
    images = []
    for _ in range(frames):
        raw = os.urandom(lw * h)
        marks = os.urandom(h)
        rows = []
        for y in range(h):
            t = streak if marks[y] < 6 else rows_t[y % 2]
            rows.append(raw[y * lw:(y + 1) * lw].translate(t))
        half = b"".join(rows)
        v = bytearray(w * h)
        v[0::2], v[1::2] = half, half               # elke korrel 2 px breed
        px = bytearray(w * h * 4)
        px[0::4], px[1::4], px[2::4], px[3::4] = v, v, v, alpha
        images.append(tk.PhotoImage(data=_png(w, h, bytes(px)), format="png"))
    return images


SEGMENTS = {"0": "abcdef", "1": "bc", "2": "abged", "3": "abgcd", "4": "fgbc",
            "5": "afgcd", "6": "afgedc", "7": "abc", "8": "abcdefg",
            "9": "abcdfg", " ": ""}


def _segment(x1, y1, x2, y2, t):
    """Langwerpige zeshoek (één streepje van een segmentcijfer)."""
    h = t / 2
    if y1 == y2:
        return [x1, y1, x1 + h, y1 - h, x2 - h, y1 - h, x2, y1, x2 - h, y1 + h, x1 + h, y1 + h]
    return [x1, y1, x1 + h, y1 + h, x1 + h, y2 - h, x1, y2, x1 - h, y2 - h, x1 - h, y1 + h]


class SegmentDigit:
    """Dun, hol segmentcijfer zoals de klok in het Wii-menu."""

    def __init__(self, c, x, y, w=20, h=38, t=5, color="#9B9B9B"):
        g, m = 2, y + h / 2
        coords = {"a": (x + g, y, x + w - g, y), "g": (x + g, m, x + w - g, m),
                  "d": (x + g, y + h, x + w - g, y + h),
                  "f": (x, y + g, x, m - g), "b": (x + w, y + g, x + w, m - g),
                  "e": (x, m + g, x, y + h - g), "c": (x + w, m + g, x + w, y + h - g)}
        self.c = c
        self.items = {k: c.create_polygon(_segment(*v, t), fill="#9B9B9B",
                                          outline=color, width=1.4)
                      for k, v in coords.items()}

    def set(self, ch):
        on = SEGMENTS.get(ch, "")
        for k, item in self.items.items():
            self.c.itemconfig(item, state="normal" if k in on else "hidden")


class FlatButton(tk.Canvas):
    """Wii-achtige pilknop: wit met grijze rand, blauwe gloed bij hover."""
    all = []

    @classmethod
    def redraw_all(cls):
        cls.all = [b for b in cls.all if b.winfo_exists()]
        for b in cls.all:
            b._draw()

    def __init__(self, parent, text, command, bg=WHITE, fg=TEXT, size=12, **kw):
        super().__init__(parent, bg=parent.cget("bg"), highlightthickness=0,
                         bd=0, cursor=CURSOR[0], **kw)
        self._text, self._padx, self._size = text, 12, size
        FlatButton.all.append(self)
        self.base, self.fg, self._hover = bg, fg, False
        self.bind("<Button-1>", lambda e: command())
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self._draw()

    def _set_hover(self, on):
        self._hover = on
        self._draw()

    def _draw(self):
        f = F(self._size, "bold")
        h = f.metrics("linespace") + 10
        w = max(h, f.measure(self._text) + 2 * self._padx * SCALE[0])
        tk.Canvas.configure(self, width=w + 4, height=h + 4)
        self.delete("all")
        plain = self.base in (WHITE, CARD, CHIP, BG)
        outline = ACCENT if self._hover else (EDGE if plain else self.base)
        round_rect(self, 2, 2, w + 2, h + 2, h / 2, fill=self.base,
                   outline=outline, width=2 if self._hover else 1.5)
        self.create_text(w / 2 + 2, h / 2 + 2 + text_dy(f), text=self._text,
                         fill=self.fg, font=f, anchor="center")

    def config(self, cnf=None, **kw):
        changed = False
        for key, attr in (("text", "_text"), ("padx", "_padx")):
            if key in kw:
                setattr(self, attr, kw.pop(key))
                changed = True
        if cnf or kw:
            tk.Canvas.configure(self, cnf, **kw)
        if changed:
            self._draw()

    configure = config

    def set_bg(self, bg, fg=TEXT):
        self.base, self.fg = bg, fg
        self._draw()


class Chip:
    """Klikbaar pilknopje op een canvas."""

    def __init__(self, c, x1, y1, x2, y2, text, command):
        self.c = c
        self.bg = round_rect(c, x1, y1, x2, y2, (y2 - y1) / 2, outline=EDGE)
        f = F(11, "bold")
        self.tx = c.create_text((x1 + x2) / 2, (y1 + y2) / 2 + base_dy(f), text=text,
                                font=f)
        for item in (self.bg, self.tx):
            c.tag_bind(item, "<Button-1>", lambda e: command())
            c.tag_bind(item, "<Enter>", lambda e: c.itemconfig(self.bg, outline=ACCENT, width=2))
            c.tag_bind(item, "<Leave>", lambda e: c.itemconfig(self.bg, outline=EDGE, width=1))

    def show(self, visible, active=False, color=WARN):
        key = (visible, active, color)
        if key == getattr(self, "_shown", None):
            return
        self._shown = key
        state = "normal" if visible else "hidden"
        self.c.itemconfig(self.bg, state=state, fill=color if active else WHITE)
        self.c.itemconfig(self.tx, state=state, fill=WHITE if active else TEXT)

# --------------------------------------------------------------------- kaart


class Card:
    """Eén speler als ronde 'kanaal'-tegel. Leeg = tv-ruis."""
    W, H = 260, 565
    T = (5, 5, W - 5, H - 5)       # tegelrand
    R = 26                         # hoekstraal
    CHIPS = {"↑": (55, 128), "←": (30, 153), "→": (80, 153), "↓": (55, 178),
             "A": (145, 128), "B": (190, 128), "−": (125, 163), "⌂": (167, 163),
             "+": (209, 163), "1": (145, 198), "2": (190, 198)}

    def __init__(self, parent, player, app, s=1.0):
        self.player, self.app, self.s = player, app, s
        self.color = PLAYER_COLORS[player]
        c = self.c = tk.Canvas(parent, width=self.W, height=self.H, bg=BG,
                               highlightthickness=0)
        x1, y1, x2, y2 = self.T
        round_rect(c, *self.T, self.R, fill=CARD, outline="")
        c.create_text(22, 30, text=f"Speler {player}", anchor="w",
                      fill=TEXT, font=F(18))
        self.status = c.create_text(22, 54, anchor="w", font=F(11))
        # spelerlampjes zoals op de Wiimote (blauw)
        self.leds = [round_rect(c, 160 + i * 20, 24, 174 + i * 20, 34, 3,
                                outline="") for i in range(4)]

        # batterij
        c.create_rectangle(22, 74, 72, 94, outline=DIM, width=2)
        c.create_rectangle(72, 79, 76, 89, fill=DIM, outline="")
        self.bat_fill = c.create_rectangle(25, 77, 25, 91, outline="")
        self.bat_text = c.create_text(86, 84, anchor="w", font=F(12))

        # knoppen
        self.chips = {}
        for name, (x, y) in self.CHIPS.items():
            r = round_rect(c, x - 14, y - 14, x + 14, y + 14, 14, outline=EDGE)
            f = F(12, "bold")
            t = c.create_text(x, y + base_dy(f), text=name, font=f)
            self.chips[name] = (r, t)

        # beweging
        self.bars = []
        for i, axis in enumerate("XYZ"):
            y = 238 + i * 20
            c.create_text(22, y, text=axis, anchor="w", fill=DIM, font=F(10, "bold"))
            round_rect(c, 36, y - 5, 240, y + 5, 5, fill=CHIP, outline="")
            c.create_line(138, y - 7, 138, y + 7, fill=EDGE)
            self.bars.append((c.create_rectangle(138, y - 5, 138, y + 5,
                                                 outline=""), y))

        # IR-camera
        c.create_text(22, 302, text="IR-camera (sensorbar)", anchor="w",
                      fill=DIM, font=F(10, "bold"))
        self.ir_box = (20, 314, 240, 479)
        round_rect(c, *self.ir_box, 12, fill=SCREEN, outline=LINE)
        self.dots = [c.create_oval(0, 0, 0, 0, state="hidden", outline="")
                     for _ in range(4)]

        self.ext = c.create_text(22, 497, anchor="w", font=F(10))

        # acties
        self.rumble_chip = Chip(c, 20, 515, 88, 545, "Trillen", self.toggle_rumble)
        self.beep_chip = Chip(c, 96, 515, 164, 545, "Piep", self.beep)
        self.play_chip = Chip(c, 172, 515, 240, 545, "▶ Speel", self.play)

        # --- ruislaag (boven alles, onder de rand)
        frames = app.static
        self.noise = c.create_image(x1, y1, anchor="nw", image=frames[0],
                                    tags="noise")
        cx, cy = self.W / 2, self.H / 2
        c.create_text(cx, cy - 12, text=f"Speler {player}", fill="#8f979f",
                      font=F(17), tags="pill")
        c.create_text(cx, cy + 14, text="druk op 1 + 2", fill="#a7aeb5",
                      font=F(11), tags="pill")
        # rand en blauwe hover-gloed
        round_rect(c, *self.T, self.R, fill="", outline="#c9ced3", width=3,
                   tags="frame")
        round_rect(c, self.T[0] + 2, self.T[1] + 2, self.T[2] - 2, self.T[3] - 2,
                   self.R - 2, fill="", outline=WHITE, width=1, tags="frame")
        self.glow = round_rect(c, *self.T, self.R, fill="", outline=ACCENT,
                               width=4, state="hidden")
        self._hover = False
        c.bind("<Enter>", lambda e: self._set_hover(True))
        c.bind("<Leave>", lambda e: self._set_hover(False))

        self._was_on = False
        # bij het opstarten: even ruis op alle tegels, na elkaar
        self._burst_until = time.time() + 0.7 + 0.15 * player
        self._frame = -1
        self._layer = None
        self._cache = {}
        scale_canvas(c, s)
        c.config(width=round(self.W * s), height=round(self.H * s))
        # ruis precies op hele pixels, met ronde hoekstukjes eroverheen
        nx = ny = round(self.T[0] * s)
        c.coords(self.noise, nx, ny)
        nw, nh = round((self.T[2] - self.T[0]) * s), round((self.T[3] - self.T[1]) * s)
        corners = app.corner_images(s)
        k = corners[0].width()
        for img, (x, y) in zip(corners, ((nx, ny), (nx + nw - k, ny),
                                         (nx, ny + nh - k), (nx + nw - k, ny + nh - k))):
            c.create_image(x, y, anchor="nw", image=img, tags="corner")
        c.tag_raise("frame")
        c.tag_raise(self.glow)

    def _cfg(self, item, **kw):
        """itemconfig, maar alleen als er echt iets verandert (scheelt CPU)."""
        key = (item, tuple(sorted(kw.items())))
        if self._cache.get(item) != key:
            self._cache[item] = key
            self.c.itemconfig(item, **kw)

    def _xy(self, item, *xy):
        key = ("xy", item)
        xy = tuple(round(v * self.s, 1) for v in xy)
        if self._cache.get(key) != xy:
            self._cache[key] = xy
            self.c.coords(item, *xy)

    def _set_hover(self, on):
        self._hover = on
        self._layer = None                   # hint opnieuw tonen/verbergen
        self.c.itemconfig(self.glow, state="normal" if on else "hidden")

    def remote(self):
        w = self.app.manager.remotes.get(self.player)
        return w if w and w.alive else None

    def toggle_rumble(self):
        w = self.remote()
        if w:
            w.set_rumble(not w.rumble)

    def beep(self):
        w = self.remote()
        if w:
            w.play(self.app.beep_data(), self.app.cur_fmt, self.app.cur_vol)

    def play(self):
        w = self.remote()
        if not w:
            return
        if w.playing:
            w.stop_sound()
        else:
            self.app.play_selected([w])

    def _animate(self, on):
        """Ruis tonen bij een lege tegel en kort bij (ont)koppelen."""
        c, now = self.c, time.time()
        if on != self._was_on:
            self._was_on = on
            self._burst_until = max(self._burst_until, now + 0.45)
        burst = now < self._burst_until
        show = burst or not on
        layer = (show, show and not burst and self._hover)
        if layer != self._layer:             # alleen bij verandering
            self._layer = layer
            c.itemconfig("noise", state="normal" if layer[0] else "hidden")
            c.itemconfig("pill", state="normal" if layer[1] else "hidden")
        if show:
            frames = self.app.static
            i = (int(now * 1000 / RUIS_MS) + self.player * 9) % len(frames)
            if i != self._frame:
                self._frame = i
                c.itemconfig(self.noise, image=frames[i])
        if self._hover:                      # zachte pulserende gloed
            t = (math.sin(now * 4) + 1) / 2
            c.itemconfig(self.glow, outline=_mix(ACCENT, ACCENT_SOFT, t))

    def update(self, w):
        c, on = self.c, w is not None and w.alive
        self._animate(on)
        if not on and self._layer and self._layer[0] and now_quiet(self):
            return                           # tegel zit onder de ruis: niets te tekenen
        status, color = ("● Verbonden", OK) if on else ("○ Wacht op verbinding…", DIM)
        if on and w.last_event and time.time() - w.last_event[1] < 1.5:
            status += f"   ⚡ {EVENTS.get(w.last_event[0], '')}"
        self._cfg(self.status, text=status, fill=color)
        for i, led in enumerate(self.leds):
            self._cfg(led, fill=ACCENT if on and i == self.player - 1 else CHIP)

        if on and w.battery is not None:
            col = WARN if w.battery_low or w.battery < 20 else OK
            self._xy(self.bat_fill, 25, 77, 25 + 44 * w.battery / 100, 91)
            self._cfg(self.bat_fill, fill=col)
            self._cfg(self.bat_text, text=f"{w.battery}%", fill=TEXT)
        else:
            self._xy(self.bat_fill, 25, 77, 25, 91)
            self._cfg(self.bat_text, text="–", fill=DIM)

        pressed = w.buttons if on else set()
        for name, (r, t) in self.chips.items():
            hit = name in pressed
            self._cfg(r, fill=self.color if hit else WHITE,
                         outline=self.color if hit else EDGE)
            self._cfg(t, fill=WHITE if hit else (TEXT if on else DIM))

        for (bar, y), v in zip(self.bars, w.accel if on else (512,) * 3):
            dx = max(-100, min(100, (v - 512) / 512 * 100 * 3))
            self._xy(bar, min(138, 138 + dx), y - 5, max(138, 138 + dx), y + 5)
            self._cfg(bar, fill=self.color)

        x1, y1, x2, y2 = self.ir_box
        pts = w.ir if on else []
        for i, dot in enumerate(self.dots):
            if i < len(pts):
                px = x1 + (1023 - pts[i][0]) / 1023 * (x2 - x1)
                py = y1 + pts[i][1] / 767 * (y2 - y1)
                self._xy(dot, px - 6, py - 6, px + 6, py + 6)
                self._cfg(dot, state="normal", fill=self.color)
            else:
                self._cfg(dot, state="hidden")

        self._cfg(self.ext, text=("Extensie: aangesloten" if w.extension
                                     else "Extensie: geen") if on else "",
                     fill=DIM)
        self.rumble_chip.show(on, on and w.rumble, WARN)
        self.beep_chip.show(on)
        playing = on and w.playing
        self.play_chip.show(on, playing, self.color)
        self._cfg(self.play_chip.tx, text="■ Stop" if playing else "▶ Speel")

# ------------------------------------------------------------- onderbalk


class BottomBar:
    """Grijze onderbalk met klok in het midden en twee ronde knoppen."""
    H = 120

    def __init__(self, parent, app):
        self.app = app
        self.new_version = False
        self.hover = None
        self._clock = None
        self.s = 1.0
        self.c = tk.Canvas(parent, height=self.H, bg=BG, highlightthickness=0)
        self.c.bind("<Configure>", lambda e: self.draw(e.width))

    def set_scale(self, s):
        self.s = s
        self.c.config(height=round(self.H * s))
        self.draw(self.c.winfo_width())

    def draw(self, width):
        c, H, s = self.c, self.H, self.s
        w = width / s                        # tekenen op basismaat, daarna schalen
        c.delete("all")
        top = [0, 34, 150, 34, 215, 34, 265, 66, 330, 66,
               w - 330, 66, w - 265, 66, w - 215, 34, w - 150, 34, w, 34]
        c.create_polygon([0, H, 0, H] + top + [w, H, w, H], smooth=True,
                         fill=PANEL, outline="")
        c.create_line(top, smooth=True, fill=ACCENT_SOFT, width=3)
        c.create_line([x + (0 if i % 2 == 0 else 3) for i, x in enumerate(top)],
                      smooth=True, fill=WHITE, width=1)
        dx = w / 2 - 58
        self.digits = [SegmentDigit(c, dx + x, 8) for x in (0, 28, 68, 96)]
        self.colon = [c.create_oval(w / 2 - 3, y, w / 2 + 3, y + 6,
                                    fill="#9B9B9B", outline="#9B9B9B")
                      for y in (17, 33)]
        self.time_id = True
        self.date_id = c.create_text(w / 2, 92, font=F(17), fill="#6d747c")
        self._clock = None
        self._button("restart", 82, "↻", self.app.restart)
        self._button("stop", w - 82, "■", self.app.stop_all)
        self.label_l = c.create_text(132, 96, anchor="w", font=F(11, "bold"))
        c.create_text(w - 132, 96, anchor="e", text="Stop alles",
                      fill=DIM, font=F(11, "bold"))
        scale_canvas(c, s)
        self.paint()
        self.tick()

    def _button(self, tag, x, icon, command):
        c, y, r = self.c, 70, 38
        c.create_oval(x - r - 4, y - r - 4, x + r + 4, y + r + 4, fill="#e9edf0",
                      outline="#cfd5da", width=1, tags=(tag,))
        c.create_oval(x - r, y - r, x + r, y + r, fill=WHITE, outline=ACCENT_SOFT,
                      width=3, tags=(tag, tag + "_ring"))
        c.create_text(x, y + base_dy(F(26)), text=icon, font=F(26),
                      tags=(tag, tag + "_icon"))
        c.tag_bind(tag, "<Button-1>", lambda e: command())
        c.tag_bind(tag, "<Enter>", lambda e: self._set_hover(tag))
        c.tag_bind(tag, "<Leave>", lambda e: self._set_hover(None))

    def _set_hover(self, tag):
        self.hover = tag
        self.paint()

    def set_new_version(self, on=True):
        if on != self.new_version:
            self.new_version = on
            self.paint()

    def paint(self):
        c = self.c
        for tag in ("restart", "stop"):
            lit = tag == "restart" and self.new_version
            c.itemconfig(tag + "_ring", fill=ACCENT if lit else WHITE,
                         outline=ACCENT if self.hover == tag else ACCENT_SOFT,
                         width=4 if self.hover == tag else 3)
            c.itemconfig(tag + "_icon", fill=WHITE if lit else "#8f979f")
        if hasattr(self, "label_l"):
            c.itemconfig(self.label_l, text="Nieuwe versie – herstart"
                         if self.new_version else "Herstart  (⌘R)",
                         fill=ACCENT if self.new_version else DIM)

    def tick(self):
        if not hasattr(self, "time_id"):
            return
        now = time.localtime()
        blink = now.tm_sec % 2 == 0                        # knipperende dubbele punt
        clock = (f"{now.tm_hour:2d}{now.tm_min:02d}", blink,
                 f"{DAYS[now.tm_wday].capitalize()} {now.tm_mday}/{now.tm_mon}")
        if clock != self._clock:
            self._clock = clock
            for digit, ch in zip(self.digits, clock[0]):
                digit.set(ch)
            for dot in self.colon:
                self.c.itemconfig(dot, state="normal" if blink else "hidden")
            self.c.itemconfig(self.date_id, text=clock[2])

# ----------------------------------------------------------------- zijpaneel


class Sidebar:
    W, H = 330, Card.H

    def __init__(self, parent, app):
        self.app = app
        f = self.frame = tk.Frame(parent, bg=CARD, width=self.W, height=self.H,
                                  highlightthickness=3, highlightbackground=EDGE,
                                  highlightcolor=EDGE)
        f.pack_propagate(False)
        tabs = tk.Frame(f, bg=CARD)
        tabs.pack(fill="x", padx=16, pady=(14, 8))
        self.tab_labels = {}
        for name in ("Geluiden", "Triggers"):
            lab = tk.Label(tabs, text=name, bg=CARD, font=F(16),
                           cursor=CURSOR[0])
            lab.pack(side="left", padx=(0, 16))
            lab.bind("<Button-1>", lambda e, n=name: self.show(n))
            self.tab_labels[name] = lab
        self.pages = {"Geluiden": self._sounds_page(f),
                      "Triggers": self._triggers_page(f)}
        self.names, self._lines = [], None
        self.show("Geluiden")

    def resize(self, s, extra=0):
        width = round(self.W * s + extra)
        self.frame.config(width=width, height=round(self.H * s))
        self.msg.config(wraplength=width - 40)

    def show(self, name):
        for n, page in self.pages.items():
            page.pack_forget()
            self.tab_labels[n].config(fg=ACCENT if n == name else DIM)
        self.pages[name].pack(fill="both", expand=True, padx=16, pady=(0, 14))

    # -- geluiden
    def _sounds_page(self, parent):
        page = tk.Frame(parent, bg=CARD)
        # onderkant eerst inpakken, zodat de lijst de rest van de ruimte krijgt
        self.msg = tk.Label(page, text="Dubbelklik = afspelen op alle Wiimotes",
                            bg=CARD, fg=DIM, font=F(11), anchor="w",
                            justify="left", wraplength=self.W - 40, height=2)
        self.msg.pack(side="bottom", fill="x", pady=(2, 0))
        hint = ("⇣ Sleep audio of video in dit venster" if self.app.dnd
                else "Slepen: installeer tkinterdnd2")
        tk.Label(page, text=hint, bg=CARD, fg=DIM, font=F(11),
                 anchor="w").pack(side="bottom", fill="x", pady=(4, 0))
        row = tk.Frame(page, bg=CARD)
        row.pack(side="bottom", fill="x", pady=(10, 0))
        FlatButton(row, "+ Toevoegen…", self.app.add_dialog).pack(side="left")
        FlatButton(row, "Map openen", self.app.open_folder).pack(side="left", padx=6)

        self.lb = tk.Listbox(page, bg=SCREEN, fg=TEXT, font=F(12),
                             selectbackground=ACCENT, selectforeground=WHITE,
                             highlightthickness=1, highlightbackground=LINE,
                             highlightcolor=ACCENT, borderwidth=0,
                             activestyle="none", exportselection=False, height=10)
        self.lb.pack(fill="both", expand=True)
        self.lb.bind("<Double-Button-1>",
                     lambda e: self.app.play_selected(self.app.manager.connected()))
        self.lb.bind("<<ListboxSelect>>", lambda e: self._show_item_info())
        return page

    def message(self, text, color=DIM):
        self.msg.config(text=text, fg=color)

    def selected(self):
        sel = self.lb.curselection()
        return self.names[sel[0]] if sel and sel[0] < len(self.names) else None

    def _show_item_info(self):
        name = self.selected()
        item = self.app.library.items.get(name, {}) if name else {}
        if item.get("status") == "error":
            self.message(f"Kan {name} niet omzetten: {item.get('error', '')}"[:160], WARN)
        elif name:
            self.message("Dubbelklik = afspelen op alle Wiimotes")

    def update_library(self):
        lib = self.app.library
        names = list(lib.names)
        lines = []
        for n in names:
            it = lib.items.get(n, {})
            icon = {"ok": "✓", "busy": "⋯", "error": "!"}.get(it.get("status"), "·")
            secs = it.get("secs")
            lines.append(f" {icon}  {n}" + (f"   {secs:.1f}s" if secs else ""))
        if lines == self._lines:
            return
        keep = self.selected()
        self.lb.delete(0, "end")
        for i, line in enumerate(lines):
            self.lb.insert("end", line)
            if lib.items.get(names[i], {}).get("status") == "error":
                self.lb.itemconfig(i, fg=WARN)
        self.names, self._lines = names, lines
        if keep in names:
            i = names.index(keep)
            self.lb.selection_set(i)
            self.lb.see(i)
        if not names:
            self.message("De map 'geluiden' is nog leeg: voeg iets toe!")

    # -- triggers
    def _triggers_page(self, parent):
        page = tk.Frame(parent, bg=CARD)
        top = tk.Frame(page, bg=CARD)
        top.pack(fill="x", pady=(0, 8))
        self.toggle = FlatButton(top, "", self._toggle_triggers)
        self.toggle.pack(side="left")
        self.add_btn = FlatButton(top, "+ Regel", self._add_rule)
        self.add_btn.pack(side="right")
        self._paint_toggle()

        tk.Label(page, text="〰 = ook trillen. Het geluid speelt op de Wiimote\n"
                            "die het event geeft, met formaat/volume van bovenin.",
                 bg=CARD, fg=DIM, font=F(10), justify="left",
                 anchor="w").pack(side="bottom", fill="x", pady=(6, 0))
        self.rules_frame = tk.Frame(page, bg=CARD)
        self.rules_frame.pack(fill="both", expand=True)
        return page

    def _paint_toggle(self):
        on = self.app.triggers.enabled
        self.toggle.config(text="● Triggers aan" if on else "○ Triggers uit")
        self.toggle.set_bg(ACCENT if on else WHITE, WHITE if on else TEXT)

    def _toggle_triggers(self):
        t = self.app.triggers
        t.enabled = not t.enabled
        t.save()
        self._paint_toggle()

    def _add_rule(self):
        t = self.app.triggers
        if len(t.rules) >= MAX_RULES:
            return
        t.rules.append({"event": "btn:A", "sound": BEEP, "rumble": False})
        t.save()
        self.rebuild_rules()

    def _set(self, rule, key, value):
        rule[key] = value
        self.app.triggers.save()

    def _delete(self, rule):
        self.app.triggers.rules.remove(rule)
        self.app.triggers.save()
        self.rebuild_rules()

    def _toggle_rumble(self, rule, btn):
        rule["rumble"] = not rule.get("rumble")
        self.app.triggers.save()
        btn.set_bg(WARN if rule["rumble"] else WHITE, WHITE if rule["rumble"] else DIM)

    def rebuild_rules(self):
        for child in self.rules_frame.winfo_children():
            child.destroy()
        sounds = [BEEP] + list(self.app.library.names)
        rules = self.app.triggers.rules
        if not rules:
            tk.Label(self.rules_frame, text="Nog geen regels. Klik op ‘+ Regel’.",
                     bg=CARD, fg=DIM, font=F(11)).pack(anchor="w")
        for rule in rules:
            row = tk.Frame(self.rules_frame, bg=CARD)
            row.pack(fill="x", pady=2)
            ev = tk.StringVar(value=EVENTS[rule["event"]])
            om = tk.OptionMenu(row, ev, *EVENTS.values(),
                               command=lambda v, r=rule: self._set(r, "event", EVENT_KEYS[v]))
            om.config(width=11, bg=CARD, highlightthickness=0, font=F(11))
            om.pack(side="left")
            snd = rule.get("sound", BEEP)
            sv = tk.StringVar(value=snd if snd in sounds else f"⚠ {snd}")
            om2 = tk.OptionMenu(row, sv, *sounds,
                                command=lambda v, r=rule: self._set(r, "sound", v))
            om2.config(width=11, bg=CARD, highlightthickness=0, font=F(11))
            om2.pack(side="left", padx=2)
            x = FlatButton(row, "✕", lambda r=rule: self._delete(r), fg=DIM, size=10)
            x.config(padx=4)
            x.pack(side="right")
            tril = FlatButton(row, "〰", lambda: None, size=10)
            tril.config(padx=5)
            tril.bind("<Button-1>", lambda e, r=rule, b=tril: self._toggle_rumble(r, b))
            tril.set_bg(WARN if rule.get("rumble") else WHITE,
                        WHITE if rule.get("rumble") else DIM)
            tril.pack(side="right", padx=2)
        self.add_btn.set_bg(WHITE, DIM if len(rules) >= MAX_RULES else TEXT)

# ------------------------------------------------------------------------ app


class App:
    def __init__(self):
        self.dnd = False
        self.root = None
        if TkinterDnD:
            try:
                self.root = TkinterDnD.Tk()
                self.dnd = True
            except Exception:  # noqa: BLE001
                self.root = None
        if self.root is None:
            self.root = tk.Tk()
        print(f"· venster gestart (slepen {'aan' if self.dnd else 'uit'})", flush=True)
        pick_fonts(self.root)
        pick_cursor(self.root)
        self.root.title("Wiimote Hub")
        self.root.configure(bg=BG)
        self.s = 1.0
        self._fade(0.0)                      # zacht infaden bij het starten
        tx1, ty1, tx2, ty2 = Card.T
        self._static_job = None
        self._corners = {}
        self.static_scales = ruis_scales()
        self.load_static(1.0)

        self.cur_fmt = "ADPCM 3 kHz"
        self.cur_vol = 0.8
        self._beeps = {}
        self._msgs = queue.Queue()            # berichten uit andere threads
        self._lib_dirty = True
        self.library = Library(SOUND_DIR, CACHE_DIR, self.cur_fmt,
                               on_change=self._library_changed)
        self.triggers = Triggers(TRIGGER_FILE)

        # kop
        head = tk.Frame(self.root, bg=BG)
        head.pack(fill="x", padx=24, pady=(20, 4))
        tk.Label(head, text="Wiimote Hub", bg=BG, fg=TEXT,
                 font=F(26)).pack(side="left")
        self.fs_btn = FlatButton(head, "⛶ Volledig scherm", self.toggle_fullscreen,
                                 size=11)
        self.fs_btn.pack(side="right", padx=(12, 0))
        self.info = tk.Label(head, bg=BG, fg=DIM, font=F(12))
        self.info.pack(side="right", padx=4)
        self._code_sig = self._code_signature()
        self.root.bind_all("<Command-r>", lambda e: self.restart())
        self.root.bind_all("<Control-r>", lambda e: self.restart())
        for key in ("<Command-f>", "<F11>", "<Control-Command-f>"):
            self.root.bind_all(key, lambda e: self.toggle_fullscreen())
        self.root.bind_all("<Escape>", lambda e: self.toggle_fullscreen(False))

        # balk: formaat, volume, afspelen
        bar = tk.Frame(self.root, bg=BG)
        bar.pack(fill="x", padx=24, pady=(4, 12))
        tk.Label(bar, text="Formaat", bg=BG, fg=DIM,
                 font=F(11, "bold")).pack(side="left")
        self.fmt_var = tk.StringVar(value=self.cur_fmt)
        opt = tk.OptionMenu(bar, self.fmt_var, *FORMATS, command=self._format_changed)
        opt.configure(bg=BG, highlightthickness=0)
        opt.pack(side="left", padx=(4, 0))
        tk.Label(bar, text="Volume", bg=BG, fg=DIM,
                 font=F(11, "bold")).pack(side="left", padx=(18, 4))
        vol = tk.Scale(bar, from_=0, to=100, orient="horizontal", length=140,
                       bg=BG, fg=TEXT, troughcolor=ACCENT_SOFT, highlightthickness=0,
                       activebackground=ACCENT, sliderrelief="flat", bd=0,
                       showvalue=False,
                       command=lambda v: setattr(self, "cur_vol", float(v) / 100))
        vol.set(int(self.cur_vol * 100))
        vol.pack(side="left")
        FlatButton(bar, "▶ Speel op alle", lambda: self.play_selected(
            self.manager.connected()), bg=ACCENT, fg=WHITE).pack(side="right")

        # onderbalk met klok (eerst inpakken, zodat hij nooit wegvalt)
        self.bottom = BottomBar(self.root, self)
        self.bottom.c.pack(fill="x", side="bottom")

        # kaarten + zijpaneel (midden van het venster)
        row = self.row = tk.Frame(self.root, bg=BG)
        row.pack(padx=14, pady=(0, 6), expand=True)
        self.cards = []
        for p in range(1, MAX_PLAYERS + 1):
            card = Card(row, p, self)
            card.c.pack(side="left", padx=4)
            self.cards.append(card)
        self.sidebar = Sidebar(row, self)
        self.sidebar.frame.pack(side="left", padx=(8, 4))
        self.sidebar.rebuild_rules()

        # basismaat onthouden; groter venster = alles groter
        self.root.update_idletasks()
        self.base = (self.root.winfo_reqwidth(), self.root.winfo_reqheight())
        self.root.minsize(*self.base)
        self._layout_job = None
        self._gaps = None
        self.root.bind("<Configure>", self._on_resize)

        if self.dnd:
            self._register_drop(self.root)

        print(f"· bibliotheek: {len(self.library.names)} geluiden; Wiimote-zoeker starten",
              flush=True)
        self.manager = Manager(on_event=self.handle_event,
                               use_bluetooth=not os.environ.get("WIIMOTE_NO_BT"))
        print(f"· zoeker gestart (Bluetooth zonder koppelen: "
              f"{'aan' if self.manager.bt else 'uit ' + self.manager.bt_note})", flush=True)
        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self._last_scan = 0.0
        self.refresh()

    # -- volledig scherm en meeschalen
    def toggle_fullscreen(self, on=None):
        try:
            now = bool(int(self.root.attributes("-fullscreen")))
        except (tk.TclError, ValueError):
            now = False
        on = (not now) if on is None else on
        if on == now:
            return
        self.root.attributes("-fullscreen", on)
        self.fs_btn.config(text="⛶ Venster" if on else "⛶ Volledig scherm")

    def _on_resize(self, event):
        if event.widget is not self.root:
            return
        if self._layout_job:
            self.root.after_cancel(self._layout_job)
        self._layout_job = self.root.after(120, self._relayout)

    def _relayout(self):
        self._layout_job = None
        w, h = self.root.winfo_width(), self.root.winfo_height()
        bw, bh = self.base
        # schaal op de hoogte (of breedte, als die krapper is), in stapjes van 5%
        fit = min(w / bw, h / bh)
        top = max(self.static_scales) if self.static_scales else 3.0
        s = min(top, max(1.0, math.floor(fit * 20) / 20))   # stapjes van 5%
        if s != self.s:
            self.apply_scale(s)
        # ultrawide: wat er over is in de breedte netjes verdelen
        rest = max(0, w - bw * s)
        extra = min(rest * 0.35, Sidebar.W * s)       # zijpaneel wat breder
        gap = 4 * s + (rest - extra) / (2 * (MAX_PLAYERS + 1))
        gaps = (round(extra), round(gap))
        if gaps != self._gaps:
            self._gaps = gaps
            self.sidebar.resize(s, gaps[0])
            for card in self.cards:
                card.c.pack_configure(padx=gaps[1])
            self.sidebar.frame.pack_configure(padx=(gaps[1] + 4, gaps[1]))

    def load_static(self, s):
        """Ruis voor schaal s: de kleinste kant-en-klare GIF uit 'beeldmateriaal'
        die groot genoeg is, op het midden bijgesneden tot de tegelmaat en beeld
        voor beeld op de achtergrond geladen. Zonder GIF: zelf ruis maken."""
        if self._static_job:
            self.root.after_cancel(self._static_job)
            self._static_job = None
        tx1, ty1, tx2, ty2 = Card.T
        w, h = round((tx2 - tx1) * s), round((ty2 - ty1) * s)
        fits = [g for g in self.static_scales if g >= s - 1e-6]
        if fits:
            path = os.path.join(RUIS_DIR, f"ruis_{round(min(fits) * 100)}.gif")
            try:
                self.static = [self._gif_frame(path, 0, w, h)]
                self._static_job = self.root.after(10, self._load_next, path, RUIS_STEP, w, h)
                return
            except tk.TclError:
                pass
        self.static = make_static(w, h, r=Card.R * s, frames=8 if s > 1.5 else 10)

    @staticmethod
    def _gif_frame(path, i, w, h):
        full = tk.PhotoImage(file=path, format=f"gif -index {i}")
        if (full.width(), full.height()) == (w, h):
            return full
        x0, y0 = (full.width() - w) // 2, (full.height() - h) // 2
        img = tk.PhotoImage(width=w, height=h)
        img.tk.call(img, "copy", full, "-from", x0, y0, x0 + w, y0 + h)
        return img

    def _load_next(self, path, i, w, h):
        try:
            self.static.append(self._gif_frame(path, i, w, h))
        except tk.TclError:                  # einde van de GIF
            self._static_job = None
            return
        self._static_job = self.root.after(5, self._load_next, path, i + RUIS_STEP, w, h)

    def corner_images(self, s):
        """Vier hoekstukjes in de achtergrondkleur die de ruis rond afsnijden."""
        if s in self._corners:
            return self._corners[s]
        r = Card.R * s
        k = math.ceil(r) + 1
        bg = bytes(int(BG[i:i + 2], 16) for i in (1, 3, 5))
        rows = []
        for y in range(k):
            row = bytearray()
            for x in range(k):
                d = math.hypot(r - (x + 0.5), r - (y + 0.5))
                a = max(0.0, min(1.0, d - (r - 1.5))) if (x < r and y < r) else 0.0
                row += bg + bytes([round(a * 255)])
            rows.append(bytes(row))
        tl = rows
        variants = [tl,
                    [bytes(b"".join(r[i:i + 4] for i in range(len(r) - 4, -4, -4))) for r in tl],
                    tl[::-1]]
        variants.append([bytes(b"".join(r[i:i + 4] for i in range(len(r) - 4, -4, -4)))
                         for r in tl[::-1]])
        self._corners[s] = [tk.PhotoImage(data=_png(k, k, b"".join(v)), format="png")
                            for v in variants]
        return self._corners[s]

    def apply_scale(self, s):
        self.s = s
        set_font_scale(s)
        FlatButton.redraw_all()
        tx1, ty1, tx2, ty2 = Card.T
        self.load_static(s)
        for card in self.cards:                   # tegels opnieuw opbouwen
            card.c.destroy()
        self.cards = []
        for p in range(1, MAX_PLAYERS + 1):
            card = Card(self.row, p, self, s)
            card.c.pack(side="left", padx=4, before=self.sidebar.frame)
            if self.dnd:
                self._register_drop(card.c)
            self.cards.append(card)
        self._gaps = None
        self.bottom.set_scale(s)

    def _fade(self, alpha):
        try:
            self.root.attributes("-alpha", min(1.0, alpha))
        except tk.TclError:
            return
        if alpha < 1.0:
            self.root.after(25, self._fade, alpha + 0.07)

    # -- slepen en toevoegen
    def _register_drop(self, widget):
        try:
            widget.drop_target_register(DND_FILES)
            widget.dnd_bind("<<Drop>>", self._on_drop)
        except Exception:  # noqa: BLE001
            pass
        for child in widget.winfo_children():
            self._register_drop(child)

    def _on_drop(self, event):
        self._add_files(self.root.tk.splitlist(event.data))
        return event.action

    def add_dialog(self):
        exts = " ".join(f"*{e}" for e in sorted(MEDIA_EXT))
        paths = filedialog.askopenfilenames(
            title="Geluiden of video's toevoegen",
            filetypes=[("Audio en video", exts), ("Alle bestanden", "*")])
        if paths:
            self._add_files(paths)

    def _add_files(self, paths):
        try:
            added, skipped = self.library.add_files(paths)
        except OSError as e:
            self.sidebar.message(f"Kopiëren mislukt: {e}", WARN)
            return
        self.library.refresh()
        self.sidebar.update_library()
        self.sidebar.rebuild_rules()
        text = f"{len(added)} toegevoegd – wordt omgezet…" if added else ""
        if skipped:
            text += f"  Overgeslagen (geen audio/video): {', '.join(skipped)}"
        self.sidebar.message(text.strip(), WARN if skipped and not added else DIM)

    def open_folder(self):
        subprocess.run(["open", SOUND_DIR], check=False)

    # -- geluid
    def _format_changed(self, fmt):
        self.cur_fmt = fmt
        self.library.set_format(fmt)
        self._lib_dirty = True

    def beep_data(self):
        fmt = self.cur_fmt
        if fmt not in self._beeps:
            self._beeps[fmt] = encode(beep_samples(FORMATS[fmt]["rate"]), fmt)
        return self._beeps[fmt]

    def selected_sound(self):
        return self.sidebar.selected()

    def play_selected(self, remotes):
        name = self.selected_sound()
        if not name:
            self.sidebar.message("Kies eerst een geluid in de lijst.", WARN)
            return
        if remotes:
            self._play_async(remotes, name)

    def _play_async(self, remotes, name, rumble=False):
        fmt, vol = self.cur_fmt, self.cur_vol

        def work():
            try:
                data = self.beep_data() if name == BEEP else self.library.get(name, fmt)
            except Exception as e:  # noqa: BLE001
                self._msgs.put((f"Kan {name} niet afspelen: {e}"[:160], WARN))
                return
            for w in remotes:
                if rumble:
                    w.pulse()
                w.play(data, fmt, vol)
        threading.Thread(target=work, daemon=True).start()

    def stop_all(self):
        for w in self.manager.connected():
            w.stop_sound()
            if w.rumble:
                w.set_rumble(False)

    # -- events (komen uit de lees-threads van de Wiimotes)
    def handle_event(self, w, key):
        for rule in self.triggers.for_event(key):
            sound = rule.get("sound")
            if sound == BEEP or sound in self.library.names:
                self._play_async([w], sound, rumble=rule.get("rumble"))
            elif rule.get("rumble"):
                w.pulse()

    def _library_changed(self):
        self._lib_dirty = True

    # -- verversen
    def refresh(self):
        now = time.time()
        if now - self._last_scan > 2:
            self._last_scan = now
            if self.library.refresh():
                self._lib_dirty = True
                self.sidebar.rebuild_rules()
            if self._code_signature() != self._code_sig:      # nieuwe versie?
                self.bottom.set_new_version(True)
        if self._lib_dirty:
            self._lib_dirty = False
            self.sidebar.update_library()
        while not self._msgs.empty():
            self.sidebar.message(*self._msgs.get())

        status, problem = self.manager.status()
        n = len(self.manager.connected())
        info = (f"{n} verbonden  ·  {status}", WARN if problem else DIM)
        if info != getattr(self, "_info", None):
            self._info = info
            self.info.config(text=info[0], fg=info[1])
        for card in self.cards:
            card.update(self.manager.remotes.get(card.player))
        self.bottom.tick()
        self.root.after(40, self.refresh)

    def quit(self):
        self.triggers.save()
        self.manager.stop()
        self.root.after(200, self.root.destroy)

    # -- herstarten (handig bij nieuwe versies)
    @staticmethod
    def _code_signature():
        files = sorted(glob.glob(os.path.join(APP_DIR, "*.py")))
        return [(f, os.path.getmtime(f)) for f in files if os.path.exists(f)]

    def restart(self):
        """Sluit alles netjes af en start dezelfde app opnieuw (⌘R)."""
        self.info.config(text="Herstarten…", fg=DIM)
        self.root.update_idletasks()
        self.triggers.save()
        self.manager.stop()
        self.root.destroy()
        os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)])

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    App().run()
