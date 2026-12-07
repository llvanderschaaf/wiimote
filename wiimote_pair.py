"""
Wiimote koppelen zónder pincode in te typen (Windows en macOS).

Een Wiimote vraagt bij koppelen een pincode die je niet kunt typen: het is
een Bluetooth-adres als 6 ruwe bytes. Deze module geeft die pincode zelf.

- Rode sync-knopje (aanbevolen): pincode = adres van de eigen Bluetooth,
  omgekeerd. De Wiimote onthoudt de computer en verbindt daarna opnieuw met
  elke knop.
- 1+2: pincode = adres van de Wiimote zelf, omgekeerd. Werkt maar voor één
  sessie (geen automatisch opnieuw verbinden).

Windows: via de Bluetooth-API van Windows (bthprops.cpl), net als Dolphin.
macOS:   via IOBluetoothDevicePair (zie wiimote_bt.Scanner), net als
         Dolphin's WiimotePair. Dit bestand bevat alleen het Windows-deel en
         de pincode-berekening.

Na het koppelen ziet hidapi de Wiimote als gewoon HID-apparaat; de Manager
pikt hem dan vanzelf op.
"""
import sys
import threading
import time

SYNC, ONE_TWO = "sync", "1+2"
WIIMOTE_NAMES = ("Nintendo RVL-CNT-01", "Nintendo RVL-WBC-01")   # ook ...-TR


def is_wiimote_name(name):
    return any(str(name or "").startswith(n) for n in WIIMOTE_NAMES)


def pin_bytes(address):
    """Pincode voor een adres als 'aa:bb:cc:dd:ee:ff' (of met '-'): omgekeerd."""
    parts = str(address).replace("-", ":").split(":")
    if len(parts) != 6:
        raise ValueError(f"geen Bluetooth-adres: {address!r}")
    return bytes(int(p, 16) for p in reversed(parts))


