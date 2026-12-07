"""
Wiimote via Bluetooth zónder koppelen (macOS).

Op Apple Silicon wil macOS een Wiimote vaak niet koppelen (hij vraagt een
pincode die je niet kunt invoeren). Net als Dolphin openen we daarom zelf de
twee Bluetooth-kanalen van de Wiimote (L2CAP PSM 0x11 en 0x13).

Gebruik: druk op het rode sync-knopje (of 1+2) terwijl de app zoekt.
Vereist: pip install pyobjc-framework-IOBluetooth
"""
import queue
import sys
import threading
import time

try:
    import IOBluetooth
    import objc
    from Foundation import NSDate, NSDefaultRunLoopMode, NSObject, NSRunLoop
    _IMPORT_ERROR = None
except Exception as e:  # noqa: BLE001
    _IMPORT_ERROR = e

PSM_CONTROL, PSM_INTERRUPT = 0x11, 0x13
WIIMOTE_CLASS = 0x002504
WIIMOTE_NAME = "Nintendo RVL-CNT-01"       # ook "...-TR" (Wii Remote Plus)


def available():
    return sys.platform == "darwin" and _IMPORT_ERROR is None


def unavailable_reason():
    if sys.platform != "darwin":
        return "alleen op macOS"
    return f"pyobjc-framework-IOBluetooth ontbreekt ({_IMPORT_ERROR})"


if available():
    # Types van de IOBluetooth-methodes, zodat PyObjC bytes en getallen
    # goed doorgeeft (indexen tellen vanaf 2 = eerste echte argument).
    def _meta(cls, sel, args, ret=b"v"):
        objc.registerMetaDataForSelector(cls, sel, {"retval": {"type": ret},
                                                    "arguments": args})

    _meta(b"NSObject", b"l2capChannelData:data:length:",
          {2: {"type": b"@"},
           3: {"type": b"^v", "type_modifier": b"n", "c_array_length_in_arg": 4},
           4: {"type": b"Q"}})
    _meta(b"NSObject", b"l2capChannelClosed:", {2: {"type": b"@"}})
    _meta(b"NSObject", b"deviceInquiryComplete:error:aborted:",
          {2: {"type": b"@"}, 3: {"type": b"i"}, 4: {"type": b"Z"}})
    _meta(b"NSObject", b"deviceInquiryDeviceFound:device:",
          {2: {"type": b"@"}, 3: {"type": b"@"}})
    _meta(b"IOBluetoothL2CAPChannel", b"writeSync:length:",
          {2: {"type": b"^v", "type_modifier": b"n", "c_array_length_in_arg": 3},
           3: {"type": b"S"}}, ret=b"i")
    _meta(b"IOBluetoothDevice", b"openL2CAPChannelSync:withPSM:delegate:",
          {2: {"type": b"^@", "type_modifier": b"o"}, 3: {"type": b"S"},
           4: {"type": b"@"}}, ret=b"i")
    _meta(b"IOBluetoothDevice", b"openConnection:withPageTimeout:authenticationRequired:",
          {2: {"type": b"@"}, 3: {"type": b"S"}, 4: {"type": b"Z"}}, ret=b"i")

    class WiimoteChannelDelegate(NSObject):
        def initWithLink_(self, link):
            self = objc.super(WiimoteChannelDelegate, self).init()
            if self is None:
                return None
            self.link = link
            return self

        def l2capChannelData_data_length_(self, channel, data, length):
            raw = bytes(data[:length]) if data is not None else b""
            if raw[:1] == b"\xa1":                   # HID-invoerrapport
                self.link.inbox.put(raw[1:])

        def l2capChannelClosed_(self, channel):
            self.link.closed = True

    class WiimoteInquiryDelegate(NSObject):
        def init(self):
            self = objc.super(WiimoteInquiryDelegate, self).init()
            if self is None:
                return None
            self.done = False
            self.wiimote_seen = False
            return self

        def deviceInquiryComplete_error_aborted_(self, sender, error, aborted):
            self.done = True

        def deviceInquiryDeviceFound_device_(self, sender, device):
            if is_wiimote(device):
                self.wiimote_seen = True         # meteen verbinden, niet wachten

    def is_wiimote(dev):
        name = str(dev.name() or "")
        return name.startswith(WIIMOTE_NAME) or dev.classOfDevice() == WIIMOTE_CLASS


