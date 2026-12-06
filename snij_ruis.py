"""
Maakt de ruis-animaties voor lege tegels uit de originele GIF
(beeldmateriaal/Wii-Channel-Static-Empty-Channel.gif):

1. Per beeld het logo wegwerken: het stuk met het logo wordt overplakt met
   een stuk ruis van dezelfde regels ernaast (zachte randen, zodat de
   horizontale strepen doorlopen).
2. Een schoon rechthoekig stuk uitsnijden (zonder de vervaagde randen).
3. Dat stuk per schaal vergroten en stapelen tot de tegelmaat (niet
   gespiegeld; elk stuk uit een ander beeld, zachte naden). De GIF is
   rechthoekig: de app snijdt bij naar de tegelmaat en rondt de hoeken af.
   Zo kan elk formaat ook voor iets kleinere schermen gebruikt worden.

Gebruik:  python3 snij_ruis.py              (alle schalen)
          python3 snij_ruis.py 1.0 --uit map  (één schaal, andere uitvoermap)
Nodig:    numpy en Pillow (alleen voor dit script, niet voor de app).
"""
import os
import sys

import numpy as np
from PIL import Image, ImageSequence

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "beeldmateriaal", "Wii-Channel-Static-Empty-Channel.gif")
OUT = os.path.join(HERE, "beeldmateriaal")

TILE_W, TILE_H, RADIUS = 250, 555, 26          # moet kloppen met Card in wiimote_hub.py
SCALES = [1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0]

LOGO = (160, 150, 312, 232)       # x1, y1, x2, y2: gebied met het logo (+ marge)
PATCH_DX = 152                    # bron: zelfde regels, 152 px naar rechts
FEATHER = 14                      # zachte overgang aan de randen van de plak
CLEAN = (24, 86, 452, 280)        # schoon stuk zonder vervaagde randen
OVERLAP = 14                      # rijen waarover gestapelde stukken in elkaar overlopen
TIME_SHIFT = 29                   # elk gestapeld stuk komt uit een ander beeld
TREND_SIGMA = 20                  # verloop (donker boven, licht onder) gladstrijken


def load_frames():
    im = Image.open(SRC)
    frames, durations = [], []
    for f in ImageSequence.Iterator(im):
        frames.append(np.asarray(f.convert("RGB"), dtype=np.float32))
        durations.append(f.info.get("duration", 30))
    return frames, durations


def remove_logo(a):
    x1, y1, x2, y2 = LOGO
    src = a[y1:y2, x1 + PATCH_DX:x2 + PATCH_DX]
    h, w = y2 - y1, x2 - x1
    # gewicht 1 in het midden, zacht aflopend naar de randen
    ry = np.minimum(np.arange(h) + 1, h - np.arange(h)) / FEATHER
    rx = np.minimum(np.arange(w) + 1, w - np.arange(w)) / FEATHER
    wgt = np.clip(np.minimum.outer(ry, rx), 0, 1)[..., None]
    out = a.copy()
    out[y1:y2, x1:x2] = a[y1:y2, x1:x2] * (1 - wgt) + src * wgt
    return out


def clean_patch(a):
    x1, y1, x2, y2 = CLEAN
    return a[y1:y2, x1:x2]


def remove_trend(patches):
    """Haal het trage verloop van boven naar onder weg (gemeten over alle
    beelden), zodat herhaalde stukken naadloos op elkaar aansluiten. De
    strepen zelf blijven staan."""
    prof = np.mean([p.mean(axis=(1, 2)) for p in patches], axis=0)
    n = len(prof)
    k = np.exp(-0.5 * (np.arange(-3 * TREND_SIGMA, 3 * TREND_SIGMA + 1) / TREND_SIGMA) ** 2)
    padded = np.pad(prof, 3 * TREND_SIGMA, mode="reflect")
    trend = np.convolve(padded, k / k.sum(), mode="same")[3 * TREND_SIGMA:3 * TREND_SIGMA + n]
    corr = (prof.mean() - trend)[:, None, None]
    return [p + corr for p in patches]


def fill_tile(patches, i, w, h, overlap):
    """Stapel stukken ruis tot w x h, zonder spiegelen. Elk stuk komt uit een
    ander moment van de animatie en een ander deel van de breedte, zodat de
    herhaling niet opvalt; de naden lopen zacht in elkaar over."""
    n = len(patches)
    ph, pw = patches[0].shape[:2]
    out = np.zeros((h + ph, w, 3), np.float32)
    acc = np.zeros((h + ph, 1, 1), np.float32)
    ramp = np.linspace(0, 1, overlap + 2)[1:-1]
    y = k = 0
    while y < h:
        p = patches[(i + k * TIME_SHIFT) % n]
        x0 = (k * 89) % (pw - w + 1) if pw > w else 0
        piece = p[:, x0:x0 + w]
        wgt = np.ones(ph, np.float32)
        if k:
            wgt[:overlap] = ramp                       # zacht beginnen
        wgt[-overlap:] = np.minimum(wgt[-overlap:], ramp[::-1])
        out[y:y + ph] += piece * wgt[:, None, None]
        acc[y:y + ph] += wgt[:, None, None]
        y += ph - overlap
        k += 1
    return out[:h] / np.maximum(acc[:h], 1e-6)


def build(frames, durations, s, out_dir, name=None):
    w, h = round(TILE_W * s), round(TILE_H * s)
    tiles = []
    patches = remove_trend([clean_patch(remove_logo(a)) for a in frames])
    if s != 1.0:
        ph, pw = patches[0].shape[:2]
        patches = [np.asarray(Image.fromarray(np.clip(p, 0, 255).astype(np.uint8))
                              .resize((round(pw * s), round(ph * s)), Image.BICUBIC),
                              dtype=np.float32) for p in patches]
    for i in range(len(patches)):
        tile = fill_tile(patches, i, w, h, round(OVERLAP * s))
        tiles.append(np.clip(tile, 0, 255).astype(np.uint8))
    # één gedeeld palet (index 0 wordt niet gebruikt)
    sample = Image.fromarray(np.concatenate(tiles[::8], 0))
    pal_img = sample.quantize(colors=255, method=Image.Quantize.MEDIANCUT)
    pal = pal_img.getpalette()[:255 * 3]
    out = []
    for t in tiles:
        q = Image.fromarray(t).quantize(palette=_shift(pal), dither=Image.Dither.NONE)
        idx = np.asarray(q, dtype=np.uint8) + 1               # 1..255
        p = Image.fromarray(idx, mode="P")
        p.putpalette([255, 0, 255] + pal)
        out.append(p)
    path = os.path.join(out_dir, name or f"ruis_{round(s * 100)}.gif")
    out[0].save(path, save_all=True, append_images=out[1:], duration=durations,
                loop=0, disposal=1, optimize=False)
    return path, w, h, len(out)


def _shift(pal):
    p = Image.new("P", (1, 1))
    p.putpalette(pal + [0, 0, 0] * (256 - len(pal) // 3))
    return p


def main():
    args = sys.argv[1:]
    out_dir = OUT
    if "--uit" in args:
        i = args.index("--uit")
        out_dir = args[i + 1]
        del args[i:i + 2]
    scales = [float(a) for a in args] or SCALES
    os.makedirs(out_dir, exist_ok=True)
    frames, durations = load_frames()
    for s in scales:
        path, w, h, n = build(frames, durations, s, out_dir)
        print(f"{os.path.basename(path)}: {w}x{h}, {n} beelden, "
              f"{os.path.getsize(path) // 1024} kB")


if __name__ == "__main__":
    main()
