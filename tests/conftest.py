"""Keep the test suite away from the real app data.

The app keeps its database, config and update downloads in
%APPDATA%\\SSHWinManager. Tests that call init_db() or AuthManager without a
tmp_path of their own used to work on that real folder: they wrote login
attempts into the developer's database and ran the database migrations of the
code under test on it. After the password hash change of 1.8.0 that left the
installed 1.7.2 unable to sign in automatically in single-user mode.

APPDATA is pointed at a throwaway folder here, before pytest imports any test
module, so every test runs against it. Tests that set APPDATA themselves with
monkeypatch still get their own tmp_path.
"""

import os
import shutil
import tempfile

import pytest

_TEST_APPDATA = tempfile.mkdtemp(prefix="neosshwinmanager-tests-")
os.environ["APPDATA"] = _TEST_APPDATA


def pytest_unconfigure(config):
    shutil.rmtree(_TEST_APPDATA, ignore_errors=True)


@pytest.fixture(autouse=True)
def _winfsp_installed(monkeypatch):
    """
    A mount stops early with "prereq_missing" when WinFsp is not installed.
    The GitHub runners have no WinFsp, so tests that fake sshfs.exe would
    pass here and fail there; they all see WinFsp as installed. Tests of the
    missing case set _has_winfsp themselves.
    """
    from src import sshfs_controller
    monkeypatch.setattr(sshfs_controller, "_has_winfsp", lambda: True)


@pytest.fixture(autouse=True)
def _no_policy_download(monkeypatch):
    """
    Every update check reads the signed update policy from GitHub first. Tests
    never fetch it: what the network holds must not change a result. Tests of
    the policy pass their own download to refresh().
    """
    from src import update_policy
    monkeypatch.setattr(update_policy, "_download", lambda: None)
    monkeypatch.setattr(update_policy, "_active", None)
