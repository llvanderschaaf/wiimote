"""
Test van de Steam-kant, zonder Wiimote.

Maakt bij VIIPER een virtuele PS5-controller en laat die 30 seconden lang
elke seconde op Kruis (✕ = 'A' in Steam) drukken en de linker stick rondjes
draaien. Zo zie je of het probleem bij VIIPER/Steam zit of bij de Wiimote.

Gebruik (in de wiimote-map):   py steam_test.py            (VIIPER op deze pc)
                               py steam_test.py check      (alleen de controle)
                               py steam_test.py 192.168.1.20  (VIIPER op een andere pc)
"""
import math
import struct
import sys
import time

# Windows-console/log is vaak cp1252: tekens als ✓ ✗ mogen nooit laten crashen
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

import steam_pad as sp


def main():
    host = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] != "check" else "127.0.0.1"
    port = sp.DEFAULT_PORT
    print(f"VIIPER op {host}:{port} – controle:")
    print(sp.format_check(sp.check_viiper(host, port)), "\n")
    if len(sys.argv) > 2 and sys.argv[2] == "check" or (len(sys.argv) > 1 and sys.argv[1] == "check"):
        return
    try:
        buses = sp._request(host, port, "bus/list").get("buses") or []
    except ConnectionRefusedError:
        exe = sp.find_viiper()
        if not exe:
            print("VIIPER is niet geïnstalleerd.")
            if input("Nu installeren? [j/n] ").strip().lower().startswith("j"):
                print(sp.install_viiper())
            return
        print(f"VIIPER draait niet; starten: {exe} server")
        import subprocess
        subprocess.Popen([exe, "server"])
        time.sleep(3)
        buses = sp._request(host, port, "bus/list").get("buses") or []
    bus = buses[0] if buses else sp._request(host, port, "bus/create")["busId"]
    pad = sp.VirtualPad(host, port, bus)
    print(f"DualSense aangemaakt (bus {bus}, apparaat {pad.dev_id}).")
    print("Open in Steam: Instellingen > Controller > Test apparaat-invoer.")
    print("Elke seconde wordt ✕ ingedrukt en draait de linker stick. Ctrl+C = stoppen.\n")
    start = time.monotonic()
    try:
        while time.monotonic() - start < 30 and pad.alive:
            t = time.monotonic() - start
            cross = (t % 1.0) < 0.5
            lx, ly = math.cos(t * 2), math.sin(t * 2)
            pkt = struct.pack(sp.INPUT_FMT, sp._i8(lx), sp._i8(ly), 0, 0,
                              sp.DS["cross"] if cross else 0, 0, 0, 0,
                              0, 0, False, 0, 0, False, 0, 0, 0, 0, 0, -sp.ACCEL_PER_G)
            pad.send(pkt)
            print(f"\r{t:5.1f}s  ✕ {'IN ' if cross else 'uit'}  trillen={pad.rumble:3d}",
                  end="", flush=True)
            time.sleep(1 / sp.RATE)
    except KeyboardInterrupt:
        pass
    print("\nKlaar." if pad.alive else "\nVerbinding met VIIPER weggevallen.")
    pad.close()


if __name__ == "__main__":
    main()
