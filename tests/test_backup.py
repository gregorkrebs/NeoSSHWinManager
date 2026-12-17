"""The encrypted backup of a user's connections (src/backup.py)."""

import base64
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from src import backup  # noqa: E402
from src.config import Connection  # noqa: E402

PASSWORD = "correct horse battery"


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    import src.auth_manager as am
    from src.database import init_db
    monkeypatch.setattr(am, "is_keyring_available", lambda: False)
    init_db()

    def manager(name):
        am.AuthManager.register(name, f"{name}-password-1")
        return am.UserConnectionManager(am.AuthManager.authenticate(name, f"{name}-password-1"))
    return manager


def _fill(mgr):
    tpl = mgr.add(Connection(name="Hosting", host="", user="deploy", is_template=True,
                             groups="kunden"))
    web = mgr.add(Connection(name="web", host="web.example.org", user="deploy", port=2222,
                             password="Geheim-Passwort-42", drive_letter="W:", groups="kunden",
                             notes="Ansprechpartner: Frau Muster", template_id=tpl.id,
                             cli_access_enabled=True, cli_access_key="a" * 128))
    ftp = mgr.add(Connection(name="files", host="ftp.example.org", user="up", protocol="ftps",
                             password="ftp-pw"))
    mgr.save_snippets([
        {"id": "1", "name": "restart", "command": "systemctl restart nginx", "conn_id": web.id, "enter": True},
        {"id": "2", "name": "disk", "command": "df -h", "conn_id": None, "enter": False},
    ])
    return tpl, web, ftp


def test_round_trip_into_another_account(accounts):
    alice, bob = accounts("alice"), accounts("bob")
    tpl, web, ftp = _fill(alice)
    blob = backup.encrypt_backup(backup.payload_for(alice), PASSWORD)
    for secret in (b"Geheim-Passwort-42", b"web.example.org", b"Frau Muster", b"systemctl",
                   b"deploy", b"kunden"):
        assert secret not in blob
    payload = backup.decrypt_backup(blob, PASSWORD)
    assert "cli_access_key" not in json.dumps(payload)
    chosen = {c.id for c in backup.connections_in(payload)}
    assert backup.import_backup(bob, payload, chosen, in_use=set()) == (3, 2)
    got = {c.name: c for c in bob.get_all(include_templates=True)}
    assert set(got) == {"Hosting", "web", "files"}
    new_web = got["web"]
    assert (new_web.host, new_web.port, new_web.password, new_web.notes, new_web.groups) == \
        ("web.example.org", 2222, "Geheim-Passwort-42", "Ansprechpartner: Frau Muster", "kunden")
    assert new_web.id != web.id and new_web.template_id == got["Hosting"].id
    assert got["Hosting"].is_template and got["files"].protocol == "ftps"
    assert not new_web.cli_access_enabled and not new_web.cli_access_key
    snippets = {s["name"]: s for s in bob.get_snippets()}
    assert snippets["restart"]["conn_id"] == new_web.id and snippets["disk"]["conn_id"] is None


def test_import_into_the_same_account_keeps_names_and_letters_apart(accounts):
    alice = accounts("alice")
    tpl, web, ftp = _fill(alice)
    payload = backup.decrypt_backup(backup.encrypt_backup(backup.payload_for(alice), PASSWORD),
                                    PASSWORD)
    added = backup.import_backup(alice, payload, {web.id}, in_use={"W:"})
    assert added == (1, 1)                          # the copy gets its own snippet
    names = sorted(c.name for c in alice.get_connections())
    assert names == ["files", "web", "web 2"]
    copy = next(c for c in alice.get_connections() if c.name == "web 2")
    assert copy.drive_letter != "W:" and copy.template_id is None   # template not chosen


def test_only_chosen_connections_and_their_snippets(accounts):
    alice, bob = accounts("alice"), accounts("bob")
    tpl, web, ftp = _fill(alice)
    payload = backup.decrypt_backup(backup.encrypt_backup(backup.payload_for(alice), PASSWORD),
                                    PASSWORD)
    assert backup.import_backup(bob, payload, {ftp.id}, set()) == (1, 1)    # only "disk"
    assert [s["name"] for s in bob.get_snippets()] == ["disk"]


