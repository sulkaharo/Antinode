"""macOS CoreAudio output-device volume control (best-effort, guarded).

Antinode's master volume is a *digital* gain inside CamillaDSP (and it drives the
dynamic-loudness compensation, which tracks that fader). The physical output
device has its own hardware volume that the menu-bar keys don't touch in a
loopback setup — so a device left at, say, 20 % silently swallows the output no
matter what the app does. We pin the selected output device to unity when
playback starts, making the digital master the single authoritative level control.

All calls are no-ops off macOS or on any error, so callers need no guards.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import struct
import sys

_OK = sys.platform == "darwin"
_ca = _cf = None
try:
    if _OK:
        _ca = ctypes.CDLL(ctypes.util.find_library("CoreAudio"))
        _cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
except Exception:
    _OK = False


def _fourcc(s: str) -> int:
    return struct.unpack(">I", s.encode())[0]


_SYS = 1
_DEVICES = _fourcc("dev#")
_GLOBAL = _fourcc("glob")
_NAME = _fourcc("lnam")
_VOL = _fourcc("volm")
_OUT = _fourcc("outp")
_MAIN = 0
_UTF8 = 0x08000100


class _Addr(ctypes.Structure):
    _fields_ = [("sel", ctypes.c_uint32), ("scope", ctypes.c_uint32),
                ("elem", ctypes.c_uint32)]


def _get(obj, addr, out, size):
    return _ca.AudioObjectGetPropertyData(obj, ctypes.byref(addr), 0, None,
                                          ctypes.byref(size), out) == 0


def _devices() -> list[int]:
    a, sz = _Addr(_DEVICES, _GLOBAL, _MAIN), ctypes.c_uint32()
    if _ca.AudioObjectGetPropertyDataSize(_SYS, ctypes.byref(a), 0, None,
                                          ctypes.byref(sz)) != 0:
        return []
    arr = (ctypes.c_uint32 * (sz.value // 4))()
    return list(arr) if _get(_SYS, a, arr, sz) else []


def _name(dev: int):
    a, ref, sz = _Addr(_NAME, _GLOBAL, _MAIN), ctypes.c_void_p(), \
        ctypes.c_uint32(ctypes.sizeof(ctypes.c_void_p))
    if not _get(dev, a, ctypes.byref(ref), sz) or not ref:
        return None
    _cf.CFStringGetCStringPtr.restype = ctypes.c_char_p
    p = _cf.CFStringGetCStringPtr(ref, _UTF8)
    if p:
        return p.decode(errors="ignore")
    buf = ctypes.create_string_buffer(256)
    return buf.value.decode(errors="ignore") if _cf.CFStringGetCString(ref, buf, 256, _UTF8) else None


def _find(name: str):
    for d in _devices():
        nm = _name(d)
        if nm and name in nm:
            return d
    return None


def _set_elem(dev: int, elem: int, scalar: float) -> bool:
    a, settable = _Addr(_VOL, _OUT, elem), ctypes.c_uint32()
    if _ca.AudioObjectIsPropertySettable(dev, ctypes.byref(a),
                                         ctypes.byref(settable)) != 0 or not settable.value:
        return False
    v = ctypes.c_float(max(0.0, min(1.0, float(scalar))))
    return _ca.AudioObjectSetPropertyData(dev, ctypes.byref(a), 0, None, 4, ctypes.byref(v)) == 0


def set_output_volume(name: str, scalar: float) -> bool:
    """Set the named output device's volume (0..1). Tries the master element, then
    falls back to per-channel. Returns True on success; no-op/False otherwise."""
    if not (_OK and _ca and name):
        return False
    try:
        dev = _find(name)
        if dev is None:
            return False
        if _set_elem(dev, _MAIN, scalar):
            return True
        return any(_set_elem(dev, ch, scalar) for ch in (1, 2))
    except Exception:
        return False


def get_output_volume(name: str):
    """The named output device's current volume (0..1), or None."""
    if not (_OK and _ca and name):
        return None
    try:
        dev = _find(name)
        if dev is None:
            return None
        a, v, sz = _Addr(_VOL, _OUT, _MAIN), ctypes.c_float(), ctypes.c_uint32(4)
        return float(v.value) if _get(dev, a, ctypes.byref(v), sz) else None
    except Exception:
        return None
