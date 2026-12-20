"""The DadsFam Mail icon next to the clock on Windows.

Click it to open the app; right-click for Open, Check for new mail and Quit.
New-mail pop-ups come from this icon too, and clicking one opens that message.
It runs on its own small thread with a hidden window, as Windows requires.
Anything that goes wrong here only switches the tray icon off; the app carries on.

Windows hands everything about the icon to Explorer and waits for it. That took up to 0.7 s on a test PC, and it can take
for ever when Explorer hangs. So the app's window never does that itself: the icon's thread and a helper thread do.
"""
import ctypes
import threading
import time
from ctypes import wintypes

LRESULT = wintypes.LPARAM
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

WM_DESTROY = 0x0002
WM_ENDSESSION = 0x0016
WM_CLOSE = 0x0010
WM_NULL = 0x0000
WM_COMMAND = 0x0111
WM_USER = 0x0400
WM_APP = 0x8000
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
NIN_SELECT = WM_USER + 0
NIN_KEYSELECT = WM_USER + 1
NIN_BALLOONUSERCLICK = WM_USER + 5
CALLBACK_MSG = WM_APP + 1
WAKE_MSG = WM_APP + 2

NIM_ADD, NIM_MODIFY, NIM_DELETE, NIM_SETVERSION = 0, 1, 2, 4
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO, NIF_SHOWTIP = 0x1, 0x2, 0x4, 0x10, 0x80
NIIF_USER, NIIF_LARGE_ICON = 0x4, 0x20
NOTIFYICON_VERSION_4 = 4
IMAGE_ICON = 1
LR_LOADFROMFILE, LR_DEFAULTSIZE = 0x10, 0x40
MF_STRING, MF_SEPARATOR, MF_DEFAULT = 0x0, 0x800, 0x1000
TPM_RIGHTBUTTON, TPM_RETURNCMD, TPM_NONOTIFY, TPM_BOTTOMALIGN = 0x2, 0x100, 0x80, 0x20
SM_CXSMICON, SM_CYSMICON, SM_CXICON, SM_CYICON = 49, 50, 11, 12


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD),
                ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD),
                ("szInfo", wintypes.WCHAR * 256),
                ("uVersion", wintypes.UINT),           # union with uTimeout
                ("szInfoTitle", wintypes.WCHAR * 64),
                ("dwInfoFlags", wintypes.DWORD),
                ("guidItem", GUID),
                ("hBalloonIcon", wintypes.HICON)]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON)]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MSG(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT), ("wParam", wintypes.WPARAM),
                ("lParam", wintypes.LPARAM), ("time", wintypes.DWORD), ("pt", POINT)]


def _api():
    u = ctypes.WinDLL("user32", use_last_error=True)
    s = ctypes.WinDLL("shell32", use_last_error=True)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    sig = {
        (u, "DefWindowProcW"): (LRESULT, [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]),
        (u, "RegisterClassExW"): (wintypes.ATOM, [ctypes.POINTER(WNDCLASSEXW)]),
        (u, "CreateWindowExW"): (wintypes.HWND, [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                                 wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                                 ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                                 wintypes.HINSTANCE, wintypes.LPVOID]),
        (u, "DestroyWindow"): (wintypes.BOOL, [wintypes.HWND]),
        (u, "GetMessageW"): (wintypes.BOOL, [ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]),
        (u, "TranslateMessage"): (wintypes.BOOL, [ctypes.POINTER(MSG)]),
        (u, "DispatchMessageW"): (LRESULT, [ctypes.POINTER(MSG)]),
        (u, "PostMessageW"): (wintypes.BOOL, [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]),
        (u, "PostQuitMessage"): (None, [ctypes.c_int]),
        (u, "RegisterWindowMessageW"): (wintypes.UINT, [wintypes.LPCWSTR]),
        (u, "LoadImageW"): (wintypes.HANDLE, [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                                              ctypes.c_int, ctypes.c_int, wintypes.UINT]),
        (u, "GetSystemMetrics"): (ctypes.c_int, [ctypes.c_int]),
        (u, "CreatePopupMenu"): (wintypes.HMENU, []),
        (u, "AppendMenuW"): (wintypes.BOOL, [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]),
        (u, "SetMenuDefaultItem"): (wintypes.BOOL, [wintypes.HMENU, wintypes.UINT, wintypes.UINT]),
        (u, "TrackPopupMenu"): (wintypes.BOOL, [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                                ctypes.c_int, wintypes.HWND, wintypes.LPVOID]),
        (u, "DestroyMenu"): (wintypes.BOOL, [wintypes.HMENU]),
        (u, "GetCursorPos"): (wintypes.BOOL, [ctypes.POINTER(POINT)]),
        (u, "SetForegroundWindow"): (wintypes.BOOL, [wintypes.HWND]),
        (u, "DestroyIcon"): (wintypes.BOOL, [wintypes.HICON]),
        (s, "Shell_NotifyIconW"): (wintypes.BOOL, [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]),
        (k, "GetModuleHandleW"): (wintypes.HMODULE, [wintypes.LPCWSTR]),
    }
    api = {}
    for (dll, name), (res, args) in sig.items():
        fn = getattr(dll, name)
        fn.restype = res
        fn.argtypes = args
        api[name] = fn
    return api