def test_wrong_password_and_changed_bytes_are_refused():
    payload = {"format": backup.FORMAT, "version": 1, "connections": [], "snippets": []}
    blob = backup.encrypt_backup(payload, PASSWORD)
    with pytest.raises(backup.BackupPasswordError):
        backup.decrypt_backup(blob, PASSWORD + "x")
    doc = json.loads(blob)
    data = bytearray(base64.b64decode(doc["data"]))
    data[5] ^= 1
    with pytest.raises(backup.BackupPasswordError):
        backup.decrypt_backup(json.dumps(dict(doc, data=base64.b64encode(data).decode())).encode(),
                              PASSWORD)
    lowered = dict(doc, kdf=dict(doc["kdf"], iterations=1))      # weaker header: not accepted
    with pytest.raises(backup.BackupPasswordError):
        backup.decrypt_backup(json.dumps(lowered).encode(), PASSWORD)
    assert backup.decrypt_backup(blob, PASSWORD) == payload


@pytest.mark.parametrize("change", [
    {"format": "other"}, {"version": 2}, {"kdf": {"name": "pbkdf2"}},
    {"kdf": {"name": "argon2id", "iterations": 3, "memory_kib": 10 ** 8, "lanes": 4, "salt": "AAAAAAAAAAA="}},
    {"kdf": {"name": "argon2id", "iterations": True, "memory_kib": 65536, "lanes": 4, "salt": "AAAAAAAAAAA="}},
    {"cipher": {"name": "aes-256-gcm", "nonce": "short"}},
    {"data": 5},
])
def test_unusable_files_are_refused(change):
    blob = backup.encrypt_backup({"connections": []}, PASSWORD)
    doc = dict(json.loads(blob), **change)
    with pytest.raises(backup.BackupFormatError):
        backup.decrypt_backup(json.dumps(doc).encode(), PASSWORD)
    with pytest.raises(backup.BackupFormatError):
        backup.decrypt_backup(b"\xff\xfe not json", PASSWORD)


def test_password_is_required():
    with pytest.raises(ValueError):
        backup.encrypt_backup({"connections": []}, "short")
    with pytest.raises(ValueError):
        backup.encrypt_backup({"connections": []}, "")


def test_file_is_written_for_this_account(tmp_path):
    path = str(tmp_path / "x.neossh")
    backup.write_backup(path, b"data")
    assert open(path, "rb").read() == b"data" and not os.path.exists(path + ".tmp")
    assert backup.read_backup(path) == b"data"


def test_password_dialog(monkeypatch):
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from src.ui.dialogs.backup_dialogs import BackupPasswordDialog
    dlg = BackupPasswordDialog(None, "t", "lead", confirm=True, min_length=10)
    dlg._first.setText("kurz")
    dlg.accept()
    assert dlg.result() == 0 and "10" in dlg._error.text()
    dlg._first.setText("lang-genug-123")
    dlg._second.setText("anders-123456")
    dlg.accept()
    assert dlg.result() == 0 and dlg._error.text()
    dlg._second.setText("lang-genug-123")
    dlg.accept()
    assert dlg.result() == 1 and dlg.password() == "lang-genug-123"
    one = BackupPasswordDialog(None, "t", "lead", confirm=False)
    one._first.setText("x")
    one.accept()
    assert one.result() == 1                          # opening: any length
    assert app is not None


def test_import_list_shows_the_backup(accounts):
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from src.ui.dialogs.filezilla_import_dialog import BackupImportDialog
    alice = accounts("alice")
    tpl, web, ftp = _fill(alice)
    payload = backup.decrypt_backup(backup.encrypt_backup(backup.payload_for(alice), PASSWORD),
                                    PASSWORD)
    rows = backup.backup_sites(backup.connections_in(payload))
    dlg = BackupImportDialog([], rows, r"C:\x\backup.neossh")
    assert dlg._choose_btn.isHidden()
    assert sorted(s.conn.name for s in dlg.selected()) == ["Hosting", "files", "web"]
    dup = BackupImportDialog(alice.get_all(include_templates=True), rows, r"C:\x\b.neossh")
    assert "web" not in {s.conn.name for s in dup.selected()}       # already there
    assert app is not None
