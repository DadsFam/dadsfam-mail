"""How the window is drawn (drawing.py), the drawing test (drawprobe.py) and the crash log (crashlog.py).

The Windows choices are tested here on Linux, with Windows' answers (graphics cards, drivers) made up.
The drawing test itself runs as a real copy of its own that crashes, hangs or fails on purpose.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
HOME = tempfile.mkdtemp(prefix="dfm-drawing-")
for name, sub in (("XDG_CONFIG_HOME", "/c"), ("XDG_DATA_HOME", "/d"), ("XDG_CACHE_HOME", "/k")):
    os.environ.setdefault(name, HOME + sub)
from dadsfam_mail import drawing as D                                              # noqa: E402

NVIDIA = [{"name": "NVIDIA GeForce RTX 3060", "vendor": "10de", "driver": "32.0.15.6094"}]
AMD = [{"name": "AMD Radeon RX 580 Series", "vendor": "1002", "driver": "31.0.21921.1000"}]
OK = {"result": "ok", "detail": "", "secs": 1.0}


class Windows(unittest.TestCase):
    """Windows, as drawing.py sees it."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="dfm-drawing-")
        self.env = dict(os.environ)
        self.argv = list(sys.argv)
        for k in ("GSK_RENDERER", "GDK_DEBUG", "GDK_DISABLE", "VK_LOADER_LAYERS_DISABLE", "DFM_DRAWING_PROBE"):
            os.environ.pop(k, None)
        os.environ["DADSFAM_MAIL_HOME"] = self.dir
        self.cards = list(NVIDIA)
        self.version = "2.1.0"
        self.alive = set()
        self.base = {}                    # what the computer itself has set, before the app starts
        self.tested = []
        self.answers = {}
        self.real_alive = D._alive
        for name, value in (("WINDOWS", True), ("_gpus", lambda: self.cards), ("_gtk_version", lambda: "4.24.2"),
                            ("_version", lambda: self.version), ("_alive", lambda pid, started=0: pid in self.alive),
                            ("probe", self.fake_probe), ("_note", lambda line: None)):
            p = mock.patch.object(D, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.reset()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)
        sys.argv[:] = self.argv

    def reset(self):
        """A new start of the app."""
        D.state.update(mode="default", reason="", just_failed="", option="", pending=[], failed={}, gpu="", tested=False,
                       cards="", known="", software=False)
        for k in ("GSK_RENDERER", "GDK_DEBUG", "GDK_DISABLE", "VK_LOADER_LAYERS_DISABLE"):
            os.environ.pop(k, None)
        os.environ.update(self.base)

    def fake_probe(self, way, limits=None):
        self.tested.append(way)
        return dict(self.answers.get(way, OK))

    def file(self, name):
        return os.path.join(self.dir, "DadsFam Mail", name)

    def write(self, name, text):
        os.makedirs(os.path.dirname(self.file(name)), exist_ok=True)
        with open(self.file(name), "w", encoding="utf-8") as f:
            f.write(text)

    def saved(self):
        return json.loads(self.text(D.STATE))

    def text(self, name):
        with open(self.file(name), encoding="utf-8") as f:
            return f.read()

    def start(self, *args):
        """choose() at import, then settle() in launch.py."""
        self.reset()
        sys.argv[:] = ["DadsFam Mail"] + list(args)
        D.choose()
        D.settle(list(args))
        return D.state["mode"], D.state["option"]

    def env_of(self):
        return {k: os.environ.get(k) for k in ("GSK_RENDERER", "GDK_DEBUG", "GDK_DISABLE", "VK_LOADER_LAYERS_DISABLE")}

    # ------------------------------------------------------------ choosing
    def test_nvidia_draws_exactly_as_2_0_0_did(self):
        self.assertEqual(self.start(), ("fast", "vulkan"))
        self.assertEqual(self.tested, ["vulkan"])
        self.assertEqual(self.env_of(), {"GSK_RENDERER": "vulkan", "GDK_DEBUG": "dcomp", "GDK_DISABLE": "gl",
                                         "VK_LOADER_LAYERS_DISABLE": None})
        self.assertEqual(D.words(), "")

    def test_amd_tries_opengl_first(self):
        self.cards = list(AMD)
        self.assertEqual(self.start(), ("fast", "gl"))
        self.assertEqual(self.tested, ["gl"])
        self.assertEqual(self.env_of(), {"GSK_RENDERER": "gl", "GDK_DEBUG": "dcomp", "GDK_DISABLE": "vulkan,egl",
                                         "VK_LOADER_LAYERS_DISABLE": None})

    def test_amd_vulkan_leaves_out_add_ons(self):
        self.cards = list(AMD)
        self.answers["gl"] = {"result": "crashed", "detail": "0xC0000005 access violation, after: window made"}
        self.assertEqual(self.start(), ("fast", "vulkan"))
        self.assertEqual(self.tested, ["gl", "vulkan"])
        self.assertEqual(os.environ["VK_LOADER_LAYERS_DISABLE"], "~implicit~")
        self.assertEqual(D.words(), "OpenGL didn't work on this computer, so Vulkan is used.")

    def test_own_settings_are_kept(self):
        self.base["GDK_DEBUG"] = "no-vsync"
        self.assertEqual(self.start(), ("fast", "vulkan"))
        self.assertEqual(os.environ["GDK_DEBUG"], "no-vsync,dcomp")

    def test_nothing_works_draws_safely(self):
        self.answers = {"vulkan": {"result": "crashed"}, "gl": {"result": "hung"}}
        self.assertEqual(self.start(), ("safe", ""))
        self.assertEqual(os.environ["GSK_RENDERER"], "cairo")
        self.assertNotIn("dcomp", os.environ.get("GDK_DEBUG", ""))
        self.assertTrue(D.fast_failed())
        self.assertIn("Safe is used", D.words())
        # going back to 2.0.0 stays safe: its mark is there
        self.assertTrue(os.path.exists(self.file(D.FAILED)))

    def test_results_are_remembered(self):
        self.cards = list(AMD)
        self.start()
        self.tested.clear()
        self.assertEqual(self.start(), ("fast", "gl"))
        self.assertEqual(self.tested, [])                     # no test the second time
        self.assertEqual(self.saved()["probes"]["gl"]["result"], "ok")

    def test_a_test_that_fails_is_remembered_too(self):
        self.answers = {"vulkan": {"result": "crashed"}}
        self.assertEqual(self.start(), ("fast", "gl"))
        self.tested.clear()
        self.assertEqual(self.start(), ("fast", "gl"))
        self.assertEqual(self.tested, [])

    def test_a_new_version_tests_again(self):
        self.start()
        self.version = "2.1.1"
        self.tested.clear()
        self.assertEqual(self.start(), ("fast", "vulkan"))
        self.assertEqual(self.tested, ["vulkan"])

    def test_a_new_driver_tests_again(self):
        self.start()
        self.cards = [dict(NVIDIA[0], driver="32.0.15.7000")]
        self.tested.clear()
        self.start()
        self.assertEqual(self.tested, ["vulkan"])

    def test_busy_computer_tests_next_time(self):
        self.answers = {"vulkan": {"result": "slow", "detail": "Python and GTK didn't load in time"}}
        self.assertEqual(self.start(), ("safe", ""))
        self.assertFalse(D.fast_failed())                     # Settings still says Fast
        self.assertIn("next time", D.words())
        self.answers = {}
        self.tested.clear()
        self.assertEqual(self.start(), ("fast", "vulkan"))
        self.assertEqual(self.tested, ["vulkan"])

    def test_a_copy_that_only_closes_tests_nothing(self):
        self.start("--quit")
        self.assertEqual(self.tested, [])
        self.assertEqual(os.environ["GSK_RENDERER"], "cairo")

    def test_damaged_state_file(self):
        self.write(D.STATE, "{not json")
        self.assertEqual(self.start(), ("fast", "vulkan"))
        self.write(D.STATE, "[1, 2]")
        self.assertEqual(self.start(), ("fast", "vulkan"))
        self.write(D.STATE, json.dumps({"probes": [], "crashed": "x"}))
        self.assertEqual(self.start(), ("fast", "vulkan"))

    def test_settle_never_stops_the_app(self):
        def boom(way, limits=None):
            raise OSError("no")
        with mock.patch.object(D, "probe", boom):
            self.assertEqual(self.start(), ("safe", ""))
        self.assertEqual(os.environ["GSK_RENDERER"], "cairo")

    # ------------------------------------------------------------ crashes later on
    def crash_while(self, way, shown=True):
        """The app drew with `way`, and closed without a clean exit."""
        D.state.update(mode="fast", option=way)
        D.begin_trial()
        pid = int(self.text(D.TRIAL).split()[0])
        self.assertEqual(pid, os.getpid())
        if shown:
            D.mark_shown()
        # it was another copy, and it has gone
        words = self.text(D.TRIAL).split()
        self.write(D.TRIAL, " ".join(["4242"] + words[1:]))

    def test_a_crash_later_on_moves_to_the_next_way(self):
        self.assertEqual(self.start(), ("fast", "vulkan"))
        self.crash_while("vulkan")
        self.tested.clear()
        self.assertEqual(self.start(), ("fast", "gl"))
        self.assertEqual(D.state["just_failed"], "vulkan")
        self.assertEqual(self.tested, ["gl"])
        self.assertFalse(os.path.exists(self.file(D.TRIAL)))
        self.assertEqual(D.words(), "Vulkan didn't work on this computer, so OpenGL is used.")
        mark = json.loads(self.text(D.FAILED))
        self.assertEqual((mark["option"], mark["asked"], mark["by"]), ("vulkan", False, "2.1.0"))
        # it stays that way, also after an update of the app
        self.version = "2.1.1"
        self.assertEqual(self.start(), ("fast", "gl"))
        self.assertEqual(D.state["just_failed"], "")
        # and after the second way crashed too: safe
        self.crash_while("gl", shown=False)
        self.assertEqual(self.start(), ("safe", ""))
        self.assertEqual(D.state["just_failed"], "gl")
        self.assertTrue(D.fast_failed())

    def test_the_mark_knows_when_its_copy_started(self):
        with mock.patch.object(D, "_started", lambda pid: 133000000000000000 + pid):
            D.state.update(mode="fast", option="gl")
            D.begin_trial()
            D.mark_shown()
        self.assertEqual(D._trial_read(self.file(D.TRIAL)), (os.getpid(), True, "gl", 133000000000000000 + os.getpid()))

    def test_a_number_that_belongs_to_another_program_now(self):
        """Windows gives the number of a copy that has gone to the next new program; the start time tells them apart."""
        with mock.patch.object(D, "_started", lambda pid: 222):
            self.assertFalse(self.real_alive(4242, started=111))

    def test_a_running_copy_is_no_crash(self):
        self.start()
        self.crash_while("vulkan")
        self.alive.add(4242)
        self.assertEqual(self.start(), ("fast", "vulkan"))
        self.assertEqual(D.state["just_failed"], "")
        self.assertTrue(os.path.exists(self.file(D.TRIAL)))

    def test_clean_exit_is_no_crash(self):
        self.start()
        D.begin_trial()
        D.confirm_ok()
        self.assertFalse(os.path.exists(self.file(D.TRIAL)))
        self.assertEqual(self.start(), ("fast", "vulkan"))

    def test_a_copy_without_window_leaves_no_mark(self):
        self.start()
        D.begin_trial()
        D.drop_own_trial()
        self.assertFalse(os.path.exists(self.file(D.TRIAL)))

    def test_a_new_driver_gets_another_try_after_a_crash(self):
        self.start()
        self.crash_while("vulkan")
        self.assertEqual(self.start(), ("fast", "gl"))
        self.cards = [dict(NVIDIA[0], driver="33.0.0.1")]
        self.assertEqual(self.start(), ("fast", "vulkan"))

    def test_fast_in_settings_forgets_everything(self):
        self.answers = {"vulkan": {"result": "crashed"}, "gl": {"result": "crashed"}}
        self.start()
        self.crash_while("gl")
        D.set_choice_fast()
        for name in (D.FAILED, D.TRIAL):
            self.assertFalse(os.path.exists(self.file(name)), name)
        self.assertEqual(sorted(self.saved()), ["fast_picked", "v"])          # (nothing known, and it says why)
        self.answers = {}
        self.tested.clear()
        self.assertEqual(self.start(), ("fast", "vulkan"))
        self.assertEqual(self.tested, ["vulkan"])

    # ------------------------------------------------------------ what the app itself has drawn beats the test
    def used_2_0_0(self, renderer="auto", **more):
        """2.0.0 was used here last, with Fast drawing."""
        settings = {"last_version": "2.0.0", **({"renderer": renderer} if renderer else {})}
        settings.update(more)
        self.write("config.json", json.dumps({"settings": settings, "accounts": []}))

    def test_where_2_0_0_drew_fast_nothing_changes(self):
        for cards in (NVIDIA, NVIDIA + [{"name": "Intel(R) UHD Graphics 770", "vendor": "8086", "driver": "31.0.101.5186"}], AMD):
            for renderer in ("auto", None, "fast"):
                with self.subTest(cards=len(cards), renderer=renderer):
                    for name in (D.STATE, D.FAILED, D.TRIAL):
                        if os.path.exists(self.file(name)):
                            os.remove(self.file(name))
                    self.cards, self.tested = list(cards), []
                    self.used_2_0_0(renderer)
                    self.assertEqual(self.start(), ("fast", "vulkan"))
                    self.assertEqual(self.tested, [])                               # no test
                    self.assertEqual(self.env_of(), {"GSK_RENDERER": "vulkan", "GDK_DEBUG": "dcomp", "GDK_DISABLE": "gl",
                                                     "VK_LOADER_LAYERS_DISABLE": None})     # exactly 2.0.0's settings
                    self.assertEqual(D.words(), "")
                    self.assertIn("drew here before in 2.0.0", D.summary())

    def test_and_it_stays_that_way_after_updates(self):
        self.used_2_0_0()
        self.start()
        self.write("config.json", json.dumps({"settings": {"last_version": "2.1.0"}, "accounts": []}))
        self.version = "2.2.0"
        self.cards = [dict(NVIDIA[0], driver="33.0.15.9999")]               # a new driver too
        self.assertEqual(self.start(), ("fast", "vulkan"))
        self.assertEqual(self.tested, [])
        self.assertIsNone(os.environ.get("VK_LOADER_LAYERS_DISABLE"))

    def test_2_0_0_with_a_crash_mark_is_tested(self):
        self.used_2_0_0()
        self.write(D.FAILED, json.dumps({"when": 1797000000, "version": "2.0.0", "count": 1, "retry": False, "asked": False}))
        self.assertEqual(self.start(), ("fast", "gl"))
        self.assertEqual(self.tested, ["gl"])
        self.assertEqual(self.saved()["good"], {})

    def test_2_0_0_that_crashed_last_time_is_tested(self):
        self.used_2_0_0()
        self.write(D.TRIAL, "4242 shown")                                    # (2.0.0's mark, and that copy is gone)
        self.assertEqual(self.start(), ("fast", "gl"))
        self.assertEqual(self.tested, ["gl"])

    def test_1_7_drew_the_same_way(self):
        self.used_2_0_0(last_version="1.7.0")
        self.assertEqual(self.start(), ("fast", "vulkan"))
        self.assertEqual(self.tested, [])
        self.assertIn("drew here before in 1.7.0", D.summary())
        for old in ("1.6.0", "2.1.0", ""):                                   # (older versions drew in other ways)
            os.remove(self.file(D.STATE))
            self.used_2_0_0(last_version=old)
            self.tested = []
            self.start()
            self.assertEqual(self.tested, ["vulkan"], old)

    def test_safe_in_2_0_0_is_kept(self):
        self.used_2_0_0("software")
        self.assertEqual(self.start(), ("safe", ""))
        self.assertEqual(self.tested, [])
        self.assertEqual(D.state["reason"], "chosen in Settings")

    def test_a_copy_that_only_closes_decides_nothing(self):
        self.used_2_0_0()
        self.assertEqual(self.start("--quit"), ("safe", ""))
        self.assertEqual(self.start("--wipe-secrets"), ("safe", ""))
        self.assertFalse(os.path.exists(self.file(D.STATE)))
        self.assertEqual(self.start(), ("fast", "vulkan"))                   # (the first real start still knows 2.0.0's way)
        self.assertEqual(self.tested, [])

    def test_a_new_install_is_tested(self):
        self.write("config.json", json.dumps({"settings": {}, "accounts": []}))
        self.assertEqual(self.start(), ("fast", "vulkan"))
        self.assertEqual(self.tested, ["vulkan"])
        self.used_2_0_0()                                                    # (only before 2.1.0 has run here)
        self.tested.clear()
        self.version = "2.1.1"
        self.start()
        self.assertEqual(self.tested, ["vulkan"])

    def test_what_the_app_drew_needs_no_test_after_that(self):
        self.cards = list(AMD)
        self.assertEqual(self.start(), ("fast", "gl"))
        self.assertEqual(self.tested, ["gl"])
        D.state["software"] = True                                           # (GTK fell back to the processor)
        D.begin_trial()
        D.mark_shown()
        D.confirm_ok()
        self.assertEqual(self.saved()["good"], {})
        D.state["software"] = False
        D.begin_trial()
        D.mark_shown()                                                       # the window was on screen a while
        D.confirm_ok()
        self.version, self.tested = "2.2.0", []
        self.cards = [dict(AMD[0], driver="32.0.11021.1011")]
        self.assertEqual(self.start(), ("fast", "gl"))
        self.assertEqual(self.tested, [])
        self.assertEqual(os.environ["GSK_RENDERER"], "gl")
        self.assertIn("drew here before)", D.summary())

    def test_a_new_graphics_card_is_tested(self):
        self.used_2_0_0()
        self.start()
        self.cards = list(AMD)
        self.assertEqual(self.start(), ("fast", "gl"))
        self.assertEqual(self.tested, ["gl"])

    def test_a_crash_beats_what_worked_before(self):
        self.used_2_0_0()
        self.assertEqual(self.start(), ("fast", "vulkan"))
        self.crash_while("vulkan")
        self.assertEqual(self.start(), ("fast", "gl"))
        self.assertEqual(self.tested, ["gl"])
        self.assertEqual(D.state["just_failed"], "vulkan")
        self.assertNotIn("vulkan", json.dumps(self.saved()["good"]))
        # 2.0.0 went safe after a crash of its own (back on 2.0.0 for a while): the same
        D.set_choice_fast()
        self.used_2_0_0()
        os.remove(self.file(D.STATE))
        self.tested = []
        self.assertEqual(self.start(), ("fast", "vulkan"))                   # (2.0.0 drew fast: no test)
        self.write(D.FAILED, json.dumps({"when": 1797100000, "version": "2.0.0", "count": 1, "retry": False, "asked": False}))
        self.assertEqual(self.start(), ("fast", "gl"))
        self.assertEqual(self.tested, ["gl"])

    def test_picking_fast_always_tests(self):
        self.used_2_0_0()
        self.assertEqual(self.start(), ("fast", "vulkan"))
        D.set_choice_fast()                                                  # (2.0.0's settings are still there)
        self.assertEqual(self.start(), ("fast", "vulkan"))
        self.assertEqual(self.tested, ["vulkan"])
        self.cards = list(AMD)
        D.set_choice_fast()
        self.tested = []
        self.assertEqual(self.start(), ("fast", "gl"))
        self.assertEqual(self.tested, ["gl"])

    # ------------------------------------------------------------ choices, and the marks of 2.0.0
    def test_safe_in_settings(self):
        self.write("config.json", json.dumps({"settings": {"renderer": "software"}}))
        self.assertEqual(self.start(), ("safe", ""))
        self.assertEqual(self.tested, [])
        self.assertFalse(D.fast_failed())
        self.assertEqual(D.state["reason"], "chosen in Settings")

    def test_safe_drawing_shortcut(self):
        self.assertEqual(self.start("--safe-drawing"), ("safe", ""))
        self.assertNotIn("--safe-drawing", sys.argv)
        self.assertTrue(json.loads(self.text(D.FAILED))["asked"])
        self.assertTrue(D.fast_failed())
        # … and it stays safe until Fast is picked
        self.assertEqual(self.start(), ("safe", ""))
        self.assertEqual(self.tested, [])
        D.set_choice_fast()
        self.assertEqual(self.start(), ("fast", "vulkan"))

    def test_set_outside_the_app(self):
        os.environ["GSK_RENDERER"] = "gl"
        D.state.update(mode="default", reason="")
        D.choose()
        self.assertEqual(D.state["reason"], "set outside the app")
        self.assertEqual(os.environ["GSK_RENDERER"], "gl")
        self.assertNotIn("GDK_DEBUG", os.environ)

    def test_2_0_0_crash_mark_means_vulkan_crashed_here(self):
        self.write(D.FAILED, json.dumps({"when": 1797000000, "version": "2.0.0", "count": 1, "retry": False, "asked": False}))
        self.assertEqual(self.start(), ("fast", "gl"))
        self.assertEqual(self.tested, ["gl"])
        self.assertIn("vulkan", D.state["failed"])
        # counted once: the same mark doesn't count again
        self.assertEqual(len(self.saved()["crashed"]), 1)
        self.start()
        self.assertEqual(len(self.saved()["crashed"]), 1)

    def test_1_4_mark_counts_too(self):
        self.write(D.FAILED, "1797000000")
        self.assertEqual(self.start(), ("fast", "gl"))

    def test_2_0_0_trial_mark(self):
        self.write(D.TRIAL, "4242 shown")
        self.assertEqual(self.start(), ("fast", "gl"))
        self.assertEqual(D.state["just_failed"], "vulkan")
        self.write(D.TRIAL, "4243")
        self.start()
        self.assertEqual(D.state["just_failed"], "vulkan")

    def test_2_0_0_can_read_what_2_1_0_writes(self):
        """Going back to 2.0.0: it reads the trial mark as "pid [shown]" and stays safe while the crash mark is there."""
        self.start()
        D.state.update(mode="fast", option="gl")
        D.begin_trial()
        D.mark_shown()
        parts = self.text(D.TRIAL).split()
        self.assertEqual(int(parts[0]), os.getpid())
        self.assertIn("shown", parts[1:])
        self.crash_while("gl")
        self.start()
        mark = json.loads(self.text(D.FAILED))
        for key, kind in (("when", int), ("version", str), ("count", int), ("retry", bool), ("asked", bool)):
            self.assertIsInstance(mark[key], kind, key)


