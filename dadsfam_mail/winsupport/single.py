"""One copy of the app at a time on Windows.

Starting DadsFam Mail again (Start menu, desktop icon, a mailto: link) while it is already running hands the request to
the running copy, which brings its window up. That goes over a private connection on this computer only (127.0.0.1), with
a random secret.

Who was first is decided by a locked file in the app's own folder. Windows lets go of it the moment the copy that holds it
ends, also after a crash. Up to 1.7.0 a copy could only be found once its window was nearly there, so someone who
double-clicked the icon again in the meantime got two copies, both working in the same mailboxes.
"""
import hmac
import json
import os
import secrets
import socket
import sys
import threading
import time

from ..paths import DATA_DIR

_FILE = DATA_DIR / "running.json"
_LOCK = DATA_DIR / "running.lock"
WINDOW_TIME = 4.0              # how long the running copy's window gets to answer, before it counts as busy
PATIENCE = 25.0                # … and how long this copy keeps asking before it says that the other one hangs
STARTING = 75.0                # the same for a copy that is still starting: that can take long on an old computer
CLOSING = 12.0                 # … and when it's only asked to close: the installer waits for that
_held = None                   # this copy's lock, kept as long as it runs


class Lock:
    """A file that only one program can have open at a time."""

    def __init__(self, path=None):
        self.path, self.let_go = path or _LOCK, None

    def take(self, wait=0.0):
        """True: it's ours. False: another copy has it. None: this folder can't lock files."""
        end = time.monotonic() + wait
        while True:
            got = self._try()
            if got or time.monotonic() >= end:
                return got
            time.sleep(0.1)

    def _try(self):
        got = _windows_open(self.path) if os.name == "nt" else _linux_open(self.path)
        if got:
            self.let_go = got
            return True
        return got

    def drop(self):
        if self.let_go:
            self.let_go()
            self.let_go = None


def _windows_open(path):
    """Opens the file without sharing it. Gives back how to close it, False when another program has it, None for anything else."""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    read_write, share_nothing, make_it, normal = 0x80000000 | 0x40000000, 0, 4, 0x80
    h = k.CreateFileW(str(path), read_write, share_nothing, None, make_it, normal, None)
    if h is None or h == ctypes.c_void_p(-1).value:
        in_use = ctypes.get_last_error() in (32, 33)                # sharing violation, lock violation
        return False if in_use else None
    return lambda: k.CloseHandle(h)


def _linux_open(path):
    """The same for the tests: on Linux the app itself doesn't need this."""
    import fcntl
    try:
        f = open(path, "a+b")
    except OSError:
        return None
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return False
    return f.close


def _read():
    try:
        info = json.loads(_FILE.read_text(encoding="utf-8"))
        return info if isinstance(info, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(info):
    tmp = _FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(info), encoding="utf-8")
    os.replace(tmp, _FILE)


def hand_over(args, request=None):
    """Give args to the copy that's running. "ok" when its window has dealt with them, "busy" when the window doesn't answer
    yet, "" when nobody took them. The same `request` is only carried out once, however often it is asked."""
    info = _read()
    try:
        port, token = int(info["port"]), str(info["token"])
    except (KeyError, TypeError, ValueError):
        return ""                                                  # (it has only just started)
    _may_come_to_the_front(info.get("pid"))
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
            s.sendall(json.dumps({"token": token, "args": list(args), "id": request or secrets.token_hex(8)}).encode() + b"\n")
            s.settimeout(WINDOW_TIME + 3)
            said = s.recv(16)
            return "ok" if said.startswith(b"ok") else "busy" if said.startswith(b"busy") else ""
    except OSError:
        return ""


def _may_come_to_the_front(pid):
    """Windows only lets the program you clicked last put its window in front of the others. That's this copy, so it passes
    that on; otherwise the running one could only blink in the taskbar."""
    if os.name == "nt" and isinstance(pid, int):
        try:
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(pid)
        except Exception as e:
            print("to the front:", e)


