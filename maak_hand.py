"""
Tekent de muiscursor: een grijs, wijzend handje in Wii-menu-stijl (zelf
getekend, zonder nummer). Uitvoer: beeldmateriaal/hand.png

Tk op macOS gebruikt het midden van het plaatje als klikpunt. Daarom staat
de vingertop precies in het midden van een verder doorzichtig vlak.

Gebruik:  python3 maak_hand.py
Nodig:    Pillow (alleen voor dit script, niet voor de app).
"""
import os

from PIL import Image, ImageChops, ImageDraw, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "beeldmateriaal", "hand.png")

BIG = 1024            # tekenen op groot formaat, daarna verkleinen (gladde randen)
FINAL = 128           # pixels; met 144 dpi = 64 punten (hand zelf ~32)
TILT = 18             # graden naar links gekanteld
FILL_TOP, FILL_BOTTOM = (246, 247, 248), (196, 201, 206)
LINE = (98, 105, 112)


def shape():
    """Silhouet van de hand (vingertop in het midden), plus vingerlijnen."""
    c = BIG // 2
    u = BIG / 512                     # eenheid: ontwerp op 512, schaal naar BIG
    m = Image.new("L", (BIG, BIG), 0)
    d = ImageDraw.Draw(m)

    def rr(x1, y1, x2, y2, r):
        d.rounded_rectangle([c + x1 * u, c + y1 * u, c + x2 * u, c + y2 * u],
                            radius=r * u, fill=255)
    rr(-22, 0, 22, 118, 22)                 # wijsvinger
    rr(16, 70, 56, 140, 20)                 # gebogen middelvinger
    rr(50, 80, 88, 142, 19)                 # ringvinger
    rr(82, 92, 112, 146, 15)                # pink
    rr(-30, 96, 108, 232, 42)               # handpalm
    # duim: schuin naar linksboven
    t = Image.new("L", (BIG, BIG), 0)
    ImageDraw.Draw(t).rounded_rectangle(
        [c - 78 * u, c + 104 * u, c + 10 * u, c + 154 * u], radius=25 * u, fill=255)
    t = t.rotate(-32, center=(c - 10 * u, c + 140 * u), resample=Image.BICUBIC)
    m = ImageChops.lighter(m, t)

    lines = Image.new("L", (BIG, BIG), 0)
    ld = ImageDraw.Draw(lines)
    w = int(5 * u)
    for x, y1, y2 in ((53, 100, 128), (85, 110, 132)):
        ld.line([c + x * u, c + y1 * u, c + x * u, c + y2 * u], fill=255, width=w)
    return m, lines


def render():
    mask, lines = shape()
    outline = mask.filter(ImageFilter.MaxFilter(25))          # rand eromheen
    # vulling met zacht verloop van licht (boven) naar grijs (onder)
    grad = Image.linear_gradient("L").resize((BIG, BIG))
    fill = Image.merge("RGB", [grad.point(lambda v, a=a, b=b: a + (b - a) * v / 255)
                               for a, b in zip(FILL_TOP, FILL_BOTTOM)])
    img = Image.new("RGBA", (BIG, BIG), (0, 0, 0, 0))
    shadow = outline.filter(ImageFilter.GaussianBlur(14)).point(lambda v: v * 0.35)
    img.paste((0, 0, 0, 255), (10, 16), shadow)               # zachte schaduw
    img.paste(LINE + (255,), (0, 0), outline)
    img.paste(fill, (0, 0), mask)
    shine = mask.filter(ImageFilter.MinFilter(41)).filter(ImageFilter.GaussianBlur(10))
    shine = ImageChops.multiply(shine, Image.linear_gradient("L").rotate(180)
                                .resize((BIG, BIG)).point(lambda v: v * 0.5))
    img.paste((255, 255, 255, 255), (0, 0), shine)            # glans bovenop
    img.paste(LINE + (255,), (0, 0), ImageChops.multiply(lines, mask))
    img = img.rotate(TILT, center=(BIG // 2, BIG // 2), resample=Image.BICUBIC)
    return img.resize((FINAL, FINAL), Image.LANCZOS)


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    render().save(OUT, dpi=(144, 144))
    print("opgeslagen:", OUT)


if __name__ == "__main__":
    main()