class Judge(unittest.TestCase):
    """What a test's copy said and how it ended, read the right way."""

    def said(self, renderer="GskVulkanRenderer", popup=None, small=None, picture="right"):
        return ["stage start", "stage loaded", "stage window made",
                f"result main={renderer} popup={popup or renderer} small={small or renderer} picture={picture} frames=40 popframes=9"]

    def test_ok(self):
        self.assertEqual(D.judge("vulkan", 0, self.said())["result"], "ok")
        self.assertEqual(D.judge("gl", 0, self.said("GskGLRenderer"))["result"], "ok")

    def test_another_renderer_means_unavailable(self):
        self.assertEqual(D.judge("vulkan", 0, self.said("GskCairoRenderer"))["result"], "unavailable")
        self.assertEqual(D.judge("gl", 0, self.said("GskVulkanRenderer"))["result"], "unavailable")

    def test_a_popup_that_couldnt(self):
        self.assertEqual(D.judge("vulkan", 0, self.said(small="GskCairoRenderer"))["result"], "partial")

    def test_wrong_colours(self):
        self.assertEqual(D.judge("gl", 0, self.said("GskGLRenderer", picture="wrong:0:(0,0,0,255)"))["result"], "wrong")

    def test_crash(self):
        r = D.judge("vulkan", 0xC0000005, ["stage start", "stage loaded", "stage window made"])
        self.assertEqual(r["result"], "crashed")
        self.assertEqual(r["detail"], "0xC0000005 access violation, after: window made")
        self.assertEqual(D.judge("vulkan", -11, ["stage start"])["detail"], "signal 11, after: start")
        self.assertEqual(D.judge("gl", 3, [])["result"], "crashed")                  # abort()
        # a crash while closing, after everything else went well, is still a crash
        self.assertEqual(D.judge("vulkan", 0xC0000005, self.said())["result"], "crashed")

    def test_a_mistake_in_the_test_is_not_the_drivers(self):
        r = D.judge("vulkan", 2, ["stage start", "error RuntimeError: no display"])
        self.assertEqual((r["result"], r["detail"]), ("broken", "RuntimeError: no display"))
        self.assertEqual(D.judge("vulkan", 0, ["stage start"])["result"], "broken")


