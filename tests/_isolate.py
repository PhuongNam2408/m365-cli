"""Imported first by every test module: M365_HOME -> a temp dir, so tests never touch the real ~/.m365."""
import atexit
import os
import shutil
import tempfile

if "M365_HOME_TEST_TMP" not in os.environ:
    _d = tempfile.mkdtemp(prefix="m365_home_")
    os.environ["M365_HOME"] = _d
    os.environ["M365_HOME_TEST_TMP"] = _d
    atexit.register(shutil.rmtree, _d, ignore_errors=True)
