"""One copy of the app at a time on Windows.

Starting DadsFam Mail again (Start menu, desktop icon, a mailto: link) while it is
already running hands the request to the running copy, which brings its window up.
Uses a private connection on this computer only (127.0.0.1) with a random secret.
"""
import hmac
import json
import os
import secrets
import socket
import threading

from ..paths import DATA_DIR

_FILE = DATA_DIR / "running.json"


def hand_over(args):
    """Give args to a copy that's already running. True if one took them."""
    try:
        info = json.loads(_FILE.read_text(encoding="utf-8"))
        port, token = int(info["port"]), str(info["token"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
            s.sendall(json.dumps({"token": token, "args": list(args)}).encode() + b"\n")
            s.settimeout(5)
            return s.recv(16).startswith(b"ok")
    except OSError:
        return False


class Listener:
    def __init__(self, on_args):
        self.on_args = on_args
        self.token = secrets.token_hex(24)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        tmp = _FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"port": self.sock.getsockname()[1], "token": self.token,
                                   "pid": os.getpid()}), encoding="utf-8")
        os.replace(tmp, _FILE)
        threading.Thread(target=self._loop, daemon=True, name="single-instance").start()

    def _loop(self):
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
                    conn.sendall(b"ok\n")
                    self.on_args([str(a) for a in msg.get("args", [])])
                except (OSError, ValueError):
                    pass

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
        try:
            info = json.loads(_FILE.read_text(encoding="utf-8"))
            if info.get("token") == self.token:
                _FILE.unlink()
        except (OSError, ValueError):
            pass
