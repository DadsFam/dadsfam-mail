"""WebP pictures. GTK's own parts for Windows can't read them, so this asks Google's libwebp directly (it comes with the app there)."""
import ctypes
import struct
import sys

MOST = 24_000_000                       # pixels we are willing to decode
_lib = None


def _library():
    global _lib
    if _lib is None:
        _lib = False
        try:
            lib = ctypes.CDLL("libwebpdecoder.dll" if sys.platform == "win32" else "libwebp.so.7")
            lib.WebPGetInfo.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
            lib.WebPGetInfo.restype = ctypes.c_int
            lib.WebPDecodeRGBAInto.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
            lib.WebPDecodeRGBAInto.restype = ctypes.c_void_p
            _lib = lib
        except (OSError, AttributeError):
            pass
    return _lib


def _first_frame(data):
    """A moving picture as a still one: the file with only its first frame."""
    at, end = 12, len(data)
    while at + 8 <= end:
        kind, size = data[at:at + 4], struct.unpack("<I", data[at + 4:at + 8])[0]
        if kind == b"ANMF":
            w, h = 1 + int.from_bytes(data[at + 14:at + 17], "little"), 1 + int.from_bytes(data[at + 17:at + 20], "little")
            frame = data[at + 24:at + 8 + size]
            if frame[:4] == b"ALPH":            # its see-through part only counts with this header in front
                frame = b"VP8X" + struct.pack("<I", 10) + b"\x10\0\0\0" + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little") + frame
            return b"RIFF" + struct.pack("<I", len(frame) + 4) + b"WEBP" + frame
        at += 8 + size + (size & 1)
    return data


def rgba(data):
    """(width, height, bytes: red, green, blue, see-through), or None when it can't be read."""
    lib = _library()
    if not lib:
        return None
    if data[12:16] == b"VP8X" and len(data) > 20 and data[20] & 2:
        data = _first_frame(data)
    w, h = ctypes.c_int(0), ctypes.c_int(0)
    if not lib.WebPGetInfo(data, len(data), ctypes.byref(w), ctypes.byref(h)):
        return None
    w, h = w.value, h.value
    if w < 1 or h < 1 or w * h > MOST:
        return None
    out = bytearray(w * h * 4)
    if not lib.WebPDecodeRGBAInto(data, len(data), (ctypes.c_char * len(out)).from_buffer(out), len(out), w * 4):
        return None
    return w, h, bytes(out)
