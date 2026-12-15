"""Windows Credential Manager (the same encrypted store Windows uses for its own passwords).

Each secret is a "generic credential" named  DadsFam Mail/<mailbox id>/<kind>.
Windows encrypts it with your sign-in (DPAPI); nothing is kept in a plain file.
A credential holds at most 2,560 bytes, so a long sign-in token is split over a few.
You can see them in Control Panel > Credential Manager > Windows Credentials.
"""
import ctypes
from ctypes import wintypes

PREFIX = "DadsFam Mail/"
CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168
MAX_BLOB = 2560
CHUNK = 2400


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class CREDENTIALW(ctypes.Structure):
    _fields_ = [("Flags", wintypes.DWORD),
                ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR),
                ("LastWritten", FILETIME),
                ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR)]


PCREDENTIALW = ctypes.POINTER(CREDENTIALW)

_adv = ctypes.WinDLL("advapi32", use_last_error=True)
_CredWriteW = _adv.CredWriteW
_CredWriteW.argtypes = [PCREDENTIALW, wintypes.DWORD]
_CredWriteW.restype = wintypes.BOOL
_CredReadW = _adv.CredReadW
_CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(PCREDENTIALW)]
_CredReadW.restype = wintypes.BOOL
_CredDeleteW = _adv.CredDeleteW
_CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
_CredDeleteW.restype = wintypes.BOOL
_CredEnumerateW = _adv.CredEnumerateW
_CredEnumerateW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                            ctypes.POINTER(ctypes.POINTER(PCREDENTIALW))]
_CredEnumerateW.restype = wintypes.BOOL
_CredFree = _adv.CredFree
_CredFree.argtypes = [ctypes.c_void_p]
_CredFree.restype = None


def target(account_id, kind):
    return f"{PREFIX}{account_id}/{kind}"


def _err():
    code = ctypes.get_last_error()
    return OSError(code, ctypes.FormatError(code).strip() or f"Windows error {code}")


def _write_one(name, blob, comment):
    if len(blob) > MAX_BLOB:
        raise OSError(0, "secret too long")
    buf = (ctypes.c_ubyte * max(1, len(blob))).from_buffer_copy(blob or b"\0")
    cred = CREDENTIALW()
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = name
    cred.Comment = comment[:250]
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE
    cred.UserName = "DadsFam Mail"
    if not _CredWriteW(ctypes.byref(cred), 0):
        raise _err()


def _read_one(name):
    p = PCREDENTIALW()
    if not _CredReadW(name, CRED_TYPE_GENERIC, 0, ctypes.byref(p)):
        if ctypes.get_last_error() == ERROR_NOT_FOUND:
            return None
        raise _err()
    try:
        c = p.contents
        return ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize) if c.CredentialBlobSize else b""
    finally:
        _CredFree(p)


def _delete_one(name):
    if not _CredDeleteW(name, CRED_TYPE_GENERIC, 0):
        if ctypes.get_last_error() != ERROR_NOT_FOUND:
            raise _err()


def write(name, value, label=""):
    """Save a secret. Long ones are split: the first part says how many parts there are."""
    data = (value or "").encode("utf-8")
    comment = label or "DadsFam Mail"
    old_parts = _parts(name)
    if len(data) <= CHUNK:
        _write_one(name, b"\x01" + data, comment)
        n = 1
    else:
        pieces = [data[i:i + CHUNK] for i in range(0, len(data), CHUNK)]
        for i, piece in enumerate(pieces[1:], start=2):
            _write_one(f"{name}#{i}", piece, comment)
        _write_one(name, b"\x02" + str(len(pieces)).encode() + b"\n" + pieces[0], comment)
        n = len(pieces)
    for i in range(n + 1, old_parts + 1):      # a shorter secret replaced a longer one
        _delete_one(f"{name}#{i}")


def _parts(name):
    try:
        head = _read_one(name)
    except OSError:
        return 0
    if not head:
        return 0
    if head[:1] == b"\x02":
        try:
            return int(head[1:head.index(b"\n")])
        except ValueError:
            return 1
    return 1


def read(name):
    head = _read_one(name)
    if head is None:
        return None
    if head[:1] == b"\x01":
        return head[1:].decode("utf-8", "replace")
    if head[:1] == b"\x02":
        nl = head.index(b"\n")
        count = int(head[1:nl])
        data = head[nl + 1:]
        for i in range(2, count + 1):
            part = _read_one(f"{name}#{i}")
            if part is None:
                return None            # damaged: treat as missing so the app asks again
            data += part
        return data.decode("utf-8", "replace")
    return head.decode("utf-8", "replace")


def delete(name):
    for i in range(_parts(name), 1, -1):
        _delete_one(f"{name}#{i}")
    _delete_one(name)


def names(pattern):
    """Targets matching a pattern like 'DadsFam Mail/abc/*'."""
    count = wintypes.DWORD()
    arr = ctypes.POINTER(PCREDENTIALW)()
    if not _CredEnumerateW(pattern, 0, ctypes.byref(count), ctypes.byref(arr)):
        if ctypes.get_last_error() == ERROR_NOT_FOUND:
            return []
        raise _err()
    try:
        return [arr[i].contents.TargetName for i in range(count.value)]
    finally:
        _CredFree(arr)


def delete_matching(pattern):
    n = 0
    for name in names(pattern):
        try:
            _delete_one(name)
            n += 1
        except OSError:
            pass
    return n


def wipe_all():
    """Used by the uninstaller when you choose to remove everything."""
    return delete_matching(PREFIX + "*")
