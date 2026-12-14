"""
Wiimote -> virtuele PS5-controller (DualSense) die Steam als echte controller ziet.

Werkt via VIIPER (https://github.com/Alia5/VIIPER): een klein programma op een
Windows- of Linux-pc dat via USB/IP echte USB-controllers nadoet. De hub praat er
via TCP mee, dus de hub mag ook op een andere computer draaien (bijv. de Mac),
zolang die de pc via het netwerk kan bereiken.

Per verbonden Wiimote komt er één DualSense bij. Indeling (in Steam Input
helemaal om te bouwen):

    Wiimote            DualSense            Nunchuk     DualSense
    A                  Kruis (✕)            stick       linker stick
    B                  R2 (vol ingedrukt)   C           L1
    1 / 2              Vierkant / Driehoek  Z           L2 (vol ingedrukt)
    + / −              Options / Create
    ⌂                  PS-knop
    D-pad              D-pad
    IR-pointer         touchpad (vinger 1 = waar je wijst) en gyro
    versnelling        accelerometer

    Classic Controller: op dezelfde plek als op een PS-controller
    (a = Rondje, b = Kruis, x = Driehoek, y = Vierkant, L/R = L2/R2 analoog,
    ZL/ZR = L1/R1, sticks = sticks).

Gyro: een Wiimote heeft (zonder MotionPlus) geen gyroscoop. Hij wordt nagemaakt:
met de sensorbar in beeld uit de IR-pointer (draaien/kantelen = beweging van de
pointer), anders uit de kanteling (versnellingsmeter). Daardoor werkt
'gyro als muis' in Steam Input gewoon.

Instellingen: steam.json (wordt vanzelf gemaakt).
"""
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import struct
import threading
import time
import traceback

from ir_pointer import FOV_H, IRPointer

DEFAULT_PORT = 3242
RATE = 125                       # verzonden standen per seconde per controller
ACCEL_1G = 104                   # ruwe Wiimote-stappen per g (ongeveer)
FOV_V = 23.0                     # graden, verticale kijkhoek IR-camera

# DualSense (VIIPER-draadformaat, little-endian, 33 bytes):
#   LX LY RX RY (int8), knoppen (uint32), dpad (uint8), L2 R2 (uint8),
#   touch1 x,y (uint16) + actief (bool), touch2 idem, gyro xyz (int16), accel xyz (int16)
INPUT_FMT = "<4bIB2BHH?HH?3h3h"
FEEDBACK_SIZE = 31
GYRO_PER_DPS = 16.384
ACCEL_PER_G = 8192
TOUCH_W, TOUCH_H = 1920, 1080

DS = {"square": 0x10, "cross": 0x20, "circle": 0x40, "triangle": 0x80,
      "l1": 0x100, "r1": 0x200, "l2": 0x400, "r2": 0x800,
      "create": 0x1000, "options": 0x2000, "l3": 0x4000, "r3": 0x8000,
      "ps": 0x10000, "touch": 0x20000, "mute": 0x40000}
DPAD = {"↑": 0x01, "↓": 0x02, "←": 0x04, "→": 0x08}

WIIMOTE_MAP = {"A": "cross", "B": "r2", "1": "square", "2": "triangle",
               "+": "options", "−": "create", "⌂": "ps"}
NUNCHUK_MAP = {"C": "l1", "Z": "l2"}
CLASSIC_MAP = {"a": "circle", "b": "cross", "x": "triangle", "y": "square",
               "L": "l2", "R": "r2", "ZL": "l1", "ZR": "r1",
               "+": "options", "−": "create", "⌂": "ps"}

DEFAULTS = {
    "enabled": False,
    "host": "127.0.0.1",         # adres van de pc waar VIIPER draait
    "port": DEFAULT_PORT,
    "pointer_on_right_stick": False,   # IR-pointer ook als rechter stick
    "stick_up_is_negative": True,      # klopt 'omhoog' niet? zet op false
    "gyro_sign": [1, 1, 1],            # pitch, yaw, roll omdraaien met -1
    "accel_sign": [1, 1, 1],
    "tilt_as_yaw": True,               # zonder sensorbar/MotionPlus: kantelen = links/rechts
}


