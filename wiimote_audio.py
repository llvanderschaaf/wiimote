"""
Geluid voor de Wiimote: omzetten (ook uit video), coderen en cachen.

Omzetten gaat, in deze volgorde, met:
  1. afconvert  (ingebouwd in macOS; mp3, m4a, wav, aiff, flac, ...)
  2. avconvert  (ingebouwd in macOS; haalt het geluid uit mp4/mov-video)
  3. ffmpeg     (als die geïnstalleerd is; kan zo'n beetje alles)
  4. Python     (alleen .wav)
Omgezette bestanden komen in een verborgen map (.cache) voor hergebruik.
"""
import array
import hashlib
import math
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import wave

from wiimote_core import FORMATS

AUDIO_EXT = {".wav", ".aif", ".aiff", ".aifc", ".mp3", ".m4a", ".aac", ".caf",
             ".flac", ".ogg", ".opus", ".wma"}
VIDEO_EXT = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi"}
MEDIA_EXT = AUDIO_EXT | VIDEO_EXT

# ------------------------------------------------------------------ coderen
_YAMAHA_DIFF = [1, 3, 5, 7, 9, 11, 13, 15, -1, -3, -5, -7, -9, -11, -13, -15]
_YAMAHA_SCALE = [230, 230, 230, 230, 307, 409, 512, 614] * 2


def encode_adpcm(samples):
    """16-bit samples -> Yamaha 4-bit ADPCM (hoge nibble eerst)."""
    pred, step = 0, 127
    nibbles = []
    for s in samples:
        delta = s - pred
        n = min(7, abs(delta) * 4 // step) + (8 if delta < 0 else 0)
        pred = max(-32768, min(32767, pred + int(step * _YAMAHA_DIFF[n] / 8)))
        step = max(127, min(24576, (step * _YAMAHA_SCALE[n]) >> 8))
        nibbles.append(n)
    if len(nibbles) % 2:
        nibbles.append(0)
    return bytes((nibbles[i] << 4) | nibbles[i + 1]
                 for i in range(0, len(nibbles), 2))


def encode_pcm8(samples):
    return bytes((s >> 8) & 0xFF for s in samples)


def encode(samples, fmt):
    f = FORMATS[fmt]
    return encode_adpcm(samples) if f["kind"] == "adpcm" else encode_pcm8(samples)


def duration(data, fmt):
    f = FORMATS[fmt]
    return len(data) * (2 if f["kind"] == "adpcm" else 1) / f["rate"]


def beep_samples(rate):
    """Twee korte piepjes om een Wiimote terug te vinden."""
    out = []
    for freq, dur in ((660, 0.15), (0, 0.08), (990, 0.25)):
        n = int(rate * dur)
        out += [int(28000 * math.sin(2 * math.pi * freq * i / rate)) for i in range(n)]
    return out

# ----------------------------------------------------------------- omzetten


def _run(cmd):
    subprocess.run(cmd, check=True, capture_output=True, timeout=600)


def _why(tool, e):
    if isinstance(e, subprocess.CalledProcessError):
        msg = (e.stderr or b"").decode(errors="ignore").strip().splitlines()
        return f"{tool}: {msg[-1] if msg else 'mislukt'}"
    return f"{tool}: {e}"


def to_wav(src, rate, dst):
    """Audio of video -> mono 16-bit WAV op `rate` Hz."""
    errors = []
    if shutil.which("afconvert"):
        try:
            _run(["afconvert", "-f", "WAVE", "-d", f"LEI16@{rate}", "-c", "1", src, dst])
            return
        except Exception as e:  # noqa: BLE001
            errors.append(_why("afconvert", e))
    if shutil.which("avconvert"):           # geluidsspoor uit video halen
        tmp = dst + ".m4a"
        try:
            _run(["avconvert", "--source", src, "--output", tmp,
                  "--preset", "PresetAppleM4A"])
            _run(["afconvert", "-f", "WAVE", "-d", f"LEI16@{rate}", "-c", "1", tmp, dst])
            return
        except Exception as e:  # noqa: BLE001
            errors.append(_why("avconvert", e))
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    if shutil.which("ffmpeg"):
        try:
            _run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-vn",
                  "-ac", "1", "-ar", str(rate), "-sample_fmt", "s16", dst])
            return
        except Exception as e:  # noqa: BLE001
            errors.append(_why("ffmpeg", e))
    if src.lower().endswith(".wav"):
        shutil.copyfile(src, dst)
        return
    raise RuntimeError("; ".join(errors) or "geen omzetter gevonden voor dit bestand")


