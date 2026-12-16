"""The settings file: what happens when it's damaged, and who can read it. And what an update leaves behind."""
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
HOME = tempfile.mkdtemp(prefix="dfm-config-")
os.environ.setdefault("XDG_CONFIG_HOME", HOME + "/c")
os.environ.setdefault("XDG_DATA_HOME", HOME + "/d")
os.environ.setdefault("XDG_CACHE_HOME", HOME + "/k")
from dadsfam_mail import config as C                                             # noqa: E402
from dadsfam_mail import updater                                                 # noqa: E402


class Settings(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="dfm-config-"))
        for name, value in (("CONFIG_FILE", self.dir / "config.json"), ("GOOD_FILE", self.dir / "config.good.json")):
            p = mock.patch.object(C, name, value)
            p.start()
            self.addCleanup(p.stop)

    def make(self):
        c = C.Config()
        c.accounts.append(C.Account(email="nomsa@home.example", imap_host="mail.home.example"))
        c.set("theme", "dark")
        return c

    def test_first_start(self):
        c = C.Config()
        self.assertEqual(([], "system", ""), (c.accounts, c.get("theme"), c.repaired))

    def test_comes_back(self):
        self.make()
        c = C.Config()
        self.assertEqual(("nomsa@home.example", "dark", ""), (c.accounts[0].email, c.get("theme"), c.repaired))

    @unittest.skipIf(os.name == "nt", "on Windows your own folder already keeps others out")
    def test_only_you_can_read_it(self):
        self.make()
        C.Config()
        for f in self.dir.iterdir():
            self.assertEqual(0o600, stat.S_IMODE(f.stat().st_mode), f.name)

    @unittest.skipIf(os.name == "nt", "on Windows your own folder already keeps others out")
    def test_left_behind_file_with_open_rights(self):
        tmp = self.dir / "config.tmp"
        tmp.write_text("old")
        tmp.chmod(0o666)
        self.make()
        self.assertEqual(0o600, stat.S_IMODE(C.CONFIG_FILE.stat().st_mode))

    def test_damaged(self):
        """1.7.0 started as if it was new: all mailboxes gone from the window."""
        for rubbish in (b"", b"\0" * 900, b'{"accounts": [{"em', b"[1, 2]", b'{"accounts": [5]}', b"\xff\xfe\x00"):
            with self.subTest(rubbish=rubbish):
                self.make()
                C.Config()                       # a good start keeps a copy
                C.CONFIG_FILE.write_bytes(rubbish)
                c = C.Config()
                self.assertEqual(("copy", 1), (c.repaired, len(c.accounts)))
                self.assertEqual("nomsa@home.example", c.accounts[0].email)
                self.assertEqual(rubbish, (self.dir / "config.broken.json").read_bytes())
                again = C.Config()               # (without a save in between)
                self.assertEqual(("", 1), (again.repaired, len(again.accounts)))
                for f in self.dir.iterdir():
                    f.unlink()

    def test_damaged_without_a_copy(self):
        C.CONFIG_FILE.write_text("{")
        c = C.Config()
        self.assertEqual(("lost", []), (c.repaired, c.accounts))

    def test_removed_on_purpose(self):
        """Whoever removes the settings file wants to start afresh."""
        self.make()
        C.Config()
        C.CONFIG_FILE.unlink()
        self.assertEqual([], C.Config().accounts)


class Updates(unittest.TestCase):
    def test_the_file_of_a_finished_update_goes(self):
        folder = Path(tempfile.mkdtemp(prefix="dfm-updates-"))
        with mock.patch.object(updater, "_updates_folder", lambda: folder / "not there"):
            updater.clean_up()                                            # nothing to do is fine too
        for name, hours in (("update-old", 30), ("update-new", 1), ("open-something", 30)):
            (folder / name).mkdir()
            (folder / name / "DadsFam-Mail-Setup.exe").write_bytes(b"MZ")
            then = time.time() - hours * 3600
            os.utime(folder / name, (then, then))
        with mock.patch.object(updater, "_updates_folder", lambda: folder):
            updater.clean_up()
        self.assertEqual(["open-something", "update-new"], sorted(f.name for f in folder.iterdir()))


if __name__ == "__main__":
    unittest.main()