class ViiperError(Exception):
    pass


def _request(host, port, line, timeout=3.0):
    """Eén API-verzoek: tekst + nulbyte, antwoord = JSON, daarna sluit VIIPER."""
    with socket.create_connection((host, port), timeout) as s:
        s.sendall(line.encode() + b"\0")
        data = b""
        while True:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
            if data.endswith(b"\0"):
                break
    text = data.replace(b"\0", b"").decode(errors="replace").strip()
    obj = json.loads(text) if text else {}
    if isinstance(obj, dict) and "title" in obj and int(obj.get("status", 0) or 0) >= 400:
        raise ViiperError(f"{obj['title']}: {obj.get('detail', '')}".strip(": "))
    return obj


def _clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def _i8(v):
    return int(_clamp(round(v * 127), -128, 127))


class VirtualPad:
    """Eén virtuele DualSense bij VIIPER, met een open stroom voor de standen."""

    def __init__(self, host, port, bus_id):
        self.host, self.port, self.bus_id = host, port, bus_id
        info = _request(host, port, f'bus/{bus_id}/add {json.dumps({"type": "dualsense"})}')
        self.dev_id = info.get("devId", info.get("deviceId"))
        if self.dev_id is None:
            raise ViiperError(f"onverwacht antwoord: {info}")
        self.sock = socket.create_connection((host, port), 3.0)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sock.sendall(f"bus/{bus_id}/{self.dev_id}\0".encode())
        self.sock.settimeout(None)
        self.alive = True
        self.rumble = 0                  # 0..255, van Steam/het spel
        self.rumbling = False
        self.sent = 0                    # aantal verstuurde standen (diagnose)
        self.last_buttons = 0
        self.seen_buttons = 0            # knoppen (+ dpad << 24) sinds vorige status
        self.seen_wii = set()
        self.led = None                  # (r, g, b)
        threading.Thread(target=self._read_feedback, daemon=True).start()

    def send(self, packet):
        try:
            self.sock.sendall(packet)
        except OSError:
            self.alive = False

    def _read_feedback(self):
        buf = b""
        try:
            while self.alive:
                chunk = self.sock.recv(1024)
                if not chunk:
                    break
                buf += chunk
                while len(buf) >= FEEDBACK_SIZE:
                    f, buf = buf[:FEEDBACK_SIZE], buf[FEEDBACK_SIZE:]
                    if f[0] & 0x03:                      # Rumble / HapticsSelect
                        self.rumble = max(f[3], f[4])
                    if f[1] & 0x04:
                        self.led = (f[5], f[6], f[7])
        except OSError:
            pass
        self.alive = False

    def close(self):
        self.alive = False
        try:
            self.sock.close()
        except OSError:
            pass
        try:                             # meestal al weg zodra de stroom sluit
            _request(self.host, self.port, f"bus/{self.bus_id}/remove {self.dev_id}", 1.0)
        except (OSError, ValueError, ViiperError):
            pass