def read_wav(path, rate):
    """WAV -> mono 16-bit samples op `rate` Hz (lineair hersampeld)."""
    with wave.open(path, "rb") as w:
        ch, width, src_rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
        raw = w.readframes(w.getnframes())
    if width == 2:
        data = array.array("h", raw)
    elif width == 1:
        data = array.array("h", ((b - 128) << 8 for b in raw))
    else:
        raise ValueError("alleen 8- of 16-bit WAV wordt ondersteund")
    if ch == 1:
        mono = list(data)
    else:
        mono = [sum(data[i:i + ch]) // ch for i in range(0, len(data) - ch + 1, ch)]
    if src_rate != rate and mono:
        ratio = src_rate / rate
        res = []
        for i in range(int(len(mono) / ratio)):
            pos = i * ratio
            j = int(pos)
            a = mono[j]
            b = mono[j + 1] if j + 1 < len(mono) else a
            res.append(int(a + (b - a) * (pos - j)))
        mono = res
    return mono


def load_samples(path, rate):
    """Elk audio- of videobestand -> mono samples, zo luid mogelijk."""
    fd, tmp = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    try:
        to_wav(path, rate, tmp)
        samples = read_wav(tmp, rate)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    if not samples:
        raise RuntimeError("geen geluid gevonden in dit bestand")
    peak = max(abs(s) for s in samples)
    if peak:
        gain = 30000 / peak                  # lo-fi: maximaal volume
        samples = [int(s * gain) for s in samples]
    return samples

# --------------------------------------------------------------- bibliotheek


class Library:
    """De map met geluiden, met omzetten op de achtergrond en een cache."""

    def __init__(self, folder, cache_dir, fmt, on_change=None):
        self.folder, self.cache_dir, self.fmt = folder, cache_dir, fmt
        self.on_change = on_change or (lambda: None)
        os.makedirs(folder, exist_ok=True)
        os.makedirs(cache_dir, exist_ok=True)
        self.names = []
        self.items = {}          # naam -> {"status": wait|busy|ok|error, ...}
        self._sig = None
        self._q = queue.Queue()
        self._convert_lock = threading.Lock()
        threading.Thread(target=self._worker, daemon=True).start()
        self.refresh()

    def path(self, name):
        return os.path.join(self.folder, name)

    def _scan(self):
        try:
            entries = os.listdir(self.folder)
        except OSError:
            return []
        out = []
        for n in entries:
            p = self.path(n)
            if (not n.startswith(".") and os.path.splitext(n)[1].lower() in MEDIA_EXT
                    and os.path.isfile(p)):
                st = os.stat(p)
                out.append((n, st.st_size, st.st_mtime_ns))
        return sorted(out, key=lambda t: t[0].lower())

    def cache_file(self, name, fmt):
        st = os.stat(self.path(name))
        key = f"{name}|{st.st_size}|{st.st_mtime_ns}|{fmt}"
        return os.path.join(self.cache_dir, hashlib.sha1(key.encode()).hexdigest() + ".bin")

    def cached(self, name, fmt):
        try:
            with open(self.cache_file(name, fmt), "rb") as f:
                return f.read()
        except OSError:
            return None

    def get(self, name, fmt):
        """Gecodeerde audio; zet om (en cachet) als dat nog niet gebeurd is."""
        data = self.cached(name, fmt)
        if data is not None:
            return data
        with self._convert_lock:
            data = self.cached(name, fmt)
            if data is not None:
                return data
            data = encode(load_samples(self.path(name), FORMATS[fmt]["rate"]), fmt)
            target = self.cache_file(name, fmt)
            with open(target + ".tmp", "wb") as f:
                f.write(data)
            os.replace(target + ".tmp", target)
            return data

    def set_format(self, fmt):
        self.fmt = fmt
        self.refresh(force=True)

    def refresh(self, force=False):
        """Map opnieuw bekijken. Geeft True als de lijst veranderd is."""
        sig = self._scan()
        if sig == self._sig and not force:
            return False
        self._sig = sig
        self.names = [n for n, _, _ in sig]
        valid = set()
        for n in self.names:
            try:
                for fm in FORMATS:
                    valid.add(os.path.basename(self.cache_file(n, fm)))
                target = self.cache_file(n, self.fmt)
            except OSError:
                continue
            if os.path.exists(target):
                secs = os.path.getsize(target) * (
                    2 if FORMATS[self.fmt]["kind"] == "adpcm" else 1) / FORMATS[self.fmt]["rate"]
                self.items[n] = {"status": "ok", "secs": secs}
            else:
                self.items[n] = {"status": "wait"}
                self._q.put((n, self.fmt))
        for n in list(self.items):
            if n not in self.names:
                del self.items[n]
        for f in os.listdir(self.cache_dir):            # oude cache opruimen
            if f.endswith(".bin") and f not in valid:
                try:
                    os.remove(os.path.join(self.cache_dir, f))
                except OSError:
                    pass
        return True

    def _worker(self):
        while True:
            name, fmt = self._q.get()
            if fmt != self.fmt or name not in self.names:
                continue
            self.items[name] = {"status": "busy"}
            self.on_change()
            try:
                data = self.get(name, fmt)
                if fmt == self.fmt:
                    self.items[name] = {"status": "ok", "secs": duration(data, fmt)}
            except Exception as e:  # noqa: BLE001
                self.items[name] = {"status": "error", "error": str(e)}
            self.on_change()

    def add_files(self, paths):
        """Kopieer bestanden naar de map. Geeft (toegevoegd, overgeslagen)."""
        added, skipped = [], []
        for p in paths:
            name = os.path.basename(p)
            base, ext = os.path.splitext(name)
            if not os.path.isfile(p) or ext.lower() not in MEDIA_EXT:
                skipped.append(name)
                continue
            dest = self.path(name)
            if os.path.abspath(p) == os.path.abspath(dest):
                continue
            i = 2
            while os.path.exists(dest):
                dest = self.path(f"{base} {i}{ext}")
                i += 1
            shutil.copy2(p, dest)
            added.append(os.path.basename(dest))
        return added, skipped