class TrayIcon:
    """on_open(), on_check(), on_quit(), on_balloon(token) are called on the GTK main thread."""

    def __init__(self, icon_path, tooltip, on_open, on_check, on_quit, on_balloon, call_in_main):
        self.icon_path = str(icon_path)
        self.tooltip = tooltip
        self.on_open, self.on_check, self.on_quit, self.on_balloon = on_open, on_check, on_quit, on_balloon
        self.main = call_in_main
        self.hwnd = None
        self.failed = False
        self._balloon_token = None
        self._tip, self._balloons, self._sending = None, [], False      # still to be told to Explorer
        self._taskbar_created = None             # set once the window exists; the window gets messages before that
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, daemon=True, name="tray-icon")
        self._thread.start()

    # thread
    def _run(self):
        try:
            a = self.a = _api()
            self._proc = WNDPROC(self._wndproc)        # keep a reference for the window's lifetime
            hinst = a["GetModuleHandleW"](None)
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._proc
            wc.hInstance = hinst
            wc.lpszClassName = "DadsFamMailTray"
            a["RegisterClassExW"](ctypes.byref(wc))
            self.hwnd = a["CreateWindowExW"](0, "DadsFamMailTray", "DadsFam Mail", 0, 0, 0, 0, 0,
                                             None, None, hinst, None)
            if not self.hwnd:
                raise OSError("no tray window")
            self._taskbar_created = a["RegisterWindowMessageW"]("TaskbarCreated")
            self.hicon = a["LoadImageW"](None, self.icon_path, IMAGE_ICON, a["GetSystemMetrics"](SM_CXSMICON),
                                         a["GetSystemMetrics"](SM_CYSMICON), LR_LOADFROMFILE)
            self.hicon_big = a["LoadImageW"](None, self.icon_path, IMAGE_ICON, a["GetSystemMetrics"](SM_CXICON),
                                             a["GetSystemMetrics"](SM_CYICON), LR_LOADFROMFILE)
            if not self._add():
                threading.Thread(target=self._try_again, daemon=True, name="tray-again").start()
            self._post()
        except Exception as e:  # never take the app down
            print("tray icon:", e)
            self.failed = True
            return
        msg = MSG()
        while a["GetMessageW"](ctypes.byref(msg), None, 0, 0) > 0:
            a["TranslateMessage"](ctypes.byref(msg))
            a["DispatchMessageW"](ctypes.byref(msg))

    def _nid(self, flags):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = flags
        return nid

    def _add(self):
        nid = self._nid(NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP)
        nid.uCallbackMessage = CALLBACK_MSG
        nid.hIcon = self.hicon
        nid.szTip = self.tooltip[:127]
        done = self.a["Shell_NotifyIconW"](NIM_ADD, ctypes.byref(nid))
        nid.uVersion = NOTIFYICON_VERSION_4
        self.a["Shell_NotifyIconW"](NIM_SETVERSION, ctypes.byref(nid))
        return bool(done)

    def _try_again(self):
        """Just after signing in, Explorer can be too busy for a new icon."""
        for wait in (2, 3, 5, 10, 20, 40):
            time.sleep(wait)
            if self.failed or not self.hwnd or self._add():
                return

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == CALLBACK_MSG:
                event = lparam & 0xFFFF                  # NOTIFYICON_VERSION_4: event in the low word
                if event in (WM_LBUTTONUP, NIN_SELECT, NIN_KEYSELECT, WM_LBUTTONDBLCLK):
                    self.main(self.on_open)
                elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._menu()
                elif event == NIN_BALLOONUSERCLICK:
                    token = self._balloon_token
                    self.main(lambda: self.on_balloon(token))
                return 0
            if msg == WM_ENDSESSION and wparam:          # Windows is shutting down or signing out
                from .. import crashlog, drawing
                drawing.confirm_ok()                     # being closed by Windows is not a crash
                crashlog.stop()
                return 0
            if msg == self._taskbar_created:            # Explorer restarted: put the icon back
                self._add()
                return 0
            if msg == WM_DESTROY:
                self.a["Shell_NotifyIconW"](NIM_DELETE, ctypes.byref(self._nid(0)))
                self.a["PostQuitMessage"](0)
                return 0
        except Exception as e:
            print("tray icon:", e)
        return self.a["DefWindowProcW"](hwnd, msg, wparam, lparam)

    def _menu(self):
        a = self.a
        menu = a["CreatePopupMenu"]()
        a["AppendMenuW"](menu, MF_STRING, 1, "Open DadsFam Mail")
        a["AppendMenuW"](menu, MF_STRING, 2, "Check for new mail now")
        a["AppendMenuW"](menu, MF_SEPARATOR, 0, None)
        a["AppendMenuW"](menu, MF_STRING, 3, "Quit DadsFam Mail")
        a["SetMenuDefaultItem"](menu, 1, 0)
        pt = POINT()
        a["GetCursorPos"](ctypes.byref(pt))
        a["SetForegroundWindow"](self.hwnd)
        cmd = a["TrackPopupMenu"](menu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY | TPM_BOTTOMALIGN,
                                  pt.x, pt.y, 0, self.hwnd, None)
        a["PostMessageW"](self.hwnd, WM_NULL, 0, 0)
        a["DestroyMenu"](menu)
        fn = {1: self.on_open, 2: self.on_check, 3: self.on_quit}.get(cmd)
        if fn:
            self.main(fn)

    # any thread; neither of these waits
    def set_tooltip(self, text):
        """Change the words shown when the pointer rests on the tray icon. Only the newest words are sent."""
        if self.failed or text == self.tooltip:
            return
        self.tooltip = text
        self._post(tip=text)

    def notify(self, title, body, token=None):
        """A Windows pop-up from the tray icon."""
        if not self.failed:
            self._post(balloon=((title or "DadsFam Mail")[:63], (body or " ")[:255], token))

    def _post(self, tip=None, balloon=None):
        with self._lock:
            if tip is not None:
                self._tip = tip
            if balloon is not None:
                self._balloons = self._balloons[-4:] + [balloon]
            if self._sending or not self.hwnd:          # (no window yet: _run() sends them in a moment)
                return
            self._sending = True
        threading.Thread(target=self._send, daemon=True, name="tray-words").start()

    def _send(self):
        while True:
            with self._lock:
                tip, self._tip = self._tip, None
                balloon = self._balloons.pop(0) if self._balloons else None
                if tip is None and balloon is None:
                    self._sending = False
                    return
            try:
                if tip is not None:
                    nid = self._nid(NIF_TIP | NIF_SHOWTIP)
                    nid.szTip = tip[:127]
                    self.a["Shell_NotifyIconW"](NIM_MODIFY, ctypes.byref(nid))
                if balloon is not None:
                    nid = self._nid(NIF_INFO)
                    nid.szInfoTitle, nid.szInfo, self._balloon_token = balloon
                    nid.dwInfoFlags = NIIF_USER | NIIF_LARGE_ICON
                    nid.hBalloonIcon = self.hicon_big
                    self.a["Shell_NotifyIconW"](NIM_MODIFY, ctypes.byref(nid))
            except Exception as e:
                print("tray icon:", e)

    def close(self):
        if self.hwnd and not self.failed:
            self.a["PostMessageW"](self.hwnd, WM_CLOSE, 0, 0)
            self._thread.join(1.0)                       # else the icon stays behind until the pointer passes over it
