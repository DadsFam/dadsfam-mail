"""Passwords and sign-in tokens, kept in the system's encrypted store.

Linux: the GNOME keyring (libsecret). Windows: the Windows Credential Manager,
which encrypts them with your Windows sign-in (nothing is written to a plain file).
"""
import sys
import threading

from . import APP_ID

_lock = threading.Lock()


class KeyringError(Exception):
    pass


if sys.platform == "win32":
    from .winsupport import credman as _cm

    def store(account_id, kind, value, label):
        with _lock:
            try:
                _cm.write(_cm.target(account_id, kind), value, label)
            except OSError as e:
                raise KeyringError(f"Couldn't save to the Windows Credential Manager: {e}") from e

    def lookup(account_id, kind):
        with _lock:
            try:
                return _cm.read(_cm.target(account_id, kind))
            except OSError as e:
                raise KeyringError(f"Couldn't read the Windows Credential Manager: {e}") from e

    def clear(account_id, kind=None):
        with _lock:
            try:
                if kind:
                    _cm.delete(_cm.target(account_id, kind))
                else:
                    _cm.delete_matching(_cm.target(account_id, "*"))
            except OSError:
                pass

else:
    import gi
    gi.require_version("Secret", "1")
    from gi.repository import Secret  # noqa: E402

    _SCHEMA = Secret.Schema.new(
        APP_ID, Secret.SchemaFlags.NONE,
        {"account": Secret.SchemaAttributeType.STRING,
         "kind": Secret.SchemaAttributeType.STRING})

    def store(account_id, kind, value, label):
        with _lock:
            try:
                ok = Secret.password_store_sync(
                    _SCHEMA, {"account": account_id, "kind": kind},
                    Secret.COLLECTION_DEFAULT, label, value, None)
            except Exception as e:  # GLib.Error
                raise KeyringError(f"Couldn't save to the keyring: {e}") from e
            if not ok:
                raise KeyringError("The keyring refused to save the password.")

    def lookup(account_id, kind):
        with _lock:
            try:
                return Secret.password_lookup_sync(
                    _SCHEMA, {"account": account_id, "kind": kind}, None)
            except Exception as e:
                raise KeyringError(f"Couldn't read the keyring: {e}") from e

    def clear(account_id, kind=None):
        attrs = {"account": account_id}
        if kind:
            attrs["kind"] = kind
        with _lock:
            try:
                Secret.password_clear_sync(_SCHEMA, attrs, None)
            except Exception:
                pass
