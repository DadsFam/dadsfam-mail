"""Open a web address or a file on Windows without Windows' own error boxes.

Windows' plain open call (os.startfile / ShellExecute) shows a raw box such as
"Application not found" when the default browser's registration is broken, and the app can't
do anything about it. Here every way is tried quietly, in this order:

1. Windows' own open, asked not to show any error box (ShellExecuteEx, SEE_MASK_FLAG_NO_UI).
2. The program the person picked as default (UserChoice), started directly from its command.
3. The program Windows has on file for the address or file type (AssocQueryString).
4. For web pages and pages saved as files: the browsers installed on this computer
   (DadsFam Browser first), started directly.

open_target() returns the name of what opened it, or None when nothing could, so the caller can
show the address with a Copy button instead.

Only http(s)/mailto addresses and files the app wrote itself reach this module (ui_util checks),
and the address is always passed to a program as one separate argument, never through a shell.
"""
import os
import shutil
import subprocess
import sys

WINDOWS = sys.platform == "win32"
BROWSER_FILES = (".html", ".htm", ".xhtml", ".pdf", ".svg", ".txt")
NO_ASSOCIATION = 1155            # ERROR_NO_ASSOCIATION, what "Application not found" is

URL_CHOICE = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\{}\UserChoice"
FILE_CHOICE = r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\{}\UserChoice"
CLIENTS = r"Software\Clients\StartMenuInternet"


def log(*a):
    print("open:", *a, flush=True)


# ---------------------------------------------------------------- Windows calls (ctypes, winreg)

def shell_open(target):
    """ShellExecuteEx "open" with error boxes turned off. True when Windows started something."""
    import ctypes
    from ctypes import wintypes as wt

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [("cbSize", wt.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wt.HWND),
                    ("lpVerb", wt.LPCWSTR), ("lpFile", wt.LPCWSTR), ("lpParameters", wt.LPCWSTR),
                    ("lpDirectory", wt.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wt.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p), ("lpClass", wt.LPCWSTR), ("hkeyClass", wt.HKEY),
                    ("dwHotKey", wt.DWORD), ("hIconOrMonitor", wt.HANDLE), ("hProcess", wt.HANDLE)]
    SEE_MASK_NOASYNC, SEE_MASK_FLAG_NO_UI = 0x100, 0x400
    try:
        ctypes.windll.ole32.CoInitializeEx(None, 0x2 | 0x4)   # apartment, no OLE1 DDE (as Windows asks)
    except Exception:
        pass
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = SEE_MASK_NOASYNC | SEE_MASK_FLAG_NO_UI
    info.lpVerb = "open"
    info.lpFile = target
    info.nShow = 1
    fn = ctypes.windll.shell32.ShellExecuteExW
    fn.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
    fn.restype = wt.BOOL
    if fn(ctypes.byref(info)):
        return True
    log("Windows' open call failed, error", ctypes.GetLastError())
    return False


