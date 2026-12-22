"""Which sound output the computer is using right now, asked straight from Windows / macOS.

PortAudio (sounddevice) reads the device list once when it starts and never notices changes,
so the current output comes from the system itself: MMDevice on Windows, CoreAudio on macOS.
Elsewhere default_output() is None and Tempo just stays on the output it started with."""
import ctypes
import sys
import threading
from collections import namedtuple

Output = namedtuple('Output', 'key name')  # key identifies the device to the system


# ---------------------------------------------------------------- Windows
class _GUID(ctypes.Structure):
    _fields_ = [('a', ctypes.c_uint32), ('b', ctypes.c_uint16), ('c', ctypes.c_uint16), ('d', ctypes.c_ubyte * 8)]


def _guid(a, b, c, d):
    return _GUID(a, b, c, (ctypes.c_ubyte * 8)(*bytes.fromhex(d)))


class _PropertyKey(ctypes.Structure):
    _fields_ = [('fmtid', _GUID), ('pid', ctypes.c_uint32)]


class _PropVariant(ctypes.Structure):
    _fields_ = [('vt', ctypes.c_uint16), ('r', ctypes.c_uint16 * 3), ('text', ctypes.c_void_p), ('pad', ctypes.c_void_p)]


_CLSID_ENUMERATOR = _guid(0xBCDE0395, 0xE52F, 0x467C, '8E3DC4579291692E')
_IID_ENUMERATOR = _guid(0xA95664D2, 0x9614, 0x4F35, 'A746DE8DB63617E6')
_FRIENDLY_NAME = _PropertyKey(_guid(0xA45C254E, 0xDF1C, 0x4EFD, '802067D146A850E0'), 14)
_VT_LPWSTR = 31
_DEVICE_ACTIVE = 1
_com = threading.local()


def _call(obj, slot, *args):
    """Call method number `slot` of a COM object; args are (ctype, value) pairs. Returns its
    HRESULT (negative = failed)."""
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *[t for t, _ in args])
    return proto(vtable[slot])(obj, *[v for _, v in args])


def _get(obj, slot, *args):
    """Call a COM method whose last argument returns a pointer; None if it failed."""
    out = ctypes.c_void_p()
    hr = _call(obj, slot, *args, (ctypes.c_void_p, ctypes.byref(out)))
    return out if hr >= 0 and out.value else None


def _release(obj):
    if obj:
        _call(obj, 2)


def _win_enumerator():
    ole = ctypes.windll.ole32
    if not getattr(_com, 'ready', False):
        ole.CoInitializeEx(None, 0)  # harmless if this thread already uses COM another way (Qt does)
        _com.ready = True
    out = ctypes.c_void_p()
    hr = ole.CoCreateInstance(ctypes.byref(_CLSID_ENUMERATOR), None, 23, ctypes.byref(_IID_ENUMERATOR),
                              ctypes.byref(out))
    return out if hr >= 0 and out.value else None


def _win_name(dev):
    store = _get(dev, 4, (ctypes.c_uint32, 0))  # OpenPropertyStore(STGM_READ)
    if not store:
        return ''
    try:
        v = _PropVariant()
        hr = _call(store, 5, (ctypes.c_void_p, ctypes.byref(_FRIENDLY_NAME)), (ctypes.c_void_p, ctypes.byref(v)))
        if hr < 0:
            return ''
        name = ctypes.wstring_at(v.text) if v.vt == _VT_LPWSTR and v.text else ''
        ctypes.windll.ole32.PropVariantClear(ctypes.byref(v))
        return name
    finally:
        _release(store)


def _win_default():
    enum = _win_enumerator()
    dev = None
    try:
        dev = enum and _get(enum, 4, (ctypes.c_int, 0), (ctypes.c_int, 0))  # GetDefaultAudioEndpoint(eRender, eConsole)
        ident = dev and _get(dev, 5)  # GetId
        if not ident:
            return None
        key = ctypes.wstring_at(ident.value)
        ctypes.windll.ole32.CoTaskMemFree(ident)
        return Output(key, _win_name(dev))
    finally:
        _release(dev)
        _release(enum)


