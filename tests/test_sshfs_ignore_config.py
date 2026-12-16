"""Dependency-free checks for the opt-in SSHFS config bypass."""
import ast
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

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
        from src import sshfs_controller
        # _mount_direct imports it (and paramiko) lazily; load it before
        # threading.Thread is replaced below.
        import src.sftp_client  # noqa: F401

        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp, "id_ed25519")
            key.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\n", encoding="utf-8")
            key_path = str(key).replace("\\", "/")
            conn = Connection(name="Server", host="example.test", user="alice",
                              auth_method="key", key_path=key_path,
                              remote_path="/home/alice", drive_letter="X:")
            proc = Mock()
            proc.poll.return_value = 1
            proc.returncode = 1
            popen = Mock(return_value=proc)
            host_key_checks = []
            with patch.object(sshfs_controller, "_find_sshfs_exe", return_value="C:/sshfs.exe"), \
                 patch.object(sshfs_controller, "_drive_letter_in_use", return_value=False), \
                 patch.object(sshfs_controller, "_sshfs_log_path",
                              return_value=str(Path(tmp, "sshfs-X.log"))), \
                 patch.object(sshfs_controller, "detect_remote_os", return_value=None), \
                 patch.object(sshfs_controller, "confirm_host_key",
                              side_effect=lambda *a, **kw: host_key_checks.append(a)), \
                 patch.object(sshfs_controller.subprocess, "Popen", popen), \
                 patch.object(sshfs_controller.threading, "Thread"), \
                 patch.object(sshfs_controller.time, "sleep"):
                controller = sshfs_controller.SSHFSController()
                with patch.object(controller, "_stop_mount_process"):
                    for enabled in (False, True):
                        with self.subTest(enabled=enabled):
                            if enabled:
                                controller._mount_direct(conn, ignore_config=True)
                            else:
                                controller._mount_direct(conn)
                            cmd = popen.call_args.args[0]
                            self.assertEqual("-F" in cmd, enabled)
                            if enabled:
                                self.assertEqual(cmd[cmd.index("-F") + 1], "/dev/null")
                            # The config bypass leaves the host key policy alone.
                            self.assertIn("-oStrictHostKeyChecking=yes", cmd)
                            self.assertTrue(any(a.startswith("-oUserKnownHostsFile=") for a in cmd))
                            self.assertIn(f"-oIdentityFile={key_path}", cmd)
            self.assertEqual(len(host_key_checks), 2)

    def test_mount_and_worker_forward_option(self):
        mount = extract("src/sshfs_controller.py", "mount",
                        dict(Connection=Connection, MountResult=object))
        controller = MagicMock()
        controller._mount_direct.return_value.success = False
        mount(controller, Mock(), ignore_config=True)
        self.assertTrue(controller._mount_direct.call_args.kwargs["ignore_config"])
        run = extract("src/ui/worker.py", "run", {})
        worker = SimpleNamespace(conn=SimpleNamespace(id="test"), controller=Mock(),
                                 disable_cache=False, ignore_config=True, reconnect=True,
                                 finished=Mock())
        run(worker)
        worker.controller.mount.assert_called_once_with(
            worker.conn, disable_cache=False, ignore_config=True, reconnect=True)

    def test_database_migration_and_upsert(self):
        # A database in a temporary folder only: never open or change a user's
        # database or its ACLs.
        from src import auth_manager, database

        opened = []
        real_get_connection = database.get_connection

        def get_connection():
            conn = real_get_connection()
            opened.append(conn)
            return conn

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp, "neo.sqlite")
            with patch.object(database, "get_db_path", return_value=db_path), \
                 patch.object(database, "_set_secure_permissions"), \
                 patch.object(database, "get_connection", get_connection), \
                 patch.object(auth_manager, "get_connection", get_connection):
                database.init_db()
                with database.get_connection() as db:
                    db.execute("INSERT INTO users (id, username, pw_hash, pw_salt, enc_key_enc, enc_key_iv) "
                               "VALUES ('test', 'test', '', '', '', '')")
                    db.execute("INSERT INTO app_settings (user_id) VALUES ('test')")
                    # Emulate an old installation; the migration keeps its row.
                    db.execute("ALTER TABLE app_settings DROP COLUMN sshfs_ignore_config")
                database.init_db()
                manager = auth_manager.UserConnectionManager(SimpleNamespace(id="test"))
                self.assertFalse(manager.get_settings().sshfs_ignore_config)
                for enabled in (True, False):
                    manager.save_settings(AppSettings(sshfs_ignore_config=enabled))
                    self.assertEqual(manager.get_settings().sshfs_ignore_config, enabled)
                with database.get_connection() as db:
                    db.execute("DELETE FROM app_settings")
                manager.save_settings(AppSettings(sshfs_ignore_config=True))
                self.assertTrue(manager.get_settings().sshfs_ignore_config)
            # Windows cannot remove the folder while a connection holds the file.
            for conn in opened:
                conn.close()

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
