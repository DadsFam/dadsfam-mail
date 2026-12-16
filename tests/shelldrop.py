"""Windows: drop files on a window the way the Explorer does it. Windows itself (OLE) does nothing else than these calls:
DragEnter, DragOver a few times, and then Drop or DragLeave, on the thread of the window, with a file object of the shell."""
import ctypes
from ctypes import wintypes

PTR = ctypes.c_void_p
shell, ole, user = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32"), ctypes.WinDLL("user32")
COPY_MOVE_LINK, LEFT_BUTTON = 7, 1


class GUID(ctypes.Structure):
    _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]

    def __init__(self, text):
        super().__init__()
        ole.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(self))


def method(thing, number, *kinds):
    """One function of a COM object: thing is its address, number the place in its list of functions."""
    table = ctypes.cast(thing, ctypes.POINTER(PTR))[0]
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, PTR, *kinds)(ctypes.cast(table, ctypes.POINTER(PTR))[number])
    return lambda *a: fn(thing, *a)


def file_object(path):
    """What the Explorer hands over when you pick up a file."""
    shell.SHParseDisplayName.argtypes = [wintypes.LPCWSTR, PTR, ctypes.POINTER(PTR), wintypes.DWORD, PTR]
    shell.SHBindToParent.argtypes = [PTR, PTR, ctypes.POINTER(PTR), ctypes.POINTER(PTR)]
    full, folder, child, out = PTR(), PTR(), PTR(), PTR()
    assert shell.SHParseDisplayName(path, None, ctypes.byref(full), 0, None) == 0, path
    assert shell.SHBindToParent(full, ctypes.byref(GUID("{000214E6-0000-0000-C000-000000000046}")), ctypes.byref(folder), ctypes.byref(child)) == 0
    assert method(folder, 10, wintypes.HWND, wintypes.UINT, ctypes.POINTER(PTR), PTR, PTR, ctypes.POINTER(PTR))(
        None, 1, ctypes.byref(child), ctypes.byref(GUID("{0000010E-0000-0000-C000-000000000046}")), None, ctypes.byref(out)) == 0
    return out


def drop(hwnd, path, x, y, look=None, let_go=True):
    """A generator for a test: drops the file at (x, y) of the screen and ends with what Windows was told."""
    user.GetPropW.argtypes, user.GetPropW.restype = [wintypes.HWND, wintypes.LPCWSTR], PTR
    target = user.GetPropW(hwnd, "OleDropTargetInterface")
    assert target, "the window isn't a place to drop on"
    data, effect = file_object(path), wintypes.DWORD(COPY_MOVE_LINK)
    enter = method(target, 3, PTR, wintypes.DWORD, wintypes.POINT, ctypes.POINTER(wintypes.DWORD))
    over = method(target, 4, wintypes.DWORD, wintypes.POINT, ctypes.POINTER(wintypes.DWORD))
    leave = method(target, 5)
    let = method(target, 6, PTR, wintypes.DWORD, wintypes.POINT, ctypes.POINTER(wintypes.DWORD))
    enter(data, LEFT_BUTTON, wintypes.POINT(x - 60, y - 60), ctypes.byref(effect))
    for n in range(50, -1, -10):
        yield 0.05
        effect.value = COPY_MOVE_LINK
        over(LEFT_BUTTON, wintypes.POINT(x - n, y - n), ctypes.byref(effect))
    yield 0.3
    if look:
        look()
    allowed, r = effect.value, 0
    effect.value = COPY_MOVE_LINK
    if let_go and allowed:
        r = let(data, 0, wintypes.POINT(x, y), ctypes.byref(effect))
    else:
        leave()
        effect.value = 0
    yield 0.3
    return allowed, effect.value, r & 0xFFFFFFFF