class RealTest(unittest.TestCase):
    """drawing.probe() with real copies, made to crash, hang, fail or be slow on purpose (no screen needed)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="dfm-drawing-")
        env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY", "DFM_PROBE_TEST")}
        env["XDG_CONFIG_HOME"] = self.dir
        env["GDK_BACKEND"] = "none-at-all"        # no window may appear on this computer's screen
        for name, value in (("_env_before", env), ("WINDOWS", False)):
            p = mock.patch.object(D, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": self.dir, "DFM_PROBE_PYTHON": sys.executable})
        p.start()
        self.addCleanup(p.stop)

    def run_probe(self, test, limits=(20, 3)):
        D._env_before["DFM_PROBE_TEST"] = test
        began = time.monotonic()
        r = D.probe("vulkan", limits=limits)
        return r, time.monotonic() - began

    def test_crash(self):
        r, _ = self.run_probe("vulkan:crash@loaded")
        self.assertEqual(r["result"], "crashed")
        self.assertIn("after: loaded", r["detail"])
        with open(os.path.join(self.dir, "dadsfam-mail", D.TEST_LOG), encoding="utf-8") as f:
            log = f.read()
        self.assertIn("Fatal Python error", log)                           # where it crashed, for whoever looks

    def test_hang_is_stopped(self):
        r, took = self.run_probe("*:hang@loaded")
        self.assertEqual(r["result"], "hung")
        self.assertLess(took, 12)

    def test_slow(self):
        r, took = self.run_probe("vulkan:slow", limits=(2, 3))
        self.assertEqual(r["result"], "slow")
        self.assertLess(took, 12)

    def test_fail(self):
        r, _ = self.run_probe("vulkan:fail@loaded")
        self.assertEqual((r["result"], r["detail"]), ("broken", "RuntimeError: asked to fail"))

    def test_no_screen(self):
        r, _ = self.run_probe("")
        self.assertEqual(r["result"], "broken")

    def test_other_ways_dont_misbehave(self):
        r, _ = self.run_probe("gl:crash@loaded")
        self.assertEqual(r["result"], "broken")                             # (no screen here, but no crash either)


class CrashLog(unittest.TestCase):
    """crash.log: a crash and GTK's warnings go in, mail and addresses don't, and it stays small."""

    def run_child(self, code, home):
        env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
        env.update(XDG_CONFIG_HOME=home, HOME=home)
        return subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1])\n" + code, str(ROOT)],
                              env=env, capture_output=True, text=True, timeout=60)

    def read(self, home):
        with open(os.path.join(home, "dadsfam-mail", "crash.log"), encoding="utf-8") as f:
            return f.read()

    def test_warnings_go_in_without_mail_or_addresses(self):
        home = tempfile.mkdtemp(prefix="dfm-crashlog-")
        r = self.run_child("""
