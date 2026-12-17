"""Exercise the Explorer handler without importing Windows/Qt dependencies."""

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import unittest

from src.utils.system_programs import system_program


class ExplorerLaunchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = Path(__file__).resolve().parents[1] / "src/ui/main_window.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        main = next(node for node in tree.body
                    if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
        method = next(node for node in main.body
                      if isinstance(node, ast.FunctionDef) and node.name == "_on_open_explorer")
        module = ast.Module(body=[method], type_ignores=[])
        cls.code = compile(ast.fix_missing_locations(module), str(source), "exec")

    def _handler(self, letter="X:", mounted=True, error=None):
        popen = Mock(side_effect=error)
        subprocess = SimpleNamespace(Popen=popen)
        namespace = {"subprocess": subprocess, "tr": lambda key, **kwargs: key,
                     "system_program": system_program}
        exec(self.code, namespace)
        fake = SimpleNamespace(
            _mgr=SimpleNamespace(get_by_id=Mock(return_value=SimpleNamespace(name="主机"))),
            _cards={"host": SimpleNamespace(is_mounted=mounted)},
            _effective_letter=Mock(return_value=letter),
            _set_status=Mock(), _err_popup=Mock(),
        )
        namespace["_on_open_explorer"](fake, "host")
        return fake, popen

    def test_drive_root_forms_launch_without_shell_or_path_probes(self):
        for letter in ("X:", "x:\\", "X:/"):
            with self.subTest(letter=letter):
                fake, popen = self._handler(letter)
                popen.assert_called_once_with([system_program("explorer.exe"), "X:\\"], close_fds=True)
                fake._set_status.assert_called_once()
                fake._err_popup.assert_not_called()

    def test_unmounted_connection_does_not_launch(self):
        fake, popen = self._handler(mounted=False)
        popen.assert_not_called()
        fake._set_status.assert_not_called()

    def test_launch_failure_shows_error_without_success_status(self):
        fake, popen = self._handler(error=OSError("Explorer unavailable"))
        fake._err_popup.assert_called_once_with(
            "explorer.failed.title", "X:\\\n\nExplorer unavailable")
        fake._set_status.assert_not_called()


if __name__ == "__main__":
    unittest.main()
