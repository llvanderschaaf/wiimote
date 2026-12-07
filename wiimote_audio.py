"""
Geluid voor de Wiimote: omzetten (ook uit video), klaarmaken voor het
speakertje (bas eruit, comprimeren), coderen en cachen.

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

import wiimote_adpcm as adpcm
from wiimote_core import FORMATS

AUDIO_EXT = {".wav", ".aif", ".aiff", ".aifc", ".mp3", ".m4a", ".aac", ".caf",
             ".flac", ".ogg", ".opus", ".wma"}
VIDEO_EXT = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi"}
MEDIA_EXT = AUDIO_EXT | VIDEO_EXT

CODEC_VERSION = 4          # ophogen als omzetten/coderen verandert: cache wordt vernieuwd

# Het speakertje speelt vrijwel niets onder ~350 Hz: dat weghalen geeft ruimte aan
# de rest. Daarna zacht comprimeren, zodat de stillere stukken luider klinken.
# Let op: te hard comprimeren maakt van alles een "blokgolf" en dat klinkt krakerig.
HIGHPASS_HZ = 300
PRESENCE_HZ, PRESENCE_DB, PRESENCE_Q = 1000, 4.0, 1.0   # lichte boost: daar is hij het luidst
COMP_THRESHOLD_DB = -20    # ten opzichte van de piek
COMP_RATIO = 4
COMP_ATTACK = 0.003        # s; 0 = direct, maar dat vervormt elke golf (kraak)
COMP_RELEASE = 0.12        # s
PEAK = 26000               # doelpiek; ruimte laten zodat de ADPCM-decoder niet afkapt
# Bewerking: "Speaker-klaar" = bas eruit + compressor + zo luid mogelijk;
# "Ruw" = alleen omzetten naar mono op de juiste samplerate, verder niets.
PROCESSING = ("Speaker-klaar", "Ruw")
INTERMEDIATE = 8           # omzetters leveren rate*8 Hz, daarna zelf netjes omlaag
FADE_IN, FADE_OUT = 0.005, 0.010   # s, tegen tikken aan begin en eind

# ------------------------------------------------------------------ coderen


def encode_adpcm(samples):
    """16-bit samples -> Yamaha 4-bit ADPCM (trellis: zoekt over meerdere samples)."""
    return adpcm.pack(adpcm.encode_trellis(samples)[0])


def encode_pcm8(samples):
    """16-bit -> 8-bit signed, afgerond i.p.v. afgekapt (minder ruis/brom)."""
    return bytes(max(-128, min(127, (s + 128) >> 8)) & 0xFF for s in samples)


def fade(samples, rate):
    """Kort in- en uitfaden, zodat begin en eind niet tikken."""
    out = list(samples)
    n_in = min(len(out) // 2, int(rate * FADE_IN))
    n_out = min(len(out) // 2, int(rate * FADE_OUT))
    for i in range(n_in):
        out[i] = int(out[i] * i / n_in)
    for i in range(n_out):
        out[-1 - i] = int(out[-1 - i] * i / n_out)
    return out


def encode(samples, fmt):
    f = FORMATS[fmt]
    samples = fade(samples, f["rate"])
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
    """Audio of video -> mono 16-bit WAV op `rate` Hz (de .wav-terugval houdt
    de eigen samplerate; read_wav zet die dan om)."""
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
        mono = resample(mono, src_rate, rate)
    return mono


def resample(x, src_rate, rate, zeros=12):
    """Hersamplen met een venster-sinc (Blackman). Filtert eerst alles boven
    ~45% van de nieuwe samplerate weg; lineair interpoleren deed dat niet,
    waardoor hoge tonen als valse, krakerige tonen terugkwamen (aliasing)."""
    ratio = src_rate / rate
    cutoff = 0.45 * min(1.0, 1 / ratio)          # in cycli per bron-sample
    half = int(math.ceil(zeros / (2 * cutoff)))   # kernbreedte in bron-samples
    n = len(x)
    # vaste kern per fractie (256 stapjes), zodat het snel blijft
    phases = 256
    kernels = []
    for ph in range(phases):
        frac = ph / phases
        k = []
        for t in range(-half + 1, half + 1):
            d = t - frac
            arg = 2 * cutoff * d
            sinc = 1.0 if arg == 0 else math.sin(math.pi * arg) / (math.pi * arg)
            w = d / half
            win = 0.42 + 0.5 * math.cos(math.pi * w) + 0.08 * math.cos(2 * math.pi * w) \
                if abs(w) < 1 else 0.0
            k.append(2 * cutoff * sinc * win)
        kernels.append(k)
    out = []
    for i in range(int(n / ratio)):
        pos = i * ratio
        j = int(pos)
        k = kernels[min(phases - 1, int((pos - j) * phases))]
        lo = j - half + 1
        acc = 0.0
        if lo >= 0 and j + half < n:
            seg = x[lo:j + half + 1]
            for a, b in zip(seg, k):
                acc += a * b
        else:
            for m, c in enumerate(k):
                idx = lo + m
                if 0 <= idx < n:
                    acc += x[idx] * c
        out.append(int(round(acc)))
    return out


def _biquad_highpass(x, rate, freq, q):
    w0 = 2 * math.pi * freq / rate
    cw, alpha = math.cos(w0), math.sin(w0) / (2 * q)
    a0 = 1 + alpha
    b0 = b2 = (1 + cw) / 2 / a0
    b1 = -(1 + cw) / a0
    a1, a2 = -2 * cw / a0, (1 - alpha) / a0
    x1 = x2 = y1 = y2 = 0.0
    out = []
    for s in x:
        y = b0 * s + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        x2, x1, y2, y1 = x1, s, y1, y
        out.append(y)
    return out


def highpass(x, rate, freq=HIGHPASS_HZ):
    """Hoogdoorlaatfilter, 4e-orde Butterworth (twee biquads)."""
    if freq >= rate / 2:
        return x
    for q in (0.5412, 1.3066):
        x = _biquad_highpass(x, rate, freq, q)
    return x


def peaking(x, rate, freq=PRESENCE_HZ, db=PRESENCE_DB, q=PRESENCE_Q):
    """Piek-EQ (RBJ-biquad): `db` erbij rond `freq`. Bij een lage samplerate
    schuift de piek mee omlaag (max 40% van de samplerate)."""
    freq = min(freq, 0.4 * rate)
    a = 10 ** (db / 40)
    w0 = 2 * math.pi * freq / rate
    cw, alpha = math.cos(w0), math.sin(w0) / (2 * q)
    a0 = 1 + alpha / a
    b0, b1, b2 = (1 + alpha * a) / a0, -2 * cw / a0, (1 - alpha * a) / a0
    a1, a2 = -2 * cw / a0, (1 - alpha / a) / a0
    x1 = x2 = y1 = y2 = 0.0
    out = []
    for s in x:
        y = b0 * s + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        x2, x1, y2, y1 = x1, s, y1, y
        out.append(y)
    return out


def compress(x, rate):
    """Compressor: boven de drempel wordt het niveau COMP_RATIO keer zo klein.
    Werkt vooruitkijkend: de versterking zakt al in vóór een piek en verandert
    geleidelijk (COMP_ATTACK), dus geen uitschieters én geen versterking die
    binnen één golf op en neer springt (dat gaf de krakerige vervorming)."""
    peak = max((abs(s) for s in x), default=0)
    if not peak:
        return x
    thr = peak * 10 ** (COMP_THRESHOLD_DB / 20)
    rel = math.exp(-1 / (COMP_RELEASE * rate))
    power = 1 - 1 / COMP_RATIO
    env, gain = 0.0, []
    for s in x:
        env = max(abs(s), env * rel)
        gain.append((thr / env) ** power if env > thr else 1.0)
    n, look = len(x), max(1, int(COMP_ATTACK * rate))
    low = [min(gain[i:i + look + 1]) for i in range(n)]        # alvast omlaag
    out, acc = [], float(look)                                  # vóór het begin: 1.0
    for i in range(n):                                          # glad maken
        acc += low[i] - (low[i - look] if i >= look else 1.0)
        out.append(x[i] * acc / look)
    return out


def speaker_ready(samples, rate):
    """Klaarmaken voor het speakertje: bas eruit, middentonen iets erbij,
    comprimeren, zo luid mogelijk."""
    x = compress(peaking(highpass(samples, rate), rate), rate)
    peak = max((abs(s) for s in x), default=0)
    gain = PEAK / peak if peak else 0
    return [int(round(s * gain)) for s in x]


def load_samples(path, rate, processing=PROCESSING[0]):
    """Elk audio- of videobestand -> mono samples (bewerkt of ruw)."""
    fd, tmp = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    try:
        to_wav(path, rate * INTERMEDIATE, tmp)
        samples = read_wav(tmp, rate)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    if not samples:
        raise RuntimeError("geen geluid gevonden in dit bestand")
    if processing == "Ruw":
        return [max(-32768, min(32767, s)) for s in samples]
    return speaker_ready(samples, rate)

# --------------------------------------------------------------- bibliotheek


class Library:
    """De map met geluiden, met omzetten op de achtergrond en een cache."""

    def __init__(self, folder, cache_dir, fmt, on_change=None,
                 processing=PROCESSING[0]):
        self.folder, self.cache_dir, self.fmt = folder, cache_dir, fmt
        self.processing = processing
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
        key = (f"{name}|{st.st_size}|{st.st_mtime_ns}|{fmt}|{FORMATS[fmt]['rate']}"
               f"|v{CODEC_VERSION}")
        if self.processing != PROCESSING[0]:
            key += f"|{self.processing}"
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
            data = encode(load_samples(self.path(name), FORMATS[fmt]["rate"],
                                       self.processing), fmt)
            target = self.cache_file(name, fmt)
            with open(target + ".tmp", "wb") as f:
                f.write(data)
            os.replace(target + ".tmp", target)
            return data

    def set_format(self, fmt):
        self.fmt = fmt
        self.refresh(force=True)

    def set_processing(self, processing):
        self.processing = processing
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
