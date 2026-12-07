"""
Maakt de muiscursor beeldmateriaal/hand.png uit beeldmateriaal/hand_bron.png:

1. Het cijfer (blauw) weghalen: die pixels worden per regel opgevuld met de
   vulkleur links en rechts ervan (de vulling verloopt alleen van boven naar
   onder, dus dat valt niet op).
2. Zwart-wit maken (grijstinten, doorzichtigheid en schaduw blijven).
3. Verkleinen en zo plaatsen dat de vingertop precies in het midden staat:
   Tk op macOS gebruikt het midden van het plaatje als klikpunt.

Gebruik:  python3 maak_hand.py
Nodig:    numpy en Pillow (alleen voor dit script, niet voor de app).
"""
import os

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "beeldmateriaal", "hand_bron.png")
OUT = os.path.join(HERE, "beeldmateriaal", "hand.png")

DIGIT_BOX = (168, 132, 210, 156)   # y1, x1, y2, x2: gebied waar het cijfer staat
HAND_PX = 80                       # hoogte van de hand in pixels (144 dpi = 40 punten)


def remove_digit(rgba):
    a = rgba.astype(np.float32)
    r, g, b, al = a[..., 0], a[..., 1], a[..., 2], a[..., 3]
    y1, x1, y2, x2 = DIGIT_BOX
    box = np.zeros(r.shape, bool)
    box[y1:y2, x1:x2] = True
    # cijfer = blauw (weinig rood), maar niet de zwarte rand
    digit = box & (al > 0) & (r < 196) & (b > 200)
    grow = digit.copy()                                     # 1 px marge (zachte rand)
    grow[1:] |= digit[:-1]; grow[:-1] |= digit[1:]
    grow[:, 1:] |= digit[:, :-1]; grow[:, :-1] |= digit[:, 1:]
    digit = grow & box & (al > 0) & (np.maximum(np.maximum(r, g), b) > 120)   # geen zwarte rand
    out = a.copy()
    for y in np.where(digit.any(1))[0]:
        xs = np.where(digit[y])[0]
        left, right = xs.min() - 1, xs.max() + 1
        for c in range(3):
            lv, rv = a[y, left, c], a[y, right, c]
            out[y, xs, c] = lv + (rv - lv) * (xs - left) / max(1, right - left)
    return out.astype(np.uint8), int(digit.sum())


def to_gray(rgba):
    a = rgba.astype(np.float32)
    lum = 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]
    # licht verloop iets duidelijker houden: lichtblauw -> lichtgrijs
    lum = np.clip(255 - (255 - lum) * 1.6, 0, 255)
    out = np.empty_like(a)
    out[..., 0] = out[..., 1] = out[..., 2] = lum
    out[..., 3] = a[..., 3]
    return out.astype(np.uint8)


def main():
    src = np.asarray(Image.open(SRC).convert("RGBA"))
    clean, n = remove_digit(src)
    gray = Image.fromarray(to_gray(clean), "RGBA")
    x1, y1, x2, y2 = gray.getbbox()
    hand = gray.crop((x1, y1, x2, y2))
    # vingertop: midden van de bovenste ondoorzichtige pixels
    alpha = np.asarray(hand)[..., 3]
    top = np.where(alpha[2] > 128)[0]
    tip_x = (top.min() + top.max()) / 2
    k = HAND_PX / hand.height
    hand = hand.resize((round(hand.width * k), HAND_PX), Image.LANCZOS)
    tip_x *= k
    side = 2 * max(HAND_PX, hand.width)
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.alpha_composite(hand, (round(side / 2 - tip_x), side // 2 - 1))
    canvas.save(OUT, dpi=(144, 144))
    print(f"cijfer weggehaald ({n} px), opgeslagen: {OUT}")


if __name__ == "__main__":
    main()