def alone(args):
    """May this copy go on? False: there is one already, and it did what was asked (or there is nothing left to do)."""
    global _held
    if _held:
        return True
    args, lock, request, began = list(args), Lock(), secrets.token_hex(8), time.monotonic()
    closing = "--quit" in args
    instead = "--safe-drawing" in args and not closing              # the window looks wrong there: this copy takes its place
    words = ["--quit"] if instead else args
    unsure = 0
    while True:
        got = lock.take()
        if got:
            if closing:
                lock.drop()                                         # nothing is running (any more)
                return False
            _held = lock
            try:
                _write({"pid": os.getpid()})
            except OSError as e:
                print("single instance:", e)
            return True
        if got is None:
            unsure += 1
            if unsure > 5:                                          # no locks here: do without, like before
                took = hand_over(words, request) == "ok"
                return instead or not (took or closing)
        elif hand_over(words, request) == "ok":
            if not (closing or instead):
                return False
            lock.take(CLOSING)                                      # wait until it has really gone
            lock.drop()
        if time.monotonic() - began > (CLOSING if closing else PATIENCE if "port" in _read() else STARTING):
            break
        time.sleep(0.2)
    print("the copy that is running doesn't answer", flush=True)
    if closing or "--background" in args or not _ask() or not _end_the_other():
        return False
    _start_again(args)                                              # a new copy, that sees how the last one ended (drawing.py)
    return False


def let_go():
    """This copy is done; the next one may start at once."""
    global _held
    if _held:
        _held.drop()
        _held = None


def _ask():
    """The window hangs. Say so, in the only way that doesn't need that window."""
    import ctypes
    yes_no, question, in_front = 0x4, 0x20, 0x10000 | 0x40000
    return ctypes.windll.user32.MessageBoxW(
        None, "DadsFam Mail is already open, but it doesn't answer.\n\nClose it and open it again? What you were writing is in your drafts.",
        "DadsFam Mail", yes_no | question | in_front) == 6


def _end_the_other():
    """End the copy that hangs, once it's certain that this number still belongs to DadsFam Mail."""
    import ctypes
    from ctypes import wintypes
    pid = _read().get("pid")
    if not isinstance(pid, int) or pid == os.getpid():
        return False
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype, k.OpenProcess.argtypes = wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    end_it, look, wait_for_it = 0x1, 0x1000, 0x100000
    h = k.OpenProcess(end_it | look | wait_for_it, False, pid)
    if not h:
        return False
    try:
        name, size = ctypes.create_unicode_buffer(2048), wintypes.DWORD(2048)
        if not k.QueryFullProcessImageNameW(h, 0, name, ctypes.byref(size)) \
                or os.path.basename(name.value).lower() != os.path.basename(sys.executable).lower():
            return False
        print("ending the copy that doesn't answer", pid, flush=True)
        return bool(k.TerminateProcess(h, 1)) and k.WaitForSingleObject(h, 10_000) == 0
    finally:
        k.CloseHandle(h)


def _start_again(args):
    import subprocess
    subprocess.Popen([sys.executable] + list(args), close_fds=True, creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))


class Listener:
    """on_args(args, done): called on the listener's own thread. Call done() once the window has dealt with it."""

    def __init__(self, on_args):
        self.on_args = on_args
        self.token = secrets.token_hex(24)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        _write({"port": self.sock.getsockname()[1], "token": self.token, "pid": os.getpid()})
        threading.Thread(target=self._loop, daemon=True, name="single-instance").start()

    def _loop(self):
        asked = {}                                                  # request → set once the window has dealt with it
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                try:
                    conn.settimeout(5)
                    data = b""
                    while b"\n" not in data and len(data) < 65536:
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        data += chunk
                    msg = json.loads(data.decode("utf-8"))
                    if not hmac.compare_digest(str(msg.get("token", "")), self.token):
                        continue
                    request = str(msg.get("id") or secrets.token_hex(8))
                    done = asked.get(request)
                    if done is None:
                        for old in list(asked)[:-20]:
                            del asked[old]
                        done = asked[request] = threading.Event()
                        self.on_args([str(a) for a in msg.get("args", [])], done.set)
                    conn.sendall(b"ok\n" if done.wait(WINDOW_TIME) else b"busy\n")
                except (OSError, ValueError, AttributeError, TypeError):
                    pass

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
        if _read().get("token") == self.token:
            try:
                _FILE.unlink()
            except OSError:
                pass
