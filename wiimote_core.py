"""
Wiimote-kern: verbinden, uitlezen, trillen, speaker en events.

Los van de interface, zodat hij later ook voor bv. een Steam-brug
hergebruikt kan worden.
"""
import json
import math
import os
import sys
import threading
import time

import wiimote_adpcm as adpcm

try:
    import hid
except ImportError:
    hid = None

if sys.platform == "win32":                  # Windows slaapt standaard in stappen van
    try:                                     # ~15 ms; zet de klok op 1 ms
        import ctypes
        ctypes.windll.winmm.timeBeginPeriod(1)
    except (OSError, AttributeError):
        pass

SPIN = 0.002      # s: het laatste stukje wachten we actief, sleep() is te grof


def wait_until(deadline):
    """Wacht tot perf_counter() >= deadline: slapen en dan kort actief wachten."""
    while True:
        left = deadline - time.perf_counter()
        if left <= 0:
            return
        time.sleep(left - SPIN if left > SPIN else 0)

NINTENDO_VID = 0x057E
WIIMOTE_PIDS = (0x0306, 0x0330)          # origineel en Wii Remote Plus
MAX_PLAYERS = 4
PLAYER_LEDS = {1: 0x10, 2: 0x20, 3: 0x40, 4: 0x80}

BUTTONS = {  # naam: (byte, masker)
    "←": (0, 0x01), "→": (0, 0x02), "↓": (0, 0x04), "↑": (0, 0x08),
    "+": (0, 0x10), "2": (1, 0x01), "1": (1, 0x02), "B": (1, 0x04),
    "A": (1, 0x08), "−": (1, 0x10), "⌂": (1, 0x80),
}