# ---------------------------------------------------------------- Windows
if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class BLUETOOTH_ADDRESS(ctypes.Union):
        # rgBytes staat al in 'omgekeerde' volgorde (laagste byte eerst)
        _fields_ = [("ullLong", ctypes.c_ulonglong), ("rgBytes", ctypes.c_ubyte * 6)]

        def text(self):
            return ":".join(f"{b:02X}" for b in reversed(self.rgBytes))

    class BLUETOOTH_FIND_RADIO_PARAMS(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD)]

    class BLUETOOTH_RADIO_INFO(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD),
                    ("address", BLUETOOTH_ADDRESS),
                    ("szName", wintypes.WCHAR * 248),
                    ("ulClassofDevice", wintypes.ULONG),
                    ("lmpSubversion", wintypes.USHORT),
                    ("manufacturer", wintypes.USHORT)]

    class SYSTEMTIME(ctypes.Structure):
        _fields_ = [(n, wintypes.WORD) for n in (
            "wYear", "wMonth", "wDayOfWeek", "wDay",
            "wHour", "wMinute", "wSecond", "wMilliseconds")]

    class BLUETOOTH_DEVICE_INFO(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD),
                    ("Address", BLUETOOTH_ADDRESS),
                    ("ulClassofDevice", wintypes.ULONG),
                    ("fConnected", wintypes.BOOL),
                    ("fRemembered", wintypes.BOOL),
                    ("fAuthenticated", wintypes.BOOL),
                    ("stLastSeen", SYSTEMTIME),
                    ("stLastUsed", SYSTEMTIME),
                    ("szName", wintypes.WCHAR * 248)]

    class BLUETOOTH_DEVICE_SEARCH_PARAMS(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD),
                    ("fReturnAuthenticated", wintypes.BOOL),
                    ("fReturnRemembered", wintypes.BOOL),
                    ("fReturnUnknown", wintypes.BOOL),
                    ("fReturnConnected", wintypes.BOOL),
                    ("fIssueInquiry", wintypes.BOOL),
                    ("cTimeoutMultiplier", ctypes.c_ubyte),
                    ("hRadio", wintypes.HANDLE)]

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    # HumanInterfaceDeviceServiceClass_UUID = 00001124-0000-1000-8000-00805F9B34FB
    HID_SERVICE = GUID(0x00001124, 0x0000, 0x1000,
                       (ctypes.c_ubyte * 8)(0x80, 0x00, 0x00, 0x80, 0x5F, 0x9B, 0x34, 0xFB))
    BLUETOOTH_SERVICE_ENABLE = 0x01
    ERROR_SUCCESS, ERROR_MORE_DATA, ERROR_NO_MORE_ITEMS = 0, 234, 259
    WIN_ERRORS = {
        5: "toegang geweigerd",
        31: "apparaat werkt niet mee (ERROR_GEN_FAILURE)",
        87: "ongeldige parameter",
        1167: "apparaat niet verbonden",
        1244: "koppelen geweigerd (verkeerde pincode / verkeerde knop?)",
        ERROR_NO_MORE_ITEMS: "Wiimote reageerde niet meer (ERROR_NO_MORE_ITEMS)",
    }

    def win_error(code):
        return f"{WIN_ERRORS.get(code, 'Windows-fout')} [{code}]"

    _bt = None
    _LOAD_ERROR = None
    try:
        try:
            _bt = ctypes.WinDLL("bthprops.cpl")
        except OSError:
            _bt = ctypes.WinDLL("BluetoothApis.dll")
        P = ctypes.POINTER
        for name, res, args in (
            ("BluetoothFindFirstRadio", wintypes.HANDLE,
             [P(BLUETOOTH_FIND_RADIO_PARAMS), P(wintypes.HANDLE)]),
            ("BluetoothFindNextRadio", wintypes.BOOL, [wintypes.HANDLE, P(wintypes.HANDLE)]),
            ("BluetoothFindRadioClose", wintypes.BOOL, [wintypes.HANDLE]),
            ("BluetoothGetRadioInfo", wintypes.DWORD,
             [wintypes.HANDLE, P(BLUETOOTH_RADIO_INFO)]),
            ("BluetoothFindFirstDevice", wintypes.HANDLE,
             [P(BLUETOOTH_DEVICE_SEARCH_PARAMS), P(BLUETOOTH_DEVICE_INFO)]),
            ("BluetoothFindNextDevice", wintypes.BOOL,
             [wintypes.HANDLE, P(BLUETOOTH_DEVICE_INFO)]),
            ("BluetoothFindDeviceClose", wintypes.BOOL, [wintypes.HANDLE]),
            ("BluetoothRemoveDevice", wintypes.DWORD, [P(BLUETOOTH_ADDRESS)]),
            ("BluetoothAuthenticateDevice", wintypes.DWORD,
             [wintypes.HWND, wintypes.HANDLE, P(BLUETOOTH_DEVICE_INFO),
              P(wintypes.WCHAR), wintypes.ULONG]),
            ("BluetoothEnumerateInstalledServices", wintypes.DWORD,
             [wintypes.HANDLE, P(BLUETOOTH_DEVICE_INFO), P(wintypes.DWORD), ctypes.c_void_p]),
            ("BluetoothSetServiceState", wintypes.DWORD,
             [wintypes.HANDLE, P(BLUETOOTH_DEVICE_INFO), P(GUID), wintypes.DWORD]),
        ):
            fn = getattr(_bt, name)
            fn.restype, fn.argtypes = res, args
    except (OSError, AttributeError) as e:
        _bt, _LOAD_ERROR = None, e
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    def _radios():
        """Alle Bluetooth-radio's: [(handle, info)]. Handles zelf sluiten."""
        params = BLUETOOTH_FIND_RADIO_PARAMS(ctypes.sizeof(BLUETOOTH_FIND_RADIO_PARAMS))
        handle = wintypes.HANDLE()
        find = _bt.BluetoothFindFirstRadio(ctypes.byref(params), ctypes.byref(handle))
        if not find:
            return []
        out = []
        try:
            while True:
                info = BLUETOOTH_RADIO_INFO(dwSize=ctypes.sizeof(BLUETOOTH_RADIO_INFO))
                if _bt.BluetoothGetRadioInfo(handle, ctypes.byref(info)) == ERROR_SUCCESS:
                    out.append((handle, info))
                else:
                    _kernel32.CloseHandle(handle)
                handle = wintypes.HANDLE()
                if not _bt.BluetoothFindNextRadio(find, ctypes.byref(handle)):
                    break
        finally:
            _bt.BluetoothFindRadioClose(find)
        return out

    def _devices(radio, inquiry):
        """Wiimotes die deze radio kent of (bij inquiry > 0) nu ziet."""
        params = BLUETOOTH_DEVICE_SEARCH_PARAMS(
            dwSize=ctypes.sizeof(BLUETOOTH_DEVICE_SEARCH_PARAMS),
            fReturnAuthenticated=True, fReturnRemembered=True,
            fReturnUnknown=True, fReturnConnected=True,
            fIssueInquiry=inquiry > 0, cTimeoutMultiplier=inquiry, hRadio=radio)
        info = BLUETOOTH_DEVICE_INFO(dwSize=ctypes.sizeof(BLUETOOTH_DEVICE_INFO))
        find = _bt.BluetoothFindFirstDevice(ctypes.byref(params), ctypes.byref(info))
        if not find:
            return []
        out = []
        try:
            while True:
                if is_wiimote_name(info.szName):
                    out.append(info)                 # elke ronde een nieuw object
                info = BLUETOOTH_DEVICE_INFO(dwSize=ctypes.sizeof(BLUETOOTH_DEVICE_INFO))
                if not _bt.BluetoothFindNextDevice(find, ctypes.byref(info)):
                    break
        finally:
            _bt.BluetoothFindDeviceClose(find)
        return out


def available():
    if sys.platform == "win32":
        return _bt is not None
    if sys.platform == "darwin":
        try:
            import wiimote_bt
            return wiimote_bt.available()
        except Exception:  # noqa: BLE001
            return False
    return False


