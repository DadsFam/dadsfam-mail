"""For twice.sh. "hang": the app, whose window stops answering after a moment. "press <button>": presses a button of the question box."""
import ctypes
import sys
import time

if sys.argv[1] == "hang":
    from gi.repository import GLib

    from dadsfam_mail import app as A
    from dadsfam_mail.winsupport import single

    sys.argv = ["dadsfam-mail"]
    if not single.alone([]):
        sys.exit("there's another one")
    GLib.timeout_add(12_000, lambda: (print("hangs now", flush=True), time.sleep(600), False)[2])
    sys.exit(A.main())

user = ctypes.windll.user32
answer, end = {"yes": 6, "no": 7}[sys.argv[2]], time.time() + 60
while time.time() < end:
    box = user.FindWindowW("#32770", "DadsFam Mail")
    if box:
        words = ctypes.create_unicode_buffer(500)
        kid = None
        while True:
            kid = user.FindWindowExW(box, kid, "Static", None)
            if not kid:
                break
            user.GetWindowTextW(kid, words, 500)
            if words.value:
                print("the box says:", " ".join(words.value.split()))
        time.sleep(1.5)
        user.PostMessageW(box, 0x0111, answer, 0)
        print("pressed", sys.argv[2])
        sys.exit(0)
    time.sleep(0.2)
sys.exit("no box came")
