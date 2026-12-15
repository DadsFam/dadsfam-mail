import ctypes, sys
la = ctypes.CDLL("libarchive.so.13")
la.archive_read_new.restype = ctypes.c_void_p
for f in ("archive_read_support_filter_all","archive_read_support_format_all"):
    getattr(la,f).argtypes=[ctypes.c_void_p]
la.archive_read_open_filename.argtypes=[ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
la.archive_read_next_header.argtypes=[ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
la.archive_entry_pathname.restype=ctypes.c_char_p; la.archive_entry_pathname.argtypes=[ctypes.c_void_p]
la.archive_entry_size.restype=ctypes.c_int64; la.archive_entry_size.argtypes=[ctypes.c_void_p]
la.archive_entry_mode.restype=ctypes.c_uint; la.archive_entry_mode.argtypes=[ctypes.c_void_p]
la.archive_entry_uid.restype=ctypes.c_int64; la.archive_entry_uid.argtypes=[ctypes.c_void_p]
la.archive_read_data.restype=ctypes.c_ssize_t; la.archive_read_data.argtypes=[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
la.archive_filter_name.restype=ctypes.c_char_p; la.archive_filter_name.argtypes=[ctypes.c_void_p, ctypes.c_int]
la.archive_error_string.restype=ctypes.c_char_p; la.archive_error_string.argtypes=[ctypes.c_void_p]
a = la.archive_read_new(); la.archive_read_support_filter_all(a); la.archive_read_support_format_all(a)
r = la.archive_read_open_filename(a, sys.argv[1].encode(), 10240)
assert r == 0, la.archive_error_string(a)
e = ctypes.c_void_p(); n=0; first=None; bad=[]
while la.archive_read_next_header(a, ctypes.byref(e)) == 0:
    p = la.archive_entry_pathname(e).decode(); n+=1
    first = first or p
    if la.archive_entry_uid(e)!=0: bad.append(p)
    if p == ".PKGINFO":
        sz = la.archive_entry_size(e); b = ctypes.create_string_buffer(sz)
        la.archive_read_data(a, b, sz); print(b.raw.decode())
print("filter:", la.archive_filter_name(a,0), "entries:", n, "first:", first, "non-root:", bad)
