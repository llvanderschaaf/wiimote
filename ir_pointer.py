"""IR-beeld van de Wiimote omzetten naar 4 getallen.

    x, y      : plek op het scherm, 0..1 (0,0 = linksboven, 1,1 = rechtsonder;
                buiten het scherm wijzen geeft waarden < 0 of > 1)
    roll      : verdraaiing in graden, 0 = Wiimote rechtop ("noord"),
                positief = met de klok mee (gezien van achter de Wiimote),
                bereik -180..180
    distance  : afstand tot de sensorbar in meter

Gebruik:
    tracker = IRPointer()
    p = tracker.update(w.ir, w.accel)      # w = wiimote_core.Wiimote
    if p.valid:
        px, py = p.to_pixels(1920, 1080)

Achtergrond (wiibrew, marcan):
  - Camera geeft punten 0..1023 x 0..767, oorsprong LINKSONDER van het beeld
    (= Wiimote wijst naar rechtsboven). Dus: scherm-x = 1 - x/1024 (gespiegeld),
    scherm-y = y/768 (y van het beeld loopt omhoog, op het scherm omlaag).
  - Kijkhoek ongeveer 33 x 23 graden.
  - Sensorbar: 2 groepjes leds, ~20 cm hart-op-hart (marcan meet 19,5 cm).
  - Draait de Wiimote met de klok mee, dan draait het beeld tegen de klok in.
    De hoek tussen de twee punten geeft de rol, maar alleen op 180 graden na:
    de versnellingsmeter (zwaartekracht) zegt welke kant boven is.
"""

import math
from dataclasses import dataclass

CAM_W, CAM_H = 1024, 768
FOV_H = 33.0                 # graden, horizontaal (gemeten, kan per Wiimote iets verschillen)
BAR_WIDTH = 0.20             # meter tussen de twee led-groepjes
ACCEL_ZERO = 512             # rustwaarde per as (10-bit); beter: kalibratie uit EEPROM
ACCEL_1G = 104               # ongeveer 1 g in ruwe stappen (alleen voor de zekerheidscheck)
# Teken van de x-as van de versnellingsmeter. Aanname: +X wijst naar de LINKERkant
# van de Wiimote, dus met de klok mee draaien geeft positieve x. Klopt de rol
# 180 graden verkeerd bij omdraaien, zet dit dan op -1. (Nog niet getest op echte hardware.)
ACCEL_X_SIGN = 1

FOCAL = (CAM_W / 2) / math.tan(math.radians(FOV_H / 2))   # brandpuntsafstand in pixels (~1728)
MIN_SEP = 8                  # px: twee punten dichter bij elkaar = waarschijnlijk één bron
SINGLE_TIMEOUT = 1.0         # s: zo lang mag 1 punt nog een schatting geven


def _wrap180(a):
    return (a + 180.0) % 360.0 - 180.0


def _diff180(a, b):
    """Kleinste hoekverschil, maar 'mod 180' (een lijn heeft geen richting)."""
    d = (a - b) % 180.0
    return min(d, 180.0 - d)


@dataclass
class Pointer:
    x: float = 0.5
    y: float = 0.5
    roll: float = 0.0
    distance: float = 0.0
    points: int = 0          # hoeveel IR-punten zichtbaar waren
    valid: bool = False      # False = geen bruikbare meting (waarden = laatste bekende)
    estimated: bool = False  # True = geschat uit 1 punt

    def to_pixels(self, width, height, clamp=True):
        x, y = self.x * width, self.y * height
        if clamp:
            x, y = min(max(x, 0), width - 1), min(max(y, 0), height - 1)
        return x, y

    def as_tuple(self):
        return self.x, self.y, self.roll, self.distance


def accel_roll(accel, zero=ACCEL_ZERO):
    """Rol uit de zwaartekracht, of None als die niet betrouwbaar is
    (Wiimote recht omhoog/omlaag, of hard bewogen)."""
    if not accel:
        return None
    ax = (accel[0] - zero) * ACCEL_X_SIGN
    az = accel[2] - zero
    side = math.hypot(ax, az)
    total = math.sqrt(ax * ax + az * az + (accel[1] - zero) ** 2)
    if side < 0.4 * ACCEL_1G or not (0.6 * ACCEL_1G < total < 1.5 * ACCEL_1G):
        return None
    return math.degrees(math.atan2(ax, az))


