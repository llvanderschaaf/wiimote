#!/bin/bash
# Dubbelklik om Wiimote Hub te starten
cd "$(dirname "$0")"
need() { python3 -c "import $1" 2>/dev/null || python3 -m pip install --quiet "$2"; }
need hid hidapi
need tkinterdnd2 tkinterdnd2
need IOBluetooth pyobjc-framework-IOBluetooth   # verbinden zonder koppelen

# Alles (ook crashes) gaat naar hub-log.txt, zodat de fout terug te lezen is
{
  echo "=== start $(date '+%Y-%m-%d %H:%M:%S') · $(sw_vers -productVersion) · $(python3 --version 2>&1) ==="
  python3 -X faulthandler -u wiimote_hub.py 2>&1
  echo "=== afgesloten met code $? ==="
} | tee hub-log.txt

echo
read -n 1 -s -r -p "Druk op een toets om dit venster te sluiten…"
