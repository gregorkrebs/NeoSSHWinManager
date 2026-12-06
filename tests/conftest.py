"""Keep the test suite away from the real app data.

The app keeps its database, config and update downloads in
%APPDATA%\\SSHWinManager. Tests that call init_db() or AuthManager without a
tmp_path of their own used to work on that real folder: they wrote login
attempts into the developer's database and ran the database migrations of the
code under test on it. After the password hash change of 1.7.3 that left the
installed 1.7.2 unable to sign in automatically in single-user mode.

APPDATA is pointed at a throwaway folder here, before pytest imports any test
module, so every test runs against it. Tests that set APPDATA themselves with
monkeypatch still get their own tmp_path.
"""

import os
import shutil
import tempfile

_TEST_APPDATA = tempfile.mkdtemp(prefix="neosshwinmanager-tests-")
os.environ["APPDATA"] = _TEST_APPDATA


def pytest_unconfigure(config):
    shutil.rmtree(_TEST_APPDATA, ignore_errors=True)
