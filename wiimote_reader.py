"""
Wiimote uitlezer – knoppen, versnellingsmeter en IR-camera (sensorbar).

Installatie:   pip install hidapi
Koppelen:      druk op 1+2 (of de rode sync-knop onder de batterijklep) en
               koppel de Wiimote via Bluetooth-instellingen (geen pincode).
Starten:       python wiimote_reader.py      (stoppen met Ctrl+C)
"""
import sys
import time

import hid

NINTENDO_VID = 0x057E
WIIMOTE_PIDS = (0x0306, 0x0330)  # origineel en Wii Remote Plus

BUTTONS = {
    (0, 0x01): "Links", (0, 0x02): "Rechts", (0, 0x04): "Omlaag",
    (0, 0x08): "Omhoog", (0, 0x10): "+",
    (1, 0x01): "2", (1, 0x02): "1", (1, 0x04): "B", (1, 0x08): "A",
    (1, 0x10): "-", (1, 0x80): "Home",
}


def find_wiimote():
    for d in hid.enumerate(NINTENDO_VID):
        if d["product_id"] in WIIMOTE_PIDS:
            return d
    return None


def send(dev, data):
    # Windows wil vaak een volledig rapport van 22 bytes
    dev.write(bytes(data) + bytes(22 - len(data)))
    time.sleep(0.05)


def write_register(dev, address, data):
    payload = list(data) + [0] * (16 - len(data))
    send(dev, [0x16, 0x04,
               (address >> 16) & 0xFF, (address >> 8) & 0xFF, address & 0xFF,
               len(data)] + payload)


def init(dev):
    send(dev, [0x11, 0x10])          # LED 1 aan
    send(dev, [0x13, 0x04])          # IR-camera klok aan
    send(dev, [0x1A, 0x04])          # IR-camera logica aan
    write_register(dev, 0xB00030, [0x08])
    write_register(dev, 0xB00000, [0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x90, 0x00, 0x41])
    write_register(dev, 0xB0001A, [0x40, 0x00])
    write_register(dev, 0xB00033, [0x01])   # basic IR-modus (past bij rapport 0x37)
    write_register(dev, 0xB00030, [0x08])
    send(dev, [0x12, 0x04, 0x37])    # continu: knoppen + accel + IR + extensie


def parse_ir(ir):
    points = []
    for i in (0, 5):
        b = ir[i:i + 5]
        x1 = b[0] | ((b[2] >> 4) & 0x03) << 8
        y1 = b[1] | ((b[2] >> 6) & 0x03) << 8
        x2 = b[3] | (b[2] & 0x03) << 8
        y2 = b[4] | ((b[2] >> 2) & 0x03) << 8
        for x, y in ((x1, y1), (x2, y2)):
            if x != 1023 and y != 1023:
                points.append((x, y))
    return points


def main():
    info = find_wiimote()
    if not info:
        sys.exit("Geen Wiimote gevonden. Is hij gekoppeld via Bluetooth?")

    dev = hid.device()
    dev.open_path(info["path"])
    print(f"Verbonden: {info.get('product_string') or 'Wiimote'}")
    init(dev)

    try:
        while True:
            data = dev.read(22, 1000)
            if not data or data[0] != 0x37:
                continue
            b = data[1:3]
            pressed = [n for (i, m), n in BUTTONS.items() if b[i] & m]
            ax = (data[3] << 2) | ((b[0] >> 5) & 0x03)
            ay = (data[4] << 2) | ((b[1] >> 4) & 0x02)
            az = (data[5] << 2) | ((b[1] >> 5) & 0x02)
            ir = parse_ir(data[6:16])

            line = (f"Knoppen: {', '.join(pressed) or '-':<20} "
                    f"Accel X{ax:4} Y{ay:4} Z{az:4}   "
                    f"IR: {ir if ir else 'geen punten'}")
            print("\r" + line.ljust(110), end="", flush=True)
    except KeyboardInterrupt:
        print("\nGestopt.")
    finally:
        dev.close()


if __name__ == "__main__":
    main()
