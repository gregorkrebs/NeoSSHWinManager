"""Dependency-free checks for the opt-in SSHFS config bypass."""
import ast
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, mock_open, patch

from src.config import AppSettings, Connection

ROOT = Path(__file__).resolve().parents[1]


def extract(path, name, namespace):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)
    module = ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[]))
    exec(compile(module, str(path), "exec"), namespace)
    return namespace[name]


class IgnoreSshConfigTests(unittest.TestCase):
    def test_model_defaults_and_round_trip(self):
        self.assertFalse(AppSettings().sshfs_ignore_config)
        self.assertFalse(AppSettings.from_dict({}).sshfs_ignore_config)
        settings = AppSettings(sshfs_ignore_config=True)
        self.assertTrue(AppSettings.from_dict(settings.to_dict()).sshfs_ignore_config)

    def test_mount_arguments_and_host_key_policy(self):
        conn = Connection(name="Server", host="example.test", user="alice",
                          auth_method="key", key_path="C:/keys/id_ed25519")
        proc = Mock()
        proc.poll.return_value = 1
        popen = Mock(return_value=proc)
        namespace = dict(Connection=Connection, MountResult=lambda *a: a,
                         os=os, subprocess=subprocess, time=time, threading=threading,
                         _find_sshfs_exe=lambda: "C:/SSHFS-Win/bin/sshfs.exe",
                         _drive_letter_in_use=lambda _: False,
                         looks_like_windows_path=lambda _: False,
                         detect_remote_os=lambda *a: None,
                         _is_safe_remote_path=lambda _: True,
                         _is_safe_label=lambda _: True,
                         _ssh_host_key_check_option=lambda: "StrictHostKeyChecking=accept-new")
        direct = extract("src/sshfs_controller.py", "_mount_direct", namespace)
        controller = Mock()
        logger_module = SimpleNamespace(logger=Mock())
        with patch.dict("sys.modules", {"src.app_logger": logger_module}), \
             patch.object(subprocess, "Popen", popen), \
             patch.object(threading, "Thread"), \
             patch.object(os.path, "exists", return_value=True), \
             patch("builtins.open", mock_open(read_data="private key header\n")):
            for enabled in (False, True):
                with self.subTest(enabled=enabled):
                    if enabled:
                        direct(controller, conn, ignore_config=True)
                    else:
                        direct(controller, conn)
                    cmd = popen.call_args.args[0]
                    self.assertEqual("-F" in cmd, enabled)
                    if enabled:
                        self.assertEqual(cmd[cmd.index("-F") + 1], "/dev/null")
                    self.assertIn("-oStrictHostKeyChecking=accept-new", cmd)
                    self.assertTrue(any(a.startswith("-oUserKnownHostsFile=") for a in cmd))
                    self.assertIn("-oIdentityFile=C:/keys/id_ed25519", cmd)
                    self.assertNotIn("-oStrictHostKeyChecking=no", cmd)

    def test_mount_and_worker_forward_option(self):
        mount = extract("src/sshfs_controller.py", "mount",
                        dict(Connection=Connection, MountResult=object))
        controller = Mock()
        controller._mount_direct.return_value.success = False
        mount(controller, Mock(), ignore_config=True)
        self.assertTrue(controller._mount_direct.call_args.kwargs["ignore_config"])
        run = extract("src/ui/worker.py", "run", {})
        worker = SimpleNamespace(conn=SimpleNamespace(id="test"), controller=Mock(),
                                 disable_cache=False, ignore_config=True, finished=Mock())
        run(worker)
        worker.controller.mount.assert_called_once_with(
            worker.conn, disable_cache=False, ignore_config=True)

    def test_database_migration_and_upsert(self):
        # In-memory database only: never open or change a user's database/ACLs.
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row

        @contextmanager
        def get_connection():
            yield db

        namespace = dict(get_db_path=lambda: Path("unused.sqlite"),
                         _set_secure_permissions=Mock(), get_connection=get_connection,
                         _db_logger=Mock(), AppSettings=AppSettings)
        init_db = extract("src/database.py", "init_db", namespace)
        init_db()
        db.execute("INSERT INTO users (id, username, pw_hash, pw_salt, enc_key_enc, enc_key_iv) "
                   "VALUES ('test', 'test', '', '', '', '')")
        db.execute("INSERT INTO app_settings (user_id) VALUES ('test')")
        # Emulate an old installation and verify migration preserves its row.
        db.execute("ALTER TABLE app_settings DROP COLUMN sshfs_ignore_config")
        init_db()
        manager = SimpleNamespace(_user=SimpleNamespace(id="test"))
        load = extract("src/auth_manager.py", "get_settings", namespace)
        save = extract("src/auth_manager.py", "save_settings", namespace)
        self.assertFalse(load(manager).sshfs_ignore_config)
        for enabled in (True, False):
            save(manager, AppSettings(sshfs_ignore_config=enabled))
            self.assertEqual(load(manager).sshfs_ignore_config, enabled)
        db.execute("DELETE FROM app_settings")
        save(manager, AppSettings(sshfs_ignore_config=True))
        self.assertTrue(load(manager).sshfs_ignore_config)

    def test_translations_and_settings_ui_wiring(self):
        for path in (ROOT / "src/translations").glob("*.json"):
            catalog = json.loads(path.read_text(encoding="utf-8"))
            self.assertTrue(catalog["settings.sshfs_ignore_config"])
            self.assertTrue(catalog["settings.sshfs_ignore_config.hint"])
        for path, widget in (("src/ui/main_window.py", "_sf_sshfs_ignore_config"),
                             ("src/ui/dialogs/settings_dialog.py", "_sshfs_ignore_config")):
            tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
            assignments = [n for n in ast.walk(tree) if isinstance(n, ast.keyword)
                           and n.arg == "sshfs_ignore_config"]
            self.assertTrue(any(isinstance(n.value, ast.Call)
                                and isinstance(n.value.func, ast.Attribute)
                                and isinstance(n.value.func.value, ast.Attribute)
                                and n.value.func.value.attr == widget for n in assignments))


if __name__ == "__main__":
    unittest.main()