def split_command(cmd):
    """Split a command line the way Windows does (CommandLineToArgvW)."""
    if not WINDOWS:
        return _split_plain(cmd)
    import ctypes
    from ctypes import wintypes as wt
    fn = ctypes.windll.shell32.CommandLineToArgvW
    fn.argtypes = [wt.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    fn.restype = ctypes.POINTER(wt.LPWSTR)
    n = ctypes.c_int(0)
    argv = fn(cmd, ctypes.byref(n))
    if not argv:
        return []
    try:
        return [argv[i] for i in range(n.value)]
    finally:
        ctypes.windll.kernel32.LocalFree(argv)


def _split_plain(cmd):
    """The same split as Windows for the commands browsers register (quotes group, no escapes)."""
    out, cur, quoted, have = [], [], False, False
    for ch in cmd:
        if ch == '"':
            quoted = not quoted
            have = True
        elif ch in " \t" and not quoted:
            if have:
                out.append("".join(cur))
            cur, have = [], False
        else:
            cur.append(ch)
            have = True
    if have:
        out.append("".join(cur))
    return out


def _reg(root_name, path, value=""):
    import winreg
    root = getattr(winreg, root_name)
    try:
        with winreg.OpenKey(root, path) as k:
            v, _ = winreg.QueryValueEx(k, value)
            return v if isinstance(v, str) else None
    except OSError:
        return None


def _subkeys(root_name, path):
    import winreg
    root = getattr(winreg, root_name)
    out = []
    try:
        with winreg.OpenKey(root, path) as k:
            i = 0
            while True:
                try:
                    out.append(winreg.EnumKey(k, i))
                except OSError:
                    break
                i += 1
    except OSError:
        pass
    return out


def _assoc_command(name, protocol):
    import ctypes
    from ctypes import wintypes as wt
    ASSOCF_NOTRUNCATE, ASSOCF_IS_PROTOCOL, ASSOCSTR_COMMAND = 0x20, 0x1000, 1
    flags = ASSOCF_NOTRUNCATE | (ASSOCF_IS_PROTOCOL if protocol else 0)
    fn = ctypes.windll.shlwapi.AssocQueryStringW
    fn.argtypes = [ctypes.c_ulong, ctypes.c_int, wt.LPCWSTR, wt.LPCWSTR, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    fn.restype = ctypes.c_long
    size = wt.DWORD(2048)
    buf = ctypes.create_unicode_buffer(size.value)
    if fn(flags, ASSOCSTR_COMMAND, name, "open", buf, ctypes.byref(size)) == 0 and buf.value:
        return buf.value
    return None


class Windows:
    """The real computer. Tests pass a stand-in with the same methods."""
    shell_open = staticmethod(shell_open)

    @staticmethod
    def reg(root, path, value=""):
        return _reg(root, path, value)

    @staticmethod
    def subkeys(root, path):
        return _subkeys(root, path)

    @staticmethod
    def assoc_command(name, protocol):
        try:
            return _assoc_command(name, protocol)
        except Exception as e:
            log("assoc:", e)
            return None

    @staticmethod
    def exists(path):
        return os.path.isfile(path)

    @staticmethod
    def which(name):
        return shutil.which(name)

    @staticmethod
    def expand(s):
        return os.path.expandvars(s)

    @staticmethod
    def start(args):
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(args, close_fds=True, creationflags=flags,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    split = staticmethod(split_command)


# ---------------------------------------------------------------- the plan (testable anywhere)

def build_args(sys_, command, target):
    """Turn a registry command ("C:\\x\\b.exe" -osint -url "%1") into an argument list with the
    target put in. None when the program isn't there."""
    if not command:
        return None
    parts = sys_.split(command)
    if not parts:
        return None
    exe = sys_.expand(parts[0])
    if not sys_.exists(exe):
        found = sys_.which(exe)
        if not found:
            return None
        exe = found
    args, placed = [exe], False
    for p in parts[1:]:
        if p == "%*":
            continue
        low = p.lower()
        if "%1" in p or "%l" in low or "%u" in low or "%v" in low:
            for ph in ("%1", "%L", "%l", "%U", "%u", "%V", "%v"):
                p = p.replace(ph, target)
            args.append(p)
            placed = True
        else:
            args.append(sys_.expand(p))
    if not placed:
        args.append(target)
    return args


def _prog_command(sys_, progid):
    if not progid:
        return None
    return sys_.reg("HKEY_CLASSES_ROOT", progid + r"\shell\open\command")


def _browsers(sys_, scheme_or_ext):
    """Installed browsers as (name, command), DadsFam Browser first."""
    seen, out = set(), []
    for root in ("HKEY_CURRENT_USER", "HKEY_LOCAL_MACHINE"):
        for path in (CLIENTS, r"Software\WOW6432Node\Clients\StartMenuInternet"):
            for key in sys_.subkeys(root, path):
                if key.lower() in seen:
                    continue
                seen.add(key.lower())
                base = path + "\\" + key
                name = sys_.reg(root, base + r"\Capabilities", "ApplicationName") or sys_.reg(root, base) or key
                cmd = None
                kind = "URLAssociations" if not scheme_or_ext.startswith(".") else "FileAssociations"
                progid = sys_.reg(root, base + "\\Capabilities\\" + kind, scheme_or_ext)
                if progid:
                    cmd = _prog_command(sys_, progid)
                if not cmd:
                    cmd = sys_.reg(root, base + r"\shell\open\command")
                if cmd:
                    out.append((name, cmd))
    out.sort(key=lambda nc: 0 if "dadsfam" in nc[0].lower() else 1)
    return out


def plan(sys_, target):
    """Every (name, args) to try after Windows' own open call, in order."""
    low = target.lower()
    is_web = low.startswith(("http://", "https://"))
    is_mail = low.startswith("mailto:")
    steps = []
    if is_web or is_mail:
        scheme = low.split(":", 1)[0]
        keys = [scheme] + (["https" if scheme == "http" else "http"] if is_web else [])
        for k in keys:
            steps.append(("your default program", _prog_command(sys_, sys_.reg("HKEY_CURRENT_USER", URL_CHOICE.format(k), "ProgId"))))
        for k in keys:
            steps.append(("your default program", sys_.assoc_command(k, True)))
        browser_key = "https"
    else:
        from ..mime import attachment_risk
        if attachment_risk(os.path.basename(target)) in ("program", "disguised"):
            return []                   # never started by hand: only Windows' own open, with its own checks
        ext = os.path.splitext(low)[1]
        if ext:
            steps.append(("your default program", _prog_command(sys_, sys_.reg("HKEY_CURRENT_USER", FILE_CHOICE.format(ext), "ProgId"))))
            steps.append(("your default program", sys_.assoc_command(ext, False)))
        browser_key = ".html"
        is_web = ext in BROWSER_FILES
    if is_web:
        for name, cmd in _browsers(sys_, browser_key):
            steps.append((name, cmd))
    out, tried = [], set()
    for name, cmd in steps:
        args = build_args(sys_, cmd, target)
        if args and tuple(args) not in tried:
            tried.add(tuple(args))
            out.append((name, args))
    return out


def open_target(target, sys_=None):
    """Try every way. Returns "windows" when Windows' own call worked, the name of the program
    that was started otherwise, or None when nothing could open it."""
    sys_ = sys_ or Windows
    try:
        if sys_.shell_open(target):
            return "windows"
    except Exception as e:
        log("shell:", e)
    try:
        steps = plan(sys_, target)
    except Exception as e:
        log("plan:", e)
        steps = []
    for name, args in steps:
        try:
            sys_.start(args)
            log("opened with", args[0])
            return name
        except Exception as e:
            log("couldn't start", args[0], e)
    return None


def show_in_folder(path, sys_=None):
    """Last try for a file: open its folder with the file picked, so it can be opened from there."""
    sys_ = sys_ or Windows
    exe = sys_.which("explorer.exe") or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "explorer.exe")
    try:
        # explorer only understands /select,"path" written this way, so the line is built by hand
        # (the path is a file this app saved: Windows file names can't hold a quote mark)
        sys_.start(f'"{exe}" /select,"{os.path.normpath(path)}"')
        return True
    except Exception as e:
        log("explorer:", e)
        return False
