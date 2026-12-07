"""
Wiimote echt uitzetten: de Bluetooth-verbinding verbreken.

Een Wiimote gaat vanzelf uit zodra de verbinding wegvalt (zoals op de Wii bij
de slaaptimer). Sluiten via hidapi is niet genoeg: dan blijft de verbinding
bestaan en blijft de Wiimote aan. Daarom per besturingssysteem:

  Windows: IOCTL_BTH_DISCONNECT_DEVICE op de Bluetooth-radio
  macOS:   IOBluetoothDevice.closeConnection (PyObjC)
  Linux:   bluetoothctl disconnect

Het Bluetooth-adres komt uit het serienummer dat hidapi geeft (Windows, macOS
en Linux zetten daar bij Bluetooth-HID het adres in). Lukt het niet, dan geeft
disconnect() False en valt de kern terug op 'lichte slaap'.
"""
import re
import subprocess
import sys


def parse_address(serial):
    """'00-1f-32-aa-bb-cc', '001F32AABBCC', ... -> '00:1F:32:AA:BB:CC' (of None)."""
    hexdigits = re.sub(r"[^0-9A-Fa-f]", "", serial or "")
    if len(hexdigits) != 12 or hexdigits in ("0" * 12, "F" * 12):
        return None
    hexdigits = hexdigits.upper()
    return ":".join(hexdigits[i:i + 2] for i in range(0, 12, 2))


def disconnect(address):
    """Verbreek de Bluetooth-verbinding met `address`. True als het lukte."""
    if not address:
        return False
    try:
        if sys.platform == "win32":
            return _disconnect_windows(address)
        if sys.platform == "darwin":
            return _disconnect_mac(address)
        if sys.platform.startswith("linux"):
            return _disconnect_linux(address)
    except Exception as e:  # noqa: BLE001
        print(f"· uitzetten {address} mislukt: {e}", flush=True)
    return False


def _disconnect_windows(address):
    import ctypes
    from ctypes import wintypes

    IOCTL_BTH_DISCONNECT_DEVICE = 0x41000C   # BTH_CTL(BTH_IOCTL_BASE + 0x03)

    class FIND_RADIO_PARAMS(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD)]

    try:
        bt = ctypes.WinDLL("BluetoothApis.dll")
    except OSError:
        bt = ctypes.WinDLL("bthprops.cpl")
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    bt.BluetoothFindFirstRadio.restype = wintypes.HANDLE
    bt.BluetoothFindFirstRadio.argtypes = [ctypes.POINTER(FIND_RADIO_PARAMS),
                                           ctypes.POINTER(wintypes.HANDLE)]
    bt.BluetoothFindNextRadio.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HANDLE)]
    bt.BluetoothFindRadioClose.argtypes = [wintypes.HANDLE]
    k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p,
                                    wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                    ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    addr = ctypes.c_ulonglong(int(address.replace(":", ""), 16))
    params = FIND_RADIO_PARAMS(ctypes.sizeof(FIND_RADIO_PARAMS))
    radio = wintypes.HANDLE()
    find = bt.BluetoothFindFirstRadio(ctypes.byref(params), ctypes.byref(radio))
    if not find:
        return False
    ok = False
    try:
        while True:
            done = wintypes.DWORD()
            if k32.DeviceIoControl(radio, IOCTL_BTH_DISCONNECT_DEVICE, ctypes.byref(addr),
                                   ctypes.sizeof(addr), None, 0, ctypes.byref(done), None):
                ok = True
            k32.CloseHandle(radio)
            if ok or not bt.BluetoothFindNextRadio(find, ctypes.byref(radio)):
                break
    finally:
        bt.BluetoothFindRadioClose(find)
    return ok


def _disconnect_mac(address):
    import IOBluetooth  # pyobjc-framework-IOBluetooth
    dev = IOBluetooth.IOBluetoothDevice.deviceWithAddressString_(address.replace(":", "-"))
    return dev is not None and dev.closeConnection() == 0


def _disconnect_linux(address):
    r = subprocess.run(["bluetoothctl", "disconnect", address],
                       capture_output=True, text=True, timeout=5)
    return r.returncode == 0