class IRPointer:
    """Houdt de toestand bij tussen metingen (vorige rol, vorige punten)."""

    def __init__(self, bar_width=BAR_WIDTH, fov_h=FOV_H, gain=1.0,
                 y_offset=0.0, smoothing=0.0, accel_zero=ACCEL_ZERO):
        self.focal = (CAM_W / 2) / math.tan(math.radians(fov_h / 2))
        self.bar_width = bar_width
        self.gain = gain              # >1 = minder bewegen voor hetzelfde stuk scherm
        self.y_offset = y_offset      # bv. +0.5 als de sensorbar ONDER de tv staat
        self.smoothing = smoothing    # 0 = geen, 0.8 = erg glad (maar trager)
        self.accel_zero = accel_zero
        self.last = Pointer()
        self._dots = None             # (links, rechts) in camerabeeld, rol-volgorde
        self._last_pair_time = -1e9

    # ------------------------------------------------------------ hoofdfunctie

    def update(self, points, accel=None, now=None):
        import time
        now = time.monotonic() if now is None else now
        pts = [(float(x), float(y)) for x, y in points or []]
        g_roll = accel_roll(accel, self.accel_zero)
        guess = g_roll if g_roll is not None else self.last.roll

        if len(pts) >= 2:
            a, b = self._pick_pair(pts, guess)
            res = self._from_pair(a, b, g_roll)
            self._last_pair_time = now
        elif len(pts) == 1 and self._dots and now - self._last_pair_time < SINGLE_TIMEOUT:
            res = self._from_single(pts[0], g_roll)
        else:
            res = Pointer(*self.last.as_tuple(), points=len(pts), valid=False)
            self.last = res
            return res

        res.points = len(pts)
        if self.smoothing and self.last.valid:
            k = self.smoothing
            res.x = k * self.last.x + (1 - k) * res.x
            res.y = k * self.last.y + (1 - k) * res.y
            res.distance = k * self.last.distance + (1 - k) * res.distance
            res.roll = _wrap180(self.last.roll + (1 - k) * _wrap180(res.roll - self.last.roll))
        self.last = res
        return res

    # ------------------------------------------------------------ onderdelen

    def _pick_pair(self, pts, guess):
        """Bij meer dan 2 punten (weerkaatsing, lamp): kies het paar dat het
        best past bij de verwachte rol en de vorige afstand tussen de punten."""
        if len(pts) == 2:
            return pts
        prev_sep = self._sep() if self._dots else None
        best, best_score = None, None
        for i in range(len(pts)):
            for j in range(i + 1, len(pts)):
                a, b = pts[i], pts[j]
                sep = math.dist(a, b)
                if sep < MIN_SEP:
                    continue
                ang = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))
                score = _diff180(ang, guess)
                if prev_sep:
                    score += 30 * abs(math.log(sep / prev_sep))
                if best_score is None or score < best_score:
                    best, best_score = (a, b), score
        return best or pts[:2]

    def _from_pair(self, a, b, g_roll):
        # Hoek van de lijn in het camerabeeld (x rechts, y omhoog) = rol van de Wiimote.
        ang = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))
        cands = (_wrap180(ang), _wrap180(ang + 180))
        ref = g_roll if g_roll is not None else self.last.roll
        roll = min(cands, key=lambda c: abs(_wrap180(c - ref)))
        # Sorteer de punten: "links" = het punt dat na terugdraaien links ligt.
        if abs(_wrap180(roll - cands[0])) > 1e-6:
            a, b = b, a
        self._dots = (a, b)
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        return self._finish(mid, math.dist(a, b), roll)

    def _from_single(self, p, g_roll):
        """Eén punt zichtbaar: zoek uit welk punt het is (dichtst bij vorige
        plek) en schat het midden met de vorige afstand tussen de punten."""
        left, right = self._dots
        sep = self._sep()
        roll = g_roll if g_roll is not None else self.last.roll
        r = math.radians(roll)
        half = (math.cos(r) * sep / 2, math.sin(r) * sep / 2)
        if math.dist(p, left) <= math.dist(p, right):
            mid = (p[0] + half[0], p[1] + half[1])
            self._dots = (p, (p[0] + 2 * half[0], p[1] + 2 * half[1]))
        else:
            mid = (p[0] - half[0], p[1] - half[1])
            self._dots = ((p[0] - 2 * half[0], p[1] - 2 * half[1]), p)
        res = self._finish(mid, sep, roll)
        res.estimated = True
        return res

    def _sep(self):
        return math.dist(*self._dots)

    def _finish(self, mid, sep, roll):
        # Draai het midden terug om het midden van het beeld (rolcompensatie).
        r = math.radians(-roll)
        cx, cy = mid[0] - CAM_W / 2, mid[1] - CAM_H / 2
        ux = cx * math.cos(r) - cy * math.sin(r)
        uy = cx * math.sin(r) + cy * math.cos(r)
        # Camera -> scherm: x gespiegeld, y omgedraaid (beeld-y omhoog, scherm-y omlaag).
        # Hele horizontale kijkhoek = schermbreedte, hele verticale = schermhoogte.
        x = 0.5 - ux / CAM_W / self.gain
        y = 0.5 + uy / CAM_H / self.gain + self.y_offset
        # Afstand: de bar (breedte W) beslaat 'sep' pixels bij brandpunt f.
        dist = self.bar_width * self.focal / max(sep, 1e-6)
        return Pointer(x, y, roll, dist, valid=True)