from dadsfam_mail import crashlog
crashlog.note("drawing: test of OpenGL: ok")
crashlog.start("drawing with OpenGL")
from gi.repository import GLib
def warn(text, level=GLib.LogLevelFlags.LEVEL_WARNING):
    GLib.log_variant("Gtk", level, GLib.Variant("a{sv}", {"MESSAGE": GLib.Variant("s", text)}))
warn("Failed to set text 'Dear Thandi, your parcel from the shop is waiting at the depot' from markup")
warn("link https://evil.example/track?id=123 and thandi@home.example")
warn("file %s/secret/place.txt" % __import__("os").path.expanduser("~"))
for i in range(80):
    warn("again and again %d" % i)
warn("just a message", GLib.LogLevelFlags.LEVEL_MESSAGE)
crashlog.stop()
""", home)
        self.assertEqual(r.returncode, 0, r.stderr)
        log = self.read(home)
        self.assertIn("DadsFam Mail", log.splitlines()[0])
        self.assertIn("drawing: test of OpenGL: ok", log)
        self.assertIn("Gtk-WARNING", log)
        self.assertNotIn("parcel from the shop", log)
        self.assertNotIn("thandi@home.example", log)
        self.assertNotIn("evil.example", log)
        self.assertNotIn(home, log)
        self.assertIn("[address]", log)
        self.assertNotIn("just a message", log)
        self.assertLessEqual(log.count("again and again"), 50)
        self.assertIn("again and again", r.stderr)                       # (GLib still writes them where it always did)
        if sys.platform != "win32":
            self.assertEqual(os.stat(os.path.join(home, "dadsfam-mail", "crash.log")).st_mode & 0o777, 0o600)

    def test_a_crash_says_where(self):
        home = tempfile.mkdtemp(prefix="dfm-crashlog-")
        r = self.run_child("""