def _win_connected(key):
    enum = _win_enumerator()
    dev = None
    try:
        if not enum:
            return True
        dev = _get(enum, 5, (ctypes.c_wchar_p, key))  # GetDevice
        if not dev:
            return False
        state = ctypes.c_uint32()
        hr = _call(dev, 6, (ctypes.c_void_p, ctypes.byref(state)))  # GetState
        return hr < 0 or state.value == _DEVICE_ACTIVE
    finally:
        _release(dev)
        _release(enum)


# ---------------------------------------------------------------- macOS
class _Address(ctypes.Structure):
    _fields_ = [('selector', ctypes.c_uint32), ('scope', ctypes.c_uint32), ('element', ctypes.c_uint32)]


_mac_libs = None


def _mac():
    global _mac_libs
    if _mac_libs is None:
        base = '/System/Library/Frameworks/%s.framework/%s'
        ca = ctypes.CDLL(base % ('CoreAudio', 'CoreAudio'))
        cf = ctypes.CDLL(base % ('CoreFoundation', 'CoreFoundation'))
        ca.AudioObjectGetPropertyData.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                                                  ctypes.c_void_p, ctypes.c_void_p]
        ca.AudioObjectGetPropertyData.restype = ctypes.c_int32
        cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        cf.CFStringGetCString.restype = ctypes.c_ubyte
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFRelease.restype = None
        _mac_libs = ca, cf
    return _mac_libs


def _mac_get(obj, selector, value):
    """Read a CoreAudio property into value; False if it failed."""
    addr = _Address(int.from_bytes(selector, 'big'), int.from_bytes(b'glob', 'big'), 0)
    size = ctypes.c_uint32(ctypes.sizeof(value))
    return _mac()[0].AudioObjectGetPropertyData(obj, ctypes.byref(addr), 0, None, ctypes.byref(size),
                                                ctypes.byref(value)) == 0


def _mac_default():
    dev = ctypes.c_uint32()
    if not _mac_get(1, b'dOut', dev) or not dev.value:  # 1 = the audio system itself
        return None
    name, ref = '', ctypes.c_void_p()
    if _mac_get(dev.value, b'lnam', ref) and ref.value:
        cf = _mac()[1]
        buf = ctypes.create_string_buffer(1024)
        if cf.CFStringGetCString(ref, buf, len(buf), 0x08000100):  # UTF-8
            name = buf.value.decode('utf-8', 'replace')
        cf.CFRelease(ref)
    return Output(dev.value, name)


def _mac_connected(key):
    alive = ctypes.c_uint32()
    return _mac_get(key, b'livn', alive) and alive.value != 0


# ---------------------------------------------------------------- either system
def default_output():
    """The Output the computer plays through now, or None if there is none (or it can't be told)."""
    try:
        if sys.platform == 'win32':
            return _win_default()
        if sys.platform == 'darwin':
            return _mac_default()
    except Exception:
        pass
    return None


def is_connected(output):
    """False once an output has been unplugged or switched off."""
    try:
        if sys.platform == 'win32':
            return _win_connected(output.key)
        if sys.platform == 'darwin':
            return _mac_connected(output.key)
    except Exception:
        pass
    return True


class Watcher:
    """Checks the computer's output every second on its own thread (the system can be slow to answer
    while devices come and go) and calls found(current, gone): gone is the output in_use() returned
    if that one is no longer connected, else None."""

    def __init__(self, in_use, found, interval=1.0):
        self.in_use, self.found, self.interval = in_use, found, interval
        self.stopped = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        last = None
        while not self.stopped.wait(self.interval):
            now = default_output()
            # Bluetooth headsets can flip between two outputs while connecting: wait until it settles
            if now is not None and last is not None and now.key == last.key:
                used = self.in_use()
                gone = used if used is not None and not is_connected(used) else None
                if self.stopped.is_set():
                    return
                self.found(now, gone)
            last = now

    def stop(self):
        self.stopped.set()