class WindowsPairer:
    """Koppelt Wiimotes op Windows in een eigen thread (zoeken blokkeert)."""

    def __init__(self, log=print):
        self.log = log
        self.busy = False
        self.status = ""
        self.problem = False
        self.paired = 0
        self.show_until = 0.0               # resultaat nog even laten zien

    def _say(self, text, problem=False):
        self.status, self.problem = text, problem
        self.log(f"· koppelen: {text}")

    def start(self, method=SYNC, seconds=30):
        if self.busy:
            return
        self.busy = True
        threading.Thread(target=self._run, args=(method, seconds), daemon=True).start()

    def _run(self, method, seconds):
        try:
            self._pair(method, seconds)
        except Exception as e:  # noqa: BLE001
            self._say(f"fout: {e}", True)
        finally:
            self.show_until = time.time() + 12
            self.busy = False

    def forget_stale(self, radios):
        """Half gekoppelde Wiimotes (onthouden, niet geauthenticeerd) wissen.

        Dat is precies wat er overblijft na een mislukte poging in de
        Windows-instellingen; zo'n Wiimote kan anders nooit meer verbinden.
        """
        n = 0
        for radio, _ in radios:
            for dev in _devices(radio, 0):
                if dev.fRemembered and not dev.fConnected and not dev.fAuthenticated:
                    res = _bt.BluetoothRemoveDevice(ctypes.byref(dev.Address))
                    self.log(f"· koppelen: oude koppeling {dev.Address.text()} wissen: "
                             f"{'ok' if res == ERROR_SUCCESS else win_error(res)}")
                    n += res == ERROR_SUCCESS
        return n

    def forget_all(self):
        """Alle Wiimotes vergeten (handig om opnieuw te beginnen)."""
        radios = _radios()
        n = 0
        try:
            for radio, _ in radios:
                for dev in _devices(radio, 0):
                    if dev.fRemembered:
                        n += _bt.BluetoothRemoveDevice(ctypes.byref(dev.Address)) == 0
        finally:
            for radio, _ in radios:
                _kernel32.CloseHandle(radio)
        self._say(f"{n} Wiimote(s) vergeten")
        return n

    def _pair(self, method, seconds):
        if _bt is None:
            self._say(f"Bluetooth-API van Windows niet gevonden ({_LOAD_ERROR})", True)
            return
        radios = _radios()
        if not radios:
            self._say("geen Bluetooth gevonden (staat Bluetooth aan?)", True)
            return
        try:
            for _, info in radios:
                self.log(f"· koppelen: radio {info.address.text()} ({info.szName})")
            self.forget_stale(radios)
            knop = "het rode sync-knopje" if method == SYNC else "1+2"
            self._say(f"druk nu op {knop} van de Wiimote…")
            done, t0 = set(), time.time()
            while time.time() - t0 < seconds:
                for radio, info in radios:
                    for dev in _devices(radio, 3):          # ~3,8 s zoeken
                        addr = dev.Address.text()
                        if addr in done or dev.fConnected:
                            continue
                        self.log(f"· koppelen: gevonden {dev.szName} {addr} "
                                 f"(onthouden={bool(dev.fRemembered)}, "
                                 f"gekoppeld={bool(dev.fAuthenticated)})")
                        if self._pair_one(radio, info, dev, method):
                            done.add(addr)
                if done:
                    break
            if done:
                self.paired += len(done)
                self._say(f"{len(done)} Wiimote(s) gekoppeld – even geduld, "
                          "Windows installeert hem")
            else:
                self._say("geen Wiimote gekoppeld – probeer opnieuw", True)
        finally:
            for radio, _ in radios:
                _kernel32.CloseHandle(radio)

    def _pair_one(self, radio, info, dev, method):
        addr = dev.Address.text()
        if not dev.fAuthenticated:
            src = info.address if method == SYNC else dev.Address
            # rgBytes is al omgekeerd; elk byte wordt één WCHAR (zoals Dolphin)
            key = (wintypes.WCHAR * 6)(*[chr(b) for b in src.rgBytes])
            res = _bt.BluetoothAuthenticateDevice(None, radio, ctypes.byref(dev), key, 6)
            self.log(f"· koppelen: pincode geven aan {addr}: "
                     f"{'ok' if res == ERROR_SUCCESS else win_error(res)}")
            if res != ERROR_SUCCESS:
                return False
            # nodig zodat Windows de koppeling onthoudt
            count = wintypes.DWORD(0)
            res = _bt.BluetoothEnumerateInstalledServices(
                radio, ctypes.byref(dev), ctypes.byref(count), None)
            if res not in (ERROR_SUCCESS, ERROR_MORE_DATA):
                self.log(f"· koppelen: diensten opvragen: {win_error(res)}")
        res = _bt.BluetoothSetServiceState(
            radio, ctypes.byref(dev), ctypes.byref(HID_SERVICE), BLUETOOTH_SERVICE_ENABLE)
        self.log(f"· koppelen: HID aanzetten voor {addr}: "
                 f"{'ok' if res == ERROR_SUCCESS else win_error(res)}")
        return res == ERROR_SUCCESS
