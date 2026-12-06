"""The test suite must never touch the real %APPDATA%\\SSHWinManager.

tests/conftest.py points APPDATA at a throwaway folder; see there for why.
"""

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def test_app_data_lies_in_a_temporary_folder():
    from src.database import data_dir

    temp_root = Path(tempfile.gettempdir()).resolve()
    assert data_dir().resolve().is_relative_to(temp_root), (
        f"Tests would use the real app data in {data_dir()}"
    )