# Speakerformaten:
#   ADPCM: 4 bit per sample (Yamaha), 3000 Hz -> 75 pakketjes/s (klinkt het best)
#          4000 Hz -> 100 pakketjes/s: meer hoge tonen, maar een originele Wiimote
#          weigert dan ~15% van de pakketjes (tikjes). 5/6 kHz: nog meer, afgevallen.
#   PCM:   8 bit per sample (signed), 2000 Hz -> 100 pakketjes/s
#          3/4 kHz (test): 150/200 pakketjes/s. Minder ruis dan ADPCM, maar
#          oudere Wiimotes en PC-Bluetooth halen dat tempo vaak niet (tikjes).
# Volume-register: ADPCM gaat tot 0x40. PCM kan tot 0xFF, maar daarboven
# vervormt het speakertje flink; WiiBrew-voorbeelden gebruiken 0x40-0x60.
PCM_MAX_VOL = 0x80
FORMATS = {
    "ADPCM 3 kHz": dict(kind="adpcm", rate=3000, code=0x00,
                        divisor=6_000_000 // 3000, max_vol=0x40),
    "ADPCM 4 kHz": dict(kind="adpcm", rate=4000, code=0x00,
                        divisor=6_000_000 // 4000, max_vol=0x40),
    "PCM 2 kHz": dict(kind="pcm", rate=2000, code=0x40,
                      divisor=12_000_000 // 2000, max_vol=PCM_MAX_VOL),
    "PCM 3 kHz (test)": dict(kind="pcm", rate=3000, code=0x40,
                             divisor=12_000_000 // 3000, max_vol=PCM_MAX_VOL),
    "PCM 4 kHz (test)": dict(kind="pcm", rate=4000, code=0x40,
                             divisor=12_000_000 // 4000, max_vol=PCM_MAX_VOL),
}

# Toonhoogte-correctie: als de Wiimote sneller (of trager) afspeelt dan ingesteld,
# zet dan in speaker.json per formaat de gemeten factor, bv. {"ADPCM 3 kHz": 1.12}
# (stemtoon van 440 Hz klinkt als 493 Hz -> 493 / 440 = 1.12). We coderen en sturen
# dan op die echte snelheid, zodat de toon klopt.
SPEAKER_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "speaker.json")
PITCH_FIX = {}
try:
    with open(SPEAKER_FILE, encoding="utf-8") as _f:
        PITCH_FIX = {k: float(v) for k, v in json.load(_f).items() if k in FORMATS}
except (OSError, ValueError, AttributeError):
    pass
for _name, _f in FORMATS.items():
    _f["nominal"] = _f["rate"]
    _f["rate"] = round(_f["rate"] * PITCH_FIX.get(_name, 1.0))

# Events die aan geluid/trillen gekoppeld kunnen worden: sleutel -> naam
_BUTTON_LABELS = {"A": "A", "B": "B", "1": "1", "2": "2", "+": "+", "−": "−",
                  "⌂": "Home", "↑": "↑", "↓": "↓", "←": "←", "→": "→"}
EVENTS = {f"btn:{k}": f"Knop {v}" for k, v in _BUTTON_LABELS.items()}
EVENTS.update({
    "shake": "Schudden",
    "connect": "Verbonden",
    "ir_in": "Sensorbar in beeld",
    "ir_out": "Sensorbar uit beeld",
    "ext_in": "Extensie ingeplugd",
    "battery_low": "Batterij bijna leeg",
})

ACCEL_ZERO = 512          # rustwaarde per as (10-bit)
SHAKE_LEVEL = 260         # ~2,5 g: daarboven telt het als schudden
SPEAKER_IDLE_OFF = 10     # s stilte voordat de speaker uitgaat (batterij)


class HidTransport:
    """Wiimote die macOS/Windows/Linux al gekoppeld heeft (via hidapi)."""

    def __init__(self, path):
        self.id = path
        self.dev = hid.device()
        self.dev.open_path(path)

    def write(self, data):
        self.dev.write(bytes(data) + bytes(22 - len(data)))   # vaste lengte

    def read(self, size, timeout_ms):
        return self.dev.read(size, timeout_ms)

    def close(self):
        self.dev.close()


class Wiimote:
    """Eén verbonden Wiimote; leest in een eigen thread.

    `link` is een transport met write(data), read(size, timeout_ms) en
    close(): HidTransport, of BTLink uit wiimote_bt (verbinden zonder koppelen).
    """

    def __init__(self, link, player, on_event=None):
        self.link = link
        self.path = link.id
        self.player = player
        self.on_event = on_event
        self.lock = threading.Lock()
        self.alive = True
        self.rumble = False
        # invoer
        self.buttons = set()
        self.accel = (ACCEL_ZERO,) * 3
        self.ir = []
        self.battery = None
        self.battery_low = False
        self.extension = False
        self.last_event = None            # (sleutel, tijd)
        # intern
        self.last_data = time.time()
        self.last_status = 0.0
        self._status_seen = False
        self._ir_visible = False
        self._ir_changed = 0.0
        self._last_shake = 0.0
        # speaker
        self.spk_lock = threading.Lock()
        self.spk_cfg = None
        self.spk_state = adpcm.START      # waar de ADPCM-decoder in de Wiimote staat
        self.spk_errors = 0               # foutmeldingen (0x22) op speakerdata
        self.spk_error_code = None
        self.reg_errors = 0               # geweigerde register-writes (0x16)
        self.spk_idle = 0.0
        self.play_id = 0
        self.playing = False

        self._init()
        threading.Thread(target=self._run, daemon=True).start()

    # ------------------------------------------------------------ schrijven
    def _send(self, data, delay=0.03):
        data = list(data)
        data[1] |= int(self.rumble)          # trilbit zit in elk rapport
        with self.lock:
            self.link.write(bytes(data))
        if delay:
            time.sleep(delay)

    def _write_reg(self, addr, values):
        values = list(values)
        self._send([0x16, 0x04, (addr >> 16) & 0xFF, (addr >> 8) & 0xFF,
                    addr & 0xFF, len(values)] + values + [0] * (16 - len(values)))

    def _init(self):
        self._send([0x11, PLAYER_LEDS[self.player]])
        self._send([0x13, 0x04])
        self._send([0x1A, 0x04])
        self._write_reg(0xB00030, [0x08])
        self._write_reg(0xB00000, [0, 0, 0, 0, 0, 0, 0x90, 0, 0x41])
        self._write_reg(0xB0001A, [0x40, 0x00])
        self._write_reg(0xB00033, [0x01])
        self._write_reg(0xB00030, [0x08])
        self._send([0x12, 0x04, 0x37])
        self.request_status()

    def request_status(self):
        self.last_status = time.time()
        self._send([0x15, 0x00])

    # -------------------------------------------------------------- trillen
    def set_rumble(self, on):
        self.rumble = on
        try:
            self._send([0x10, 0x00])         # trilbit wordt in _send gezet
        except (OSError, ValueError):
            self.alive = False

    def pulse(self, seconds=0.25):
        """Kort trillen zonder de huidige stand te verliezen."""
        def run():
            was = self.rumble
            self.set_rumble(True)
            time.sleep(seconds)
            self.set_rumble(was)
        threading.Thread(target=run, daemon=True).start()

    # -------------------------------------------------------------- speaker
    def play(self, data, fmt, volume=1.0):
        """Speel gecodeerde audio af; onderbreekt wat er al speelt."""
        self.play_id += 1
        threading.Thread(target=self._play, args=(self.play_id, data, fmt, volume),
                         daemon=True).start()

    def stop_sound(self):
        self.play_id += 1

    def _speaker_ready(self, fmt, volume):
        """Speaker aan en instellen (of alleen ontdempen). Geeft het volume-register."""
        f = FORMATS[fmt]
        vol = round(f["max_vol"] * max(0.0, min(1.0, volume)))
        cfg = (fmt, vol)
        if self.spk_cfg == cfg:              # staat al goed: alleen ontdempen
            self._send([0x19, 0x00])
            return vol
        d = f["divisor"]
        self._send([0x14, 0x04])             # speaker aan
        self._send([0x19, 0x04])             # dempen tijdens instellen
        self._write_reg(0xA20009, [0x01])
        self._write_reg(0xA20001, [0x08])
        self._write_reg(0xA20001, [0x00, f["code"], d & 0xFF, d >> 8, vol, 0, 0])
        self._write_reg(0xA20008, [0x01])
        self._send([0x19, 0x00])             # dempen uit
        self.spk_cfg = cfg
        self.spk_state = adpcm.START
        return vol

    def _stream(self, data, interval, stats, my_id=None, track=False):
        """Stuur audio in pakketjes van 20 bytes, in het tempo van de speaker.
        Stopt als er een ander geluid gestart is (my_id klopt niet meer).
        Met track=True wordt bijgehouden waar de ADPCM-decoder uitkomt.
        `stats` houdt bij hoe goed het tempo gehaald wordt (voor het log)."""
        t = time.perf_counter()
        max_behind = 2 * interval            # verder achter: niet inhalen met een salvo
        for i in range(0, len(data), 20):
            if (my_id is not None and my_id != self.play_id) or not self.alive:
                break
            chunk = data[i:i + 20]
            before = time.perf_counter()
            stats["late"] = max(stats["late"], before - t)
            self._send([0x18, len(chunk) << 3] + list(chunk), delay=0)
            stats["write"] = max(stats["write"], time.perf_counter() - before)
            stats["packets"] += 1
            if track:
                self.spk_state = adpcm.advance(self.spk_state, chunk)
            t += interval
            now = time.perf_counter()
            if now - t > max_behind:
                # Te ver achter. Snel achter elkaar inhalen laat de buffer in de
                # Wiimote overlopen (geweigerde pakketjes = tikken): opnieuw beginnen.
                stats["resets"] += 1
                t = now
            else:
                wait_until(t)

    def _play(self, my_id, data, fmt, volume):
        with self.spk_lock:
            if my_id != self.play_id:
                return                       # al weer vervangen
            self.playing = True
            stats = dict(packets=0, late=0.0, write=0.0, resets=0)
            errors = self.spk_errors
            try:
                vol = self._speaker_ready(fmt, volume)
                f = FORMATS[fmt]
                is_adpcm = f["kind"] == "adpcm"
                interval = 20 * (2 if is_adpcm else 1) / f["rate"]   # s per pakketje
                start = time.perf_counter()
                self._stream(data, interval, stats, my_id, track=is_adpcm)
                interrupted = my_id != self.play_id
                if is_adpcm:
                    # Klaar of onderbroken: de decoder in de Wiimote onthoudt waar
                    # hij was. Breng hem rustig naar nul, anders begint het volgende
                    # geluid scheef (vervormd, met een plop).
                    self._stream(adpcm.settle(self.spk_state, f["rate"]), interval,
                                 stats, track=True)
                secs = time.perf_counter() - start
                refused = self.spk_errors - errors
                print(f"· speaker P{self.player}: {fmt} ({f['rate']} Hz), volume 0x{vol:02X}, "
                      f"{stats['packets']} pakketjes in {secs:.2f} s = "
                      f"{stats['packets'] / max(secs, 1e-3):.0f}/s (doel {1 / interval:.0f}/s), "
                      f"max {stats['late'] * 1000:.0f} ms te laat, langste write "
                      f"{stats['write'] * 1000:.0f} ms, ingehaald {stats['resets']}x, "
                      f"foutmeldingen Wiimote {refused}"
                      f"{f' (code {self.spk_error_code})' if refused else ''}"
                      f"{', onderbroken' if interrupted else ''}", flush=True)
            except (OSError, ValueError):
                self.alive = False
            finally:
                try:
                    self._send([0x19, 0x04])         # dempen, speaker blijft warm
                except (OSError, ValueError):
                    pass
                self.spk_idle = time.time()
                self.playing = False

    def _speaker_sleep(self):
        if (self.spk_cfg and not self.playing
                and time.time() - self.spk_idle > SPEAKER_IDLE_OFF
                and self.spk_lock.acquire(blocking=False)):
            try:
                self._send([0x14, 0x00])
                self.spk_cfg = None
            finally:
                self.spk_lock.release()

    # ---------------------------------------------------------------- lezen
    def _emit(self, key):
        self.last_event = (key, time.time())
        if self.on_event:
            try:
                self.on_event(self, key)
            except Exception:  # noqa: BLE001 – een trigger mag de lezer niet stoppen
                pass

    def _run(self):
        try:
            while self.alive:
                data = self.link.read(22, 100)
                if data:
                    self.last_data = time.time()
                    self._handle(data)
                elif time.time() - self.last_data > 3:
                    break                    # niets meer gehoord: weg
                if time.time() - self.last_status > 20:
                    self.request_status()
                self._speaker_sleep()
        except (OSError, ValueError):
            pass
        finally:
            self.alive = False
            try:
                self.link.close()
            except Exception:  # noqa: BLE001
                pass

    def _handle(self, d):
        rid = d[0]
        now = time.time()
        if 0x20 <= rid <= 0x37:
            new = {n for n, (i, m) in BUTTONS.items() if d[1 + i] & m}
            for n in new - self.buttons:
                self._emit(f"btn:{n}")
            self.buttons = new

        if rid == 0x20:                       # statusrapport
            low, ext = bool(d[3] & 0x01), bool(d[3] & 0x02)
            if low and not self.battery_low:
                self._emit("battery_low")
            if ext and not self.extension and self._status_seen:
                self._emit("ext_in")
            self.battery_low, self.extension = low, ext
            self.battery = min(100, round(d[6] / 200 * 100))
            self._status_seen = True
            self._send([0x12, 0x04, 0x37])    # verplicht na status

        elif rid == 0x22:                     # bevestiging/foutmelding op een rapport
            if len(d) > 4 and d[3] == 0x18 and d[4]:
                self.spk_errors += 1          # speakerdata geweigerd (bv. te snel)
                self.spk_error_code = d[4]
            elif len(d) > 4 and d[3] == 0x16 and d[4]:
                self.reg_errors += 1          # instelling niet geschreven (bv. samplerate!)
                print(f"· P{self.player}: register-write geweigerd (code {d[4]})",
                      flush=True)

        elif rid == 0x37:
            self.accel = ((d[3] << 2) | ((d[1] >> 5) & 3),
                          (d[4] << 2) | ((d[2] >> 4) & 2),
                          (d[5] << 2) | ((d[2] >> 5) & 2))
            force = math.sqrt(sum((a - ACCEL_ZERO) ** 2 for a in self.accel))
            if force > SHAKE_LEVEL and now - self._last_shake > 0.7:
                self._last_shake = now
                self._emit("shake")

            self.ir = parse_ir(d[6:16])
            visible = bool(self.ir)
            if visible != self._ir_visible and now - self._ir_changed > 0.4:
                self._ir_visible, self._ir_changed = visible, now
                self._emit("ir_in" if visible else "ir_out")

    def close(self):
        self.stop_sound()
        if self.rumble:
            self.set_rumble(False)
        self.alive = False


def parse_ir(ir):
    pts = []
    for i in (0, 5):
        b = ir[i:i + 5]
        for x, y in ((b[0] | ((b[2] >> 4) & 3) << 8, b[1] | ((b[2] >> 6) & 3) << 8),
                     (b[3] | (b[2] & 3) << 8, b[4] | ((b[2] >> 2) & 3) << 8)):
            if x != 1023 and y != 1023:
                pts.append((x, y))
    return pts


class Manager:
    """Vindt Wiimotes en geeft ze een spelernummer.

    Twee bronnen: gekoppelde Wiimotes via hidapi (elke 2 s), en op macOS
    ook Wiimotes zónder koppelen via Bluetooth (wiimote_bt).
    """

    def __init__(self, on_event=None, use_bluetooth=True):
        self.on_event = on_event
        self.remotes = {}
        self.running = True
        self._lock = threading.Lock()
        self._reserved = set()
        self.bt = None
        self.bt_note = ""
        self.win_pairer = None
        if sys.platform == "win32":
            try:
                import wiimote_pair
                if wiimote_pair.available():
                    self.win_pairer = wiimote_pair.WindowsPairer(
                        log=lambda t: print(t, flush=True))
            except Exception as e:  # noqa: BLE001
                print(f"· koppelen niet beschikbaar: {e}", flush=True)
        if use_bluetooth:
            try:
                import wiimote_bt
                if wiimote_bt.available():
                    self.bt = wiimote_bt.Scanner(self._found)
                    self.bt.start()
                elif sys.platform == "darwin":
                    self.bt_note = wiimote_bt.unavailable_reason()
            except Exception as e:  # noqa: BLE001
                self.bt_note = f"Bluetooth-zoeken niet beschikbaar: {e}"
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while self.running:
            self.scan()
            time.sleep(2)

    def _found(self, link):
        """Nieuwe verbinding: in een eigen thread toevoegen (init duurt even)."""
        threading.Thread(target=self._add, args=(link,), daemon=True).start()

    def _add(self, link):
        with self._lock:
            free = [p for p in range(1, MAX_PLAYERS + 1)
                    if p not in self.remotes and p not in self._reserved]
            if not free:
                link.close()
                return
            player = free[0]
            self._reserved.add(player)
        w = None
        try:
            w = Wiimote(link, player, self.on_event)
        except (OSError, ValueError):
            try:
                link.close()
            except Exception:  # noqa: BLE001
                pass
        finally:
            with self._lock:
                self._reserved.discard(player)
                if w:
                    self.remotes[player] = w
        if w:
            w._emit("connect")

    def scan(self):
        for p, w in list(self.remotes.items()):
            if not w.alive:
                del self.remotes[p]
        if hid is None:
            return
        known = {w.path for w in self.remotes.values()}
        for d in hid.enumerate(NINTENDO_VID):
            if d["product_id"] not in WIIMOTE_PIDS or d["path"] in known:
                continue
            try:
                link = HidTransport(d["path"])
            except (OSError, ValueError):
                continue
            self._add(link)

    def can_pair(self):
        return bool(self.win_pairer or self.bt)

    def pair(self, method="sync"):
        """Wiimote koppelen zonder pincode te typen (Windows en macOS)."""
        if self.win_pairer:
            self.win_pairer.start(method)
        elif self.bt:
            self.bt.pair(method)

    def status(self):
        """(tekst, probleem?) voor in de interface."""
        p = self.win_pairer
        if p and p.status and (p.busy or time.time() < p.show_until):
            return p.status, p.problem
        if self.bt:
            return self.bt.status, self.bt.problem
        if self.bt_note:
            return f"zoeken zonder koppelen werkt niet: {self.bt_note}", True
        if hid is not None:
            return "druk op 1+2 om te koppelen", False
        return "hidapi ontbreekt – voer uit: pip install hidapi", True

    def connected(self):
        return [w for w in self.remotes.values() if w.alive]

    def stop(self):
        self.running = False
        for w in list(self.remotes.values()):
            w.close()
        if self.bt:
            time.sleep(0.3)                  # laat de BT-thread nog afsluiten
            self.bt.stop()
