"""Windows: put the window back where it was, and never partly off the screen.

GTK 4 has no way to move a window, so this talks to Windows directly (user32).
"""
import ctypes
from ctypes import wintypes

user32 = ctypes.windll.user32

SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE = 0x0001, 0x0004, 0x0010
MONITOR_DEFAULTTONEAREST = 2


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.MonitorFromRect.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD]
user32.MonitorFromRect.restype = wintypes.HMONITOR
user32.IsZoomed.argtypes = [wintypes.HWND]
user32.GetDpiForWindow.argtypes = [wintypes.HWND]
user32.GetSystemMetricsForDpi.argtypes = [ctypes.c_int, wintypes.UINT]
user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]


_handle = ctypes.CDLL("gtk-4-1.dll").gdk_win32_surface_get_handle          # (Python's GTK doesn't have this one)
_handle.argtypes, _handle.restype = [ctypes.c_void_p], ctypes.c_void_p


def hwnd_of(window):
    """The number that Windows knows this window by."""
    surface = window.get_surface()
    return _handle(hash(surface)) if surface is not None else None


def _rect(hwnd):
    r = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return r


def _shadow(window):
    """A window's shadow belongs to the window for Windows. That part may lie off the screen."""
    x, y = window.get_surface_transform()
    scale = window.get_surface().get_scale()
    return round(x * scale), round(y * scale)


def get_position(window):
    hwnd = hwnd_of(window)
    r = _rect(hwnd) if hwnd else None
    return (r.left, r.top) if r else None


def restore_position(window, x=None, y=None):
    """Move to (x, y) if given, then make sure the whole window is on a screen's work area."""
    hwnd = hwnd_of(window)
    if hwnd and user32.IsZoomed(hwnd):      # never move a maximised window: Windows places it
        return
    r = _rect(hwnd) if hwnd else None
    if r is None:
        return
    w, h = r.right - r.left, r.bottom - r.top
    left, top = (x, y) if isinstance(x, int) and isinstance(y, int) else (r.left, r.top)
    want = wintypes.RECT(left, top, left + w, top + h)
    mon = user32.MonitorFromRect(ctypes.byref(want), MONITOR_DEFAULTTONEAREST)
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    if not mon or not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
        return
    wa = mi.rcWork
    sx, sy = _shadow(window)
    left = max(wa.left - sx, min(left, wa.right - w + sx))
    top = max(wa.top - sy, min(top, wa.bottom - h + sy))
    if (left, top) != (r.left, r.top):
        user32.SetWindowPos(hwnd, None, left, top, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(POINT)]
user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HMONITOR
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
SW_RESTORE = 9


def _frame(hwnd):
    """This far Windows itself lets a maximised window stick out over the edges: its frame, thicker on a sharper screen."""
    dpi = user32.GetDpiForWindow(hwnd) or 96
    return sum(user32.GetSystemMetricsForDpi(part, dpi) for part in (32, 92))          # SM_CXSIZEFRAME, SM_CXPADDEDBORDER


def fix_offscreen_maximised(window):
    """Some Windows set-ups put a maximised GTK window partly past the screen's left or top edge
    (the folder list then looks cut off). If the window's inside starts off the screen, put it back
    as a normal window that fills the screen exactly. Returns True if it had to."""
    hwnd = hwnd_of(window)
    if not hwnd or not user32.IsZoomed(hwnd):
        return False
    cr = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(cr)):
        return False
    p = POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(p)):
        return False
    mon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    if not mon or not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
        return False
    wa = mi.rcWork
    right, bottom, slack = p.x + (cr.right - cr.left), p.y + (cr.bottom - cr.top), _frame(hwnd) + 4
    if p.x >= wa.left - slack and p.y >= wa.top - slack and right <= wa.right + slack and bottom <= wa.bottom + slack:
        return False
    print(f"window was off the screen ({p.x},{p.y} to {right},{bottom}; screen {wa.left},{wa.top} to "
          f"{wa.right},{wa.bottom}): fitting it to the screen")
    window.unmaximize()
    window.set_default_size(wa.right - wa.left, wa.bottom - wa.top)
    user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetWindowPos(hwnd, None, wa.left, wa.top, wa.right - wa.left, wa.bottom - wa.top,
                        SWP_NOZORDER | SWP_NOACTIVATE)
    return True
