"""One copy of the app at a time (Windows). The lock and the hand-over work the same on Linux, so most of it is tested there too."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
HOME = tempfile.mkdtemp(prefix="dfm-single-")
for name, sub in (("XDG_CONFIG_HOME", "/c"), ("XDG_DATA_HOME", "/d"), ("XDG_CACHE_HOME", "/k")):
    os.environ.setdefault(name, HOME + sub)
from dadsfam_mail.winsupport import single as S                                  # noqa: E402


class Single(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="dfm-single-"))
        for name, value in (("_FILE", self.dir / "running.json"), ("_LOCK", self.dir / "running.lock"), ("_held", None), ("PATIENCE", 1.5),
                            ("STARTING", 2.0), ("CLOSING", 1.5), ("WINDOW_TIME", 0.5), ("_may_come_to_the_front", lambda pid: None)):
            p = mock.patch.object(S, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(S.let_go)
        self.got = []

    def running(self, answer=lambda args, done: done()):
        """A copy that is running already, with its window."""
        lock = S.Lock()
        self.assertIs(lock.take(), True)

        def on_args(args, done):
            self.got.append(args)
            answer(args, done)
        listener = S.Listener(on_args)
        self.addCleanup(lock.drop)
        self.addCleanup(listener.close)
        return lock, listener

    def test_first_copy_goes_on(self):
        self.assertTrue(S.alone([]))
        self.assertEqual(S._read(), {"pid": os.getpid()})
        self.assertIs(S.Lock().take(), False)                       # … and nobody else does
        self.assertTrue(S.alone(["x"]))                             # asking twice is fine
        S.let_go()
        self.assertTrue(S.alone([]))

    def test_second_copy_hands_over(self):
        self.running()
        self.assertFalse(S.alone(["mailto:thandi@home.example"]))
        self.assertEqual(self.got, [["mailto:thandi@home.example"]])

    def test_the_first_is_still_starting(self):
        """Double-clicked again before there was a window: in 1.7.0 that gave two copies."""
        lock = S.Lock()
        self.assertTrue(lock.take())
        S._write({"pid": 1})
        self.addCleanup(lock.drop)

        def later():
            self.listener = S.Listener(lambda args, done: (self.got.append(args), done()))
        threading.Timer(0.8, later).start()
        self.assertFalse(S.alone(["a"]))
        self.addCleanup(self.listener.close)
        self.assertEqual(self.got, [["a"]])

    def test_the_first_crashed(self):
        lock, _ = self.running()
        lock.drop()                                                 # its file with the port is still there
        began = time.monotonic()
        self.assertTrue(S.alone([]))
        self.assertLess(time.monotonic() - began, 0.5)
        self.assertEqual(self.got, [])

    def test_a_busy_window_is_asked_once(self):
        self.running(lambda args, done: threading.Timer(1.2, done).start())
        self.assertFalse(S.alone(["mailto:a@b.example"]))
        self.assertEqual(self.got, [["mailto:a@b.example"]])

    def test_close(self):
        self.assertFalse(S.alone(["--quit"]))                       # nothing runs
        free = S.Lock()
        self.assertIs(free.take(), True)
        free.drop()
        lock, _ = self.running(lambda args, done: (threading.Timer(0.7, lock.drop).start(), done()))
        began = time.monotonic()
        self.assertFalse(S.alone(["--quit"]))
        self.assertGreater(time.monotonic() - began, 0.6)           # it waits until the other one has gone
        self.assertEqual(self.got, [["--quit"]])

    def test_safe_drawing_takes_its_place(self):
        lock, _ = self.running(lambda args, done: (threading.Timer(0.5, lock.drop).start(), done()))
        self.assertTrue(S.alone(["--safe-drawing"]))
        self.assertEqual(self.got, [["--quit"]])

    def test_the_window_hangs(self):
        self.running(lambda args, done: None)
        with mock.patch.object(S, "_ask", return_value=False) as ask, mock.patch.object(S, "_end_the_other") as end:
            self.assertFalse(S.alone([]))
            self.assertEqual((ask.call_count, end.call_count), (1, 0))
            self.assertFalse(S.alone(["--background"]))             # starting with Windows: no questions
            self.assertFalse(S.alone(["--quit"]))
            self.assertEqual(ask.call_count, 1)
        with mock.patch.object(S, "_ask", return_value=True), mock.patch.object(S, "_end_the_other", return_value=True), \
                mock.patch.object(S, "_start_again") as again:
            self.assertFalse(S.alone(["mailto:a@b.example"]))
            again.assert_called_once_with(["mailto:a@b.example"])

    def test_a_folder_without_locks(self):
        with mock.patch.object(S.Lock, "_try", lambda self: None):
            self.assertTrue(S.alone([]))                            # never a reason not to start
            self.assertFalse(S.alone(["--quit"]))
            listener = S.Listener(lambda args, done: (self.got.append(args), done()))
            self.addCleanup(listener.close)
            self.assertFalse(S.alone(["b"]))
            self.assertEqual(self.got, [["b"]])

    def test_strangers_are_not_heard(self):
        _, listener = self.running()
        info = S._read()
        S._write(dict(info, token="0" * 48))
        self.assertEqual(S.hand_over(["--quit"]), "")
        S._write(info)
        self.assertEqual(S.hand_over(["c"]), "ok")
        self.assertEqual(self.got, [["c"]])

    @unittest.skipIf(os.name == "nt", "the Windows program can't run loose lines of Python")
    def test_many_at_the_same_moment(self):
        line = ("import sys, time; from pathlib import Path; from dadsfam_mail.winsupport import single as S; d = Path(sys.argv[1]); "
                "S._FILE, S._LOCK, S.STARTING = d / 'running.json', d / 'running.lock', 10\n"
                "while time.time() < float(sys.argv[2]): pass\n"
                "if S.alone([]):\n time.sleep(1); S.Listener(lambda args, done: done()); print('first', flush=True); time.sleep(3)\n"
                "else: print('handed over', flush=True)")
        at = time.time() + 1.5
        copies = [subprocess.Popen([sys.executable, "-c", line, str(self.dir), str(at)], stdout=subprocess.PIPE, text=True,
                                   cwd=Path(__file__).resolve().parent.parent) for _ in range(8)]
        said = [c.communicate(timeout=30)[0].strip() for c in copies]
        self.assertEqual(sorted(said), ["first"] + ["handed over"] * 7)


if __name__ == "__main__":
    unittest.main()