# Leesbare namen voor de meest voorkomende IOKit-foutcodes
IO_ERRORS = {
    0xE00002D6: "time-out: Wiimote reageert niet (nog in sync-modus?)",
    0xE00002C5: "bezet: macOS houdt de Wiimote zelf vast (vergeet hem in Bluetooth-instellingen)",
    0xE00002E2: "niet toegestaan door macOS",
    0xE00002BC: "algemene fout",
    0xE00002CD: "niet verbonden",
}


def io_error(code):
    code &= 0xFFFFFFFF
    return f"{IO_ERRORS.get(code, 'onbekende fout')} [{code:#x}]"


class BTLink:
    """Verbinding met één Wiimote; zelfde vorm als HidTransport."""

    def __init__(self, scanner, device):
        self.scanner, self.device = scanner, device
        self.id = f"bt:{device.addressString()}"
        self.inbox = queue.Queue()
        self.closed = False
        self.ctrl = self.intr = self.delegate = None

    def write(self, data):
        if self.closed:
            raise OSError("Bluetooth-verbinding verbroken")
        self.scanner.outbox.put((self, b"\xa2" + bytes(data)))  # HID-uitvoerrapport

    def read(self, size, timeout_ms):
        try:
            return list(self.inbox.get(timeout=timeout_ms / 1000))
        except queue.Empty:
            if self.closed:
                raise OSError("Bluetooth-verbinding verbroken") from None
            return []

    def close(self):
        self.scanner.outbox.put((self, None))

    def disconnect(self):
        """Verbinding verbreken (sluit ook de basisverbinding): Wiimote gaat uit."""
        self.close()
        return True


