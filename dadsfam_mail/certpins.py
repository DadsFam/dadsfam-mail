"""Remembered server certificates.

When you turn on "Accept my server's certificate" for your own hosting server,
DadsFam Mail no longer checks the certificate's name, but it remembers the
exact certificate (its SHA-256 fingerprint) the first time and refuses to
connect if it ever changes. That keeps out anyone trying to listen in.
"""
import hashlib
import json
import os
import threading

from .paths import DATA_DIR

_FILE = DATA_DIR / "certificates.json"
_lock = threading.Lock()


class CertChanged(Exception):
    pass


def _load():
    try:
        with open(_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save(data):
    tmp = _FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, _FILE)


def fingerprint(sslsock):
    der = sslsock.getpeercert(binary_form=True)
    if not der:
        raise CertChanged("The server sent no certificate.")
    return hashlib.sha256(der).hexdigest()


def check(account_id, host, port, sslsock):
    """Trust on first use, then insist on the same certificate."""
    fp = fingerprint(sslsock)
    key = f"{host.lower()}:{port}"
    with _lock:
        data = _load()
        pins = data.setdefault(account_id, {})
        old = pins.get(key)
        if old is None:
            pins[key] = fp
            _save(data)
            return
    if old != fp:
        raise CertChanged(key)


def known(account_id, sslsock):
    """Is this exact certificate one that was accepted for this mailbox before (on any server or port)?"""
    fp = fingerprint(sslsock)
    with _lock:
        return fp in (_load().get(account_id) or {}).values()


def clear(account_id):
    with _lock:
        data = _load()
        if data.pop(account_id, None) is not None:
            _save(data)
