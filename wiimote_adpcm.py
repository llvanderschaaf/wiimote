"""
Yamaha 4-bit ADPCM zoals de Wiimote-speaker het verwacht (hoge nibble eerst).

Gedeeld door wiimote_audio (coderen) en wiimote_core (tijdens het afspelen
bijhouden waar de decoder in de Wiimote staat, en die daarna weer tot rust
brengen, zodat het volgende geluid niet vervormd begint).

Een toestand is (pred, step): de laatste waarde en de stapgrootte van de decoder.
"""
from operator import itemgetter

DIFF = (1, 3, 5, 7, 9, 11, 13, 15, -1, -3, -5, -7, -9, -11, -13, -15)
SCALE = (230, 230, 230, 230, 307, 409, 512, 614) * 2
START = (0, 127)              # toestand na het aanzetten van de speaker

_TABLES = {}


def _table(step):
    """Per stapgrootte: (verschil per nibble, nieuwe stapgrootte per nibble)."""
    t = _TABLES.get(step)
    if t is None:
        t = _TABLES[step] = (
            tuple(int(step * d / 8) for d in DIFF),
            tuple(max(127, min(24576, (step * s) >> 8)) for s in SCALE))
    return t


def _nearest(delta, step):
    """Nibble die het dichtst bij `delta` uitkomt."""
    if delta < 0:
        return min(7, -delta * 4 // step) + 8
    return min(7, delta * 4 // step)


def advance(state, data):
    """Toestand van de decoder na het afspelen van de bytes in `data`."""
    pred, step = state
    for b in data:
        for n in (b >> 4, b & 0x0F):
            diffs, steps = _table(step)
            pred = max(-32768, min(32767, pred + diffs[n]))
            step = steps[n]
    return pred, step


def is_settled(state):
    """Staat de decoder (bijna) op START? Dan kan een nieuw geluid beginnen."""
    return abs(state[0]) <= 16 and state[1] == START[1]


def encode_greedy(samples, state=START):
    """Per sample de beste nibble kiezen (snel). Geeft (nibbles, eindtoestand)."""
    pred, step = state
    out = []
    for x in samples:
        n = _nearest(x - pred, step)
        diffs, steps = _table(step)
        pred = max(-32768, min(32767, pred + diffs[n]))
        step = steps[n]
        out.append(n)
    return out, (pred, step)


def _beam(samples, state, width):
    """Bundelzoektocht: houdt de `width` beste reeksen bij en kiest aan het eind
    de reeks met de kleinste totale fout, i.p.v. per sample de beste nibble."""
    paths = [(0, state[0], state[1], None)]       # (fout, pred, step, (nibble, vorige))
    cost_of = itemgetter(0)
    for x in samples:
        cand = {}
        for cost, pred, step, node in paths:
            diffs, steps = _table(step)
            n = _nearest(x - pred, step)
            sign, mag = n & 8, n & 7
            opts = [n]
            if mag > 0:
                opts.append(sign | (mag - 1))
            else:
                opts.append(8 - sign)                   # zelfde stapje, andere kant op
            if mag < 7:
                opts.append(sign | (mag + 1))
            for m in opts:
                p = pred + diffs[m]
                if p > 32767:
                    p = 32767
                elif p < -32768:
                    p = -32768
                s = steps[m]
                c = cost + (x - p) * (x - p)
                key = (p, s)
                old = cand.get(key)
                if old is None or c < old[0]:
                    cand[key] = (c, p, s, (m, node))
        paths = sorted(cand.values(), key=cost_of)[:width]
    best = paths[0]
    out, node = [], best[3]
    while node is not None:
        out.append(node[0])
        node = node[1]
    out.reverse()
    return out, (best[1], best[2])


def encode_trellis(samples, state=START, width=16, block=2048):
    """Beter (minder ruis) maar trager dan encode_greedy. Werkt in blokken,
    zodat het geheugengebruik ook bij lange geluiden klein blijft."""
    out = []
    for i in range(0, len(samples), block):
        nib, state = _beam(samples[i:i + block], state, width)
        out += nib
    return out, state


def pack(nibbles):
    """Nibbles -> bytes, hoge nibble eerst (aanvullen met een stapje rust)."""
    if len(nibbles) % 2:
        nibbles = list(nibbles) + [0]
    return bytes((nibbles[i] << 4) | nibbles[i + 1] for i in range(0, len(nibbles), 2))


def settle(state, rate):
    """Bytes die de decoder van `state` rustig terugbrengen naar START:
    in 10 ms uitfaden en dan even stilte. Leeg als hij al in rust is."""
    if is_settled(state):
        return b""
    pred = state[0]
    ramp = max(1, rate // 100)
    tail = [round(pred * (1 - (i + 1) / ramp)) for i in range(ramp)]
    tail += [0] * max(80, rate // 25)
    if len(tail) % 2:
        tail.append(0)
    nibbles, _ = encode_greedy(tail, state)
    return pack(nibbles)
