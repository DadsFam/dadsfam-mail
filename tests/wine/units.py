"""Tests without a window, with the Windows version's own Python: tests/wine/run.sh <app> 300 tests/wine/units.py tests.test_mime ..."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import rig  # noqa: E402

rig.prepare()
unittest.main(module=None, argv=["units"] + (sys.argv[1:] or ["tests.test_mime", "tests.test_spam", "tests.test_config", "tests.test_writing"]), verbosity=1)