from dadsfam_mail import crashlog
crashlog.start("drawing with Vulkan")
import faulthandler
faulthandler._sigsegv()
""", home)
        self.assertNotEqual(r.returncode, 0)
        log = self.read(home)
        self.assertIn("drawing with Vulkan", log)
        self.assertIn("Fatal Python error", log)

    def test_a_quiet_session_leaves_nothing(self):
        home = tempfile.mkdtemp(prefix="dfm-crashlog-")
        code = "from dadsfam_mail import crashlog\ncrashlog.start('x')\ncrashlog.stop()\n"
        self.run_child(code, home)
        self.assertEqual(self.read(home), "")
        # … but what an earlier session said stays
        self.run_child(code.replace("crashlog.stop()", "crashlog.note('something')\ncrashlog.stop()"), home)
        self.run_child(code, home)
        self.assertIn("something", self.read(home))
        self.assertEqual(self.read(home).count("---"), 1)

    def test_it_stays_small(self):
        home = tempfile.mkdtemp(prefix="dfm-crashlog-")
        os.makedirs(os.path.join(home, "dadsfam-mail"))
        with open(os.path.join(home, "dadsfam-mail", "crash.log"), "w") as f:
            f.write("x" * 300_000)
        self.run_child("from dadsfam_mail import crashlog\ncrashlog.start('x')\ncrashlog.note('new')\ncrashlog.stop()\n", home)
        self.assertLess(len(self.read(home)), 1000)
        self.assertTrue(os.path.exists(os.path.join(home, "dadsfam-mail", "crash.log.old")))


if __name__ == "__main__":
    unittest.main()