class Scanner:
    """Eigen thread: zoekt Wiimotes, opent kanalen en verstuurt rapporten.

    IOBluetooth is niet thread-safe, dus alles loopt via deze ene thread.
    """

    def __init__(self, on_found):
        self.on_found = on_found
        self.outbox = queue.Queue()
        self.links = {}
        self.running = True
        self.status = "Bluetooth wordt gestart…"
        self.problem = False

    def start(self):
        threading.Thread(target=self._thread, daemon=True).start()

    def stop(self):
        self.running = False

    # -- run loop
    def _pump(self, seconds):
        end = time.time() + seconds
        loop = NSRunLoop.currentRunLoop()
        while time.time() < end and self.running:
            with objc.autorelease_pool():
                self._flush()
                ran = loop.runMode_beforeDate_(
                    NSDefaultRunLoopMode, NSDate.dateWithTimeIntervalSinceNow_(0.004))
            if not ran:
                time.sleep(0.004)
        self._flush()

    def _flush(self):
        while True:
            try:
                link, payload = self.outbox.get_nowait()
            except queue.Empty:
                return
            if payload is None:
                self._close(link)
            elif not link.closed and link.intr is not None:
                try:
                    link.intr.writeSync_length_(payload, len(payload))
                except Exception:  # noqa: BLE001
                    link.closed = True

    # -- zoeken en verbinden
    def _thread(self):
        # Eén zoek-object + delegate voor de hele levensduur: IOBluetooth houdt
        # de delegate niet zelf vast, dus vrijgeven tijdens/na een zoekronde
        # liet de app crashen.
        self._inq_delegate = WiimoteInquiryDelegate.alloc().init()
        self._inq = IOBluetooth.IOBluetoothDeviceInquiry.alloc().initWithDelegate_(
            self._inq_delegate)
        self._inq.setInquiryLength_(3)
        self._inq.setUpdateNewDeviceNames_(True)
        self._graveyard = []                  # gesloten links blijven bestaan
        while self.running:
            try:
                self._search()
            except Exception as e:  # noqa: BLE001
                self.status, self.problem = f"Bluetooth-fout: {e}", True
                self._log(self.status)
            self._pump(4 if self.links else 1)

    def _log(self, text):
        if getattr(self, "_last_log", None) != text:
            self._last_log = text
            print(f"· bluetooth: {text}", flush=True)

    def _search(self):
        self.links = {k: v for k, v in self.links.items() if not v.closed}
        self._log("zoeken starten")
        delegate, inq = self._inq_delegate, self._inq
        delegate.done = False
        delegate.wiimote_seen = False
        inq.clearFoundDevices()
        if inq.start() != 0:
            self.status = "Bluetooth staat uit of Terminal heeft geen Bluetooth-toegang"
            self.problem = True
            self._log(self.status)
            self._pump(3)
            return
        self.status = "zoekt via Bluetooth – druk op het rode sync-knopje"
        self.problem = False
        t = time.time()
        while (not delegate.done and not delegate.wiimote_seen
               and time.time() - t < 10 and self.running):
            self._pump(0.05)
        if not delegate.done:
            inq.stop()                        # zoeken stoort het verbinden
            self._pump(0.2)
        found = list(inq.foundDevices() or [])
        self._log(f"zoekronde klaar, {len(found)} apparaten gezien")
        for dev in found:
            if is_wiimote(dev) and f"bt:{dev.addressString()}" not in self.links:
                name = str(dev.name() or "") or str(dev.addressString())
                self._log(f"Wiimote gevonden ({name}), verbinden…")
                self._connect(dev)

    def _connect(self, dev):
        link = BTLink(self, dev)
        link.delegate = WiimoteChannelDelegate.alloc().initWithLink_(link)
        try:
            # 1) basisverbinding zonder beveiliging (geen pincode nodig)
            if not dev.isConnected():
                t = time.time()
                res = dev.openConnection_withPageTimeout_authenticationRequired_(
                    None, 0x3000, False)              # ~7,7 s
                self._log(f"basisverbinding: {'ok' if res == 0 else io_error(res)} "
                          f"({time.time() - t:.1f} s)")
                if res != 0:
                    raise OSError(f"basisverbinding: {io_error(res)}")
            # 2) de twee HID-kanalen van de Wiimote zelf openen
            for psm, attr in ((PSM_CONTROL, "ctrl"), (PSM_INTERRUPT, "intr")):
                res, chan = 1, None
                for attempt in range(2):
                    res, chan = dev.openL2CAPChannelSync_withPSM_delegate_(
                        None, psm, link.delegate)
                    self._log(f"kanaal {psm:#x} poging {attempt + 1}: "
                              f"{'ok' if res == 0 and chan else io_error(res)}")
                    if res == 0 and chan is not None:
                        break
                    self._pump(0.3)
                if res != 0 or chan is None:
                    raise OSError(f"kanaal {psm:#x}: {io_error(res)}")
                setattr(link, attr, chan)
        except Exception as e:  # noqa: BLE001
            self.status, self.problem = f"verbinden mislukt: {e}", True
            self._log(self.status)
            self._close(link)
            return
        self._log(f"verbonden met {link.id}")
        self.links[link.id] = link
        self.on_found(link)

    def _close(self, link):
        link.closed = True
        if link not in self._graveyard:       # delegate niet vrijgeven: macOS
            self._graveyard.append(link)      # kan hem nog even aanroepen
        for chan in (link.intr, link.ctrl):
            try:
                if chan is not None:
                    chan.closeChannel()
            except Exception:  # noqa: BLE001
                pass
        try:
            link.device.closeConnection()
        except Exception:  # noqa: BLE001
            pass