class Mapper:
    """Zet de stand van één Wiimote om in een DualSense-pakketje."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.pointer = IRPointer(smoothing=0.3)
        self.gyro = [0.0, 0.0, 0.0]
        self._prev = None                # (pitch, yaw, roll, via_ir, tijd)

    def _angles(self, w, p):
        """(pitch, yaw, roll) in graden, of yaw None zonder sensorbar."""
        ax, ay, az = ((a - 512) / ACCEL_1G for a in w.accel)
        tilt_roll = math.degrees(math.atan2(ax, az)) if abs(az) + abs(ax) > 0.3 else None
        tilt_pitch = math.degrees(math.atan2(ay, math.hypot(ax, az)))
        if p.valid:
            return (-(p.y - 0.5) * FOV_V, -(p.x - 0.5) * FOV_H, p.roll, True)
        return (tilt_pitch, None, tilt_roll, False)

    def _update_gyro(self, w, p, now):
        mp = getattr(w, "gyro", None)
        if mp is not None:                        # echte gyro (MotionPlus)
            self.gyro = list(mp)
            self._prev = None
            return
        pitch, yaw, roll, via_ir = self._angles(w, p)
        rates = [0.0, 0.0, 0.0]
        if self._prev and self._prev[3] == via_ir:
            dt = max(1e-3, now - self._prev[4])
            for i, (a, b) in enumerate(zip((pitch, yaw, roll), self._prev[:3])):
                if a is not None and b is not None:
                    d = (a - b + 180) % 360 - 180
                    rates[i] = _clamp(d / dt, -2000, 2000)
        self._prev = (pitch, yaw, roll, via_ir, now)
        if not via_ir and self.cfg.get("tilt_as_yaw", True):
            # zonder sensorbar en MotionPlus is links/rechts draaien niet te meten:
            # zijwaarts kantelen (sturen) telt dan als links/rechts
            rates[1] = -rates[2]
        k = 0.5                                   # glad maken (ruis van de meting)
        self.gyro = [k * g + (1 - k) * r for g, r in zip(self.gyro, rates)]

    def packet(self, w, now=None):
        now = time.monotonic() if now is None else now
        cfg = self.cfg
        p = self.pointer.update(w.ir, w.accel, now)
        self._update_gyro(w, p, now)

        buttons, dpad, l2, r2 = 0, 0, 0, 0
        lx = ly = rx = ry = 0.0
        for b in w.buttons:
            if b in WIIMOTE_MAP:
                buttons |= DS[WIIMOTE_MAP[b]]
            elif b in DPAD:
                dpad |= DPAD[b]

        ext = getattr(w, "ext_type", None)
        if ext == "nunchuk":
            n = w.nunchuk
            sx, sy = n["stick"]
            lx, ly = _clamp((sx - 128) / 100, -1, 1), _clamp((sy - 128) / 100, -1, 1)
            for b in n["buttons"]:
                buttons |= DS[NUNCHUK_MAP[b]]
        elif ext == "classic":
            c = w.classic
            (lx, ly), (rx, ry) = c["left"], c["right"]
            l2, r2 = round(c["lt"] * 255), round(c["rt"] * 255)
            for b in c["buttons"]:
                if b in CLASSIC_MAP:
                    buttons |= DS[CLASSIC_MAP[b]]
                elif b in DPAD:
                    dpad |= DPAD[b]

        if buttons & DS["l2"]:
            l2 = 255
        if buttons & DS["r2"]:
            r2 = 255
        if cfg.get("pointer_on_right_stick") and p.valid and ext != "classic":
            rx, ry = _clamp((p.x - 0.5) * 2, -1, 1), _clamp(-(p.y - 0.5) * 2, -1, 1)

        ysign = -1 if cfg.get("stick_up_is_negative", True) else 1
        touch = p.valid
        tx = int(_clamp(p.x, 0, 1) * (TOUCH_W - 1))
        ty = int(_clamp(p.y, 0, 1) * (TOUCH_H - 1))
        gs = cfg.get("gyro_sign", [1, 1, 1])
        gyro = [int(_clamp(round(v * s * GYRO_PER_DPS), -32768, 32767))
                for v, s in zip(self.gyro, gs)]
        # Wiimote-assen: x = zijkant, y = lengte (wijsrichting), z = door de voorkant.
        # VIIPER: plat neergelegd is accel z = -1 g.
        a_s = cfg.get("accel_sign", [1, 1, 1])
        wx, wy, wz = ((a - 512) / ACCEL_1G for a in w.accel)
        accel = [int(_clamp(round(v * s * ACCEL_PER_G), -32768, 32767))
                 for v, s in zip((wx, wy, -wz), a_s)]

        return struct.pack(INPUT_FMT,
                           _i8(lx), _i8(ly * ysign), _i8(rx), _i8(ry * ysign),
                           buttons, dpad, l2, r2,
                           tx, ty, touch, 0, 0, False,
                           *gyro, *accel)


def buttons_only_packet(w):
    """Noodpakketje: alleen Wiimote-knoppen en D-pad, verder alles in rust."""
    buttons, dpad = 0, 0
    for b in w.buttons:
        if b in WIIMOTE_MAP:
            buttons |= DS[WIIMOTE_MAP[b]]
        elif b in DPAD:
            dpad |= DPAD[b]
    r2 = 255 if buttons & DS["r2"] else 0
    return struct.pack(INPUT_FMT, 0, 0, 0, 0, buttons, dpad, 0, r2,
                       0, 0, False, 0, 0, False, 0, 0, 0, 0, 0, -ACCEL_PER_G)


class SteamBridge:
    """Houdt per verbonden Wiimote een virtuele DualSense in de lucht."""

    def __init__(self, manager, path):
        self.manager = manager
        self.path = path
        self.cfg = dict(DEFAULTS)
        self.load()
        self.pads = {}                   # speler -> (VirtualPad, Mapper, Wiimote)
        self.bus_id = None
        self.status, self.problem = "uit", False
        self.running = True
        self._retry = 0.0
        self._crash_logged = False
        self._viiper_proc = None
        self._viiper_tries = 0
        self.error = None
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            self._loop()
        except Exception as e:  # noqa: BLE001
            print("· Steam: brug gestopt door een fout:", flush=True)
            traceback.print_exc()
            self.status, self.problem = f"brug gestopt: {_short(e)} (zie hub-log.txt)", True

    # -- instellingen
    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                self.cfg.update(json.load(f))
        except (OSError, ValueError):
            self.save()

    def save(self):
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, indent=2, ensure_ascii=False)
        except OSError:
            pass

    def set(self, **kw):
        changed = any(self.cfg.get(k) != v for k, v in kw.items())
        self.cfg.update(kw)
        self.save()
        if changed:
            self._drop_all()
            self.bus_id, self._retry = None, 0.0

    @property
    def enabled(self):
        return bool(self.cfg.get("enabled"))

    # -- hoofdlus
    def _loop(self):
        interval = 1.0 / RATE
        next_sync = 0.0
        t = time.monotonic()
        while self.running:
            now = time.monotonic()
            if now >= next_sync:
                next_sync = now + 1.0
                self._sync()
            for player, (pad, mapper, w) in list(self.pads.items()):
                if not pad.alive or not w.alive:
                    continue
                try:
                    packet = mapper.packet(w, now)
                except Exception as e:  # noqa: BLE001 – nooit de hele brug laten stoppen
                    if not self._crash_logged:
                        self._crash_logged = True
                        print("· Steam: fout bij omzetten, alleen knoppen worden gestuurd:",
                              flush=True)
                        traceback.print_exc()
                    self.error = _short(e)
                    packet = buttons_only_packet(w)
                pad.send(packet)
                pad.sent += 1
                pad.last_buttons = struct.unpack_from("<I", packet, 4)[0]
                # alles wat sinds de vorige statusregel ingedrukt was (diagnose)
                pad.seen_buttons |= pad.last_buttons | (packet[8] << 24)
                pad.seen_wii |= set(w.buttons)
                want = pad.rumble > 40
                if want != pad.rumbling:         # alleen bij verandering vanuit Steam
                    pad.rumbling = want
                    w.set_rumble(want)
            t += interval
            wait = t - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            else:
                t = time.monotonic()
        self._drop_all()

    def _sync(self):
        if not self.enabled:
            if self.pads:
                self._drop_all()
            self.status, self.problem = "uit", False
            return
        host, port = self.cfg.get("host") or "127.0.0.1", int(self.cfg.get("port") or DEFAULT_PORT)
        # weggevallen controllers opruimen
        for player, (pad, _, w) in list(self.pads.items()):
            if not pad.alive or not w.alive or self.manager.remotes.get(player) is not w:
                self._drop(player)
                if not pad.alive and w.alive:
                    self.bus_id = None           # VIIPER herstart? opnieuw beginnen
        remotes = {w.player: w for w in self.manager.connected()}
        missing = [w for p, w in remotes.items() if p not in self.pads]
        if missing and time.monotonic() >= self._retry:
            try:
                if self.bus_id is None:
                    buses = _request(host, port, "bus/list").get("buses") or []
                    self.bus_id = buses[0] if buses else _request(host, port, "bus/create")["busId"]
                for w in missing:
                    pad = VirtualPad(host, port, self.bus_id)
                    self.pads[w.player] = (pad, Mapper(self.cfg), w)
                    print(f"· Steam: DualSense aangemaakt voor speler {w.player} "
                          f"(bus {self.bus_id}, apparaat {pad.dev_id}, {host}:{port})", flush=True)
            except (OSError, ValueError, KeyError, ViiperError) as e:
                self.bus_id = None
                self._retry = time.monotonic() + 3
                self.status, self.problem = f"VIIPER niet bereikbaar op {host}:{port} ({_short(e)})", True
                if isinstance(e, ConnectionRefusedError) and host in ("127.0.0.1", "localhost"):
                    self._start_local_viiper()
                return
        n = len(self.pads)
        if n:
            parts = []
            for player, (pad, _, w) in sorted(self.pads.items()):
                held = " ".join(sorted(pad.seen_wii)) or "–"
                sent = pad.seen_buttons
                pad.seen_wii, pad.seen_buttons = set(), 0
                if held != "–" or sent:
                    print(f"· Steam: speler {player} Wiimote [{held}] -> {sent:#x}", flush=True)
                ext = getattr(w, "ext_type", None) or "geen"
                if getattr(w, "gyro", None) is not None:
                    g = w.gyro
                    ext += f" (gyro {g[0]:+.0f}/{g[1]:+.0f}/{g[2]:+.0f} °/s)"
                else:
                    ext += (", gyro uit IR-pointer" if w.ir else ", gyro nagemaakt uit kanteling")
                parts.append(f"speler {player}: {pad.sent} pakketjes, laatste seconde "
                             f"Wiimote [{held}] -> Steam {sent:#x}, extensie {ext}, "
                             f"Wiimote-data {time.time() - w.last_data:.1f}s geleden"
                             + ("" if pad.alive else " (verbinding weg)"))
            self.status = f"{n} DualSense actief via {host}\n" + "\n".join(parts)
            self.problem = bool(self.error)
            if self.error:
                self.status += f"\nfout: {self.error}" 
        else:
            self.status, self.problem = f"klaar ({host}); wacht op een Wiimote", False

    def _start_local_viiper(self):
        """Draait VIIPER niet op deze pc? Dan zelf de server starten (één keer)."""
        if self._viiper_proc is not None and self._viiper_proc.poll() is None:
            self.status = "VIIPER-server wordt gestart…"
            self.problem = False
            return
        exe = find_viiper()
        if not exe:
            self.status = ("VIIPER is niet geïnstalleerd. Windows: open een terminal en "
                           "voer uit: winget install Alia5.VIIPER (daarna evt. herstarten)")
            return
        if self._viiper_tries >= 3:
            self.status += " – starten lukt niet, start ‘viiper server’ zelf om de fout te zien"
            return
        self._viiper_tries += 1
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._viiper_proc = subprocess.Popen([exe, "server"], creationflags=flags,
                                                 stdout=subprocess.DEVNULL,
                                                 stderr=subprocess.DEVNULL)
            print(f"· Steam: VIIPER-server gestart ({exe})", flush=True)
            self.status, self.problem = "VIIPER-server wordt gestart…", False
            self._retry = time.monotonic() + 2
        except OSError as e:
            self.status += f" – kon VIIPER niet starten: {_short(e)}"

    def _drop(self, player):
        pad, _, w = self.pads.pop(player)
        pad.close()
        if w.alive and w.rumble:
            w.set_rumble(False)

    def _drop_all(self):
        for player in list(self.pads):
            self._drop(player)

    def stop(self):
        self.running = False
        self._drop_all()


def _short(e):
    text = str(e) or type(e).__name__
    return text if len(text) < 60 else text[:57] + "…"


def find_viiper():
    """Pad naar viiper(.exe), of None."""
    found = shutil.which("viiper")
    if found:
        return found
    if sys.platform == "win32":
        p = os.path.join(os.environ.get("LOCALAPPDATA", ""), "VIIPER", "viiper.exe")
        if os.path.isfile(p):
            return p
    return None


def find_usbip():
    """Pad naar het USB/IP-programma (hoort bij de usbip-win2-driver), of None."""
    found = shutil.which("usbip.exe" if sys.platform == "win32" else "usbip")
    if found:
        return found
    if sys.platform == "win32":
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                     os.environ.get("ProgramFiles(x86)", "")):
            p = os.path.join(base, "USBip", "usbip.exe")
            if base and os.path.isfile(p):
                return p
    return None


def install_viiper():
    """Start de installatie van VIIPER (+ USB/IP-driver) in een eigen venster.
    Windows vraagt zelf om beheerdersrechten. Geeft een korte uitleg terug."""
    if sys.platform != "win32":
        return "Automatisch installeren kan alleen op Windows."
    if shutil.which("winget"):
        cmd = ("winget install -e --id Alia5.VIIPER --accept-package-agreements "
               "--accept-source-agreements & echo. & echo Klaar. Herstart de pc als "
               "daarom gevraagd wordt, en klik daarna in de hub op Controleer VIIPER. & pause")
        subprocess.Popen(["cmd", "/c", "start", "VIIPER installeren", "cmd", "/c", cmd])
        print("· Steam: VIIPER-installatie gestart via winget", flush=True)
        return ("Installatie gestart in een apart venster. Klik op Ja bij de "
                "beheerdersvraag; misschien moet de pc daarna opnieuw opstarten.")
    import webbrowser
    webbrowser.open("https://github.com/Alia5/VIIPER/releases/latest")
    return ("winget ontbreekt: download viiper-windows-amd64.exe van de pagina die "
            "nu opent, dubbelklik en kies Install (met USBIP).")


def check_viiper(host="127.0.0.1", port=DEFAULT_PORT, bridge=None):
    """Controleer stap voor stap of VIIPER werkt.
    Geeft een lijst van (ok, tekst); ok is True, False of None (= onbekend/info)."""
    out = []
    local = host in ("127.0.0.1", "localhost", "::1")
    if local:
        exe = find_viiper()
        out.append((bool(exe), f"VIIPER geïnstalleerd: {exe}" if exe else
                    "VIIPER niet gevonden – installeer: winget install Alia5.VIIPER"))
        usbip = find_usbip()
        out.append((True if usbip else None,
                    "USB/IP-driver (usbip-win2) gevonden" if usbip else
                    "usbip.exe niet gevonden – driver mogelijk niet geïnstalleerd "
                    "(installeer VIIPER opnieuw en kies 'USBIP installeren')"))
    try:
        info = _request(host, port, "ping", 2.0)
        out.append((True, f"Server bereikbaar op {host}:{port} "
                          f"(versie {info.get('version', '?')})"))
    except ConnectionRefusedError:
        out.append((False, f"Server draait niet op {host}:{port} – start: viiper server"))
        return out
    except (OSError, ValueError, ViiperError) as e:
        out.append((False, f"Server niet bereikbaar op {host}:{port}: {_short(e)}"))
        if not local:
            out.append((None, "Let op: VIIPER wil voor verbindingen van een andere computer "
                              "een wachtwoord; dat ondersteunt de hub nog niet"))
        return out
    try:
        buses = _request(host, port, "bus/list", 2.0).get("buses") or []
        total = 0
        for b in buses:
            devs = _request(host, port, f"bus/{b}/list", 2.0).get("devices") or []
            total += len(devs)
        out.append((None, f"{len(buses)} bus(sen), {total} virtuele controller(s) bij VIIPER"))
    except (OSError, ValueError, ViiperError) as e:
        out.append((None, f"Kon bussen niet opvragen: {_short(e)}"))
    if local and sys.platform == "win32" and find_usbip():
        try:
            r = subprocess.run([find_usbip(), "port"], capture_output=True, text=True,
                               timeout=4, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            n = sum(1 for line in r.stdout.splitlines() if line.strip().lower().startswith("port"))
            out.append((None, f"In Windows aangesloten USB/IP-apparaten: {n}"))
        except (OSError, subprocess.SubprocessError):
            pass
    if bridge is not None:
        if not bridge.enabled:
            out.append((None, "Steam-controller staat uit in de hub"))
        for player, (pad, _, w) in sorted(bridge.pads.items()):
            out.append((pad.alive, f"Speler {player}: stroom {'open' if pad.alive else 'dicht'}, "
                                   f"{pad.sent} pakketjes verstuurd"))
    return out


def format_check(results):
    mark = {True: "✓", False: "✗", None: "·"}
    return "\n".join(f"{mark[ok]} {text}" for ok, text in results)


def config_path(app_dir):
    return os.path.join(app_dir, "steam.json")