# ---------------------------------------------------------------- zelftest

def _simulate(x, y, roll, dist, focal=FOCAL):
    """Omgekeerd model: welke IR-punten en versnelling hoort bij deze stand?"""
    sep = BAR_WIDTH * focal / dist
    ux, uy = (0.5 - x) * CAM_W, (y - 0.5) * CAM_H
    r = math.radians(roll)
    pts = []
    for s in (-0.5, 0.5):
        px, py = ux + s * sep, uy
        pts.append((round(CAM_W / 2 + px * math.cos(r) - py * math.sin(r)),
                    round(CAM_H / 2 + px * math.sin(r) + py * math.cos(r))))
    accel = (round(ACCEL_ZERO + ACCEL_X_SIGN * ACCEL_1G * math.sin(r)), ACCEL_ZERO,
             round(ACCEL_ZERO + ACCEL_1G * math.cos(r)))
    return pts, accel


if __name__ == "__main__":
    import random
    random.seed(1)
    worst = [0, 0, 0, 0]
    for n in range(2000):
        x, y = random.uniform(0.1, 0.9), random.uniform(0.1, 0.9)
        roll, dist = random.uniform(-179, 179), random.uniform(1.0, 4.0)
        pts, acc = _simulate(x, y, roll, dist)
        if not all(0 <= px < CAM_W and 0 <= py < CAM_H for px, py in pts):
            continue
        random.shuffle(pts)
        p = IRPointer().update(pts, acc, now=0)
        errs = (abs(p.x - x), abs(p.y - y), abs(_wrap180(p.roll - roll)), abs(p.distance - dist) / dist)
        worst = [max(w, e) for w, e in zip(worst, errs)]
    print("2 punten, grootste fout: x %.4f  y %.4f  rol %.2f°  afstand %.1f%%"
          % (worst[0], worst[1], worst[2], worst[3] * 100))

    # Eén punt valt weg: schatting met het vorige paar.
    t = IRPointer()
    pts, acc = _simulate(0.4, 0.6, 30, 2.0)
    t.update(pts, acc, now=0)
    pts, acc = _simulate(0.45, 0.6, 30, 2.0)
    p = t.update(pts[:1], acc, now=0.1)
    print("1 punt:  x %.3f (0.450)  y %.3f (0.600)  rol %.1f  geschat=%s"
          % (p.x, p.y, p.roll, p.estimated))

    # Extra (verkeerd) punt: moet genegeerd worden.
    t = IRPointer()
    pts, acc = _simulate(0.5, 0.5, 0, 2.5)
    p = t.update(pts + [(300, 700)], acc, now=0)
    print("3 punten: x %.3f  y %.3f  rol %.1f  afstand %.2f m" % p.as_tuple())
    p = t.update([], acc, now=0.2)
    print("0 punten: valid=%s (laatste waarden blijven staan)" % p.valid)
