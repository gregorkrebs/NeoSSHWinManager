# Changelog

What changed in each version of NEO SSH-Win Manager, newest first.

Each release starts with what changes for you when you update. The full technical notes, for contributors and anyone tracking a particular fix, are in the "Technical details" block below it.

Version numbers follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html): the middle number goes up for new features, the last one for fixes only. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

---

## [Unreleased]

### What changes for you

- **The app asks about changed host keys of `\\sshfs` drives.** NEO SSHFS-Win, the drop-in replacement for SSHFS-Win, checks the server's host key for drives on `\\sshfs` paths, such as those connected in Explorer or with `net use`. While the server shows another key than the known one, it does not connect the drive. The app now shows which drive was not connected, the known and the new fingerprint, and lets you accept the new key, reject it or decide later. Drives connected in the app are not affected; they check host keys themselves, as before. With SSHFS-Win nothing changes.
- **Outdated versions say so.** If a version is no longer supported or has a known security problem, the app shows a banner at the top of the main window and a notice in the update window, with "Update now". For a security problem it also asks once at the start when no update window came up. You can always continue working. The notice comes from a signed file in the repository; administrators can turn it off with the registry value `DisableUpdateNotices` = 1 under `HKLM` or `HKCU\Software\Policies\NeoSSHWinManager`.

<details>
<summary>Technical details</summary>

- New `src/neo_hostkeys.py`: reads the requests with `sshfs-win.exe hostkey list --json` (format version 1) and passes the decision on with `hostkey accept NAME --fingerprint FP` or `hostkey reject NAME`, without a window and without standard input. The fingerprint is the one shown in the dialog; if the request holds another key by then, NEO SSHFS-Win changes nothing.
- `MainWindow._check_hostkey_requests()` runs 3 seconds after the start and with every mount-state poll. It only reads the modification time of `%ProgramData%\SSHFS-Win\hostkeys\<SID>` and starts `sshfs-win.exe` in a `CallWorker` when that changed. Without the folder (SSHFS-Win, or no `\\sshfs` drive yet) nothing runs. Each request (name, fingerprint, time) is asked about once per session; a new refused mount asks again.
- New `HostKeyRequestDialog`: plain text only (`PlainLabel`). "Decide later" is the default; Enter, Escape and closing decide nothing; "Accept new key" is red and needs a click. New keys `hostkey_request.*` in all languages.
- Tests: `tests/test_neo_hostkeys.py`.
- New `src/update_policy.py`: every update check first reads `update-policy.json` from `main` (raw.githubusercontent.com). Accepted only with an Ed25519 signature of a key in `PUBLIC_KEYS`, a serial not lower than the highest one accepted on this PC (kept in `config.json`), and `expires` no more than 400 days after `issued` and not passed. Plain text only, at most 500 characters per language, no control or bidi characters, at most 20 rules, no unknown fields. The last accepted file is kept in `%APPDATA%\SSHWinManager\update_policy.json` for offline starts and checked again on every use. Never raises; a missing or broken file means no notice.
- Levels `unsupported` (amber banner, can be hidden for the session) and `insecure` (red banner, stays; a question with "Open download page" and "Continue anyway" when the start brought no update window). The texts are shown with `PlainLabel`. "Update now" runs the app's own update check, the download page is fixed in the code.
- New `scripts/update_policy.py` (`keygen`, `sign`, `show`) and `docs/update-policy.md`. The first `update-policy.json` (serial 1, no rules) expires on 30 June 2027.
- New keys `policy.*` in all languages. Tests: `tests/test_update_policy.py`; `tests/conftest.py` keeps every test from fetching the real file.
- Pillow is no longer in `requirements.txt`: nothing imports it, and it was never part of the executables. CVE-2026-137940, which has no fixed version yet, never affected the app.
- pwinput is no longer in `requirements.txt` either; no code ever imported it. packaging is listed now: the updater and the update notices import it, and until now it only came along with PyInstaller and pytest.
- New `.github/dependabot.yml`: weekly grouped updates for the Python packages and the GitHub Actions, seven days after a release at the earliest. New workflow `tests.yml` runs the test suite for every pull request and every push to `main`.

</details>

---

## [1.9.0]

New features for everyday work: the terminal in a window of its own, search, copy and paste, font size and command snippets in the terminal, SSH keys set up in one step, notes and your own order in the connection list, imports from the OpenSSH configuration and PuTTY, a tray menu per host, an encrypted backup of your connections and WinFsp updates from within the app. Also Ukrainian as the twelfth language, a language choice after every update, and fixes from a fifth security review: files from a server that run in an interpreter, the terminal of the wrong host, and several things in the terminal, the login and the CLI that did not work.

### What changes for you

- **The integrated terminal can open in a window of its own.** Settings → Terminal → "Show the integrated terminal": side panel (as before) or own window. Every host gets one window with its sessions as tabs; closing it ends them. The window keeps its size and position.
- **Search the terminal output** with Ctrl+Shift+F, including what has scrolled out of view.
- **Copy and paste in the terminal**: Ctrl+C copies selected text (without a selection the server still gets Ctrl+C), Ctrl+V pastes, and the right mouse button opens copy, paste, select all and search.
- **Change the terminal's font size** with Ctrl+Plus and Ctrl+Minus or Ctrl+mouse wheel (Ctrl+0 resets it), or in the settings. It applies to every open terminal.
- **Command snippets**: save commands you use often, for every connection or just one, and type them into the session with a click on "Snippets". Optionally they run right away.
- **Set up an SSH key in one step.** "Set up SSH key…" in the connection form creates a key on this PC, puts it on the server and switches the connection to it, once logging in with it works. Nothing changes if it does not.
- **Notes per connection**, shown in the details and found by the search above the list.
- **Sort the connection list by drag and drop.** The order is kept, also in the tray menu.
- **Import from the OpenSSH configuration (`~/.ssh/config`) and from PuTTY's saved sessions**, next to the FileZilla import.
- **A tray menu per host**: connect or disconnect its drive, open it in Explorer, open the terminal or the file browser. FTP hosts offer the file browser.
- **Encrypted backup**: Settings → Backup exports your connections, templates (with passwords, groups and notes) and snippets into a file protected by a password of your choice, and imports them again, for example on another PC. The file is always encrypted.
- **Up-to-date libraries**: Qt 6.12 and Qt WebEngine 6.140, xterm.js 6 for the integrated terminal, paramiko 5, cryptography 51 with OpenSSL 4.1, websockets 17 and others. With servers from OpenSSH 9.9 on, the terminal and the file browser use a key exchange that is also meant to resist future quantum computers (`mlkem768x25519-sha256`). The integrated terminal now has a slim scroll bar that shows where you are in the output.
- **Very old SSH servers no longer open in the terminal and the file browser.** They only sign or exchange keys with SHA-1 (`ssh-rsa`, `diffie-hellman-group14-sha1`), which paramiko 5 removed as unsafe: for example OpenSSH before 7.2 (2016) with only an RSA host key, or old NAS and routers. Drives still connect to them, as they use the OpenSSH of SSHFS-Win.
- **Update an outdated WinFsp from the app.** The notice about a WinFsp with known security holes has "Update now": the app downloads the official setup, checks it and opens it. Drives connected in the app are disconnected right before that and connected again afterwards. The download page stays as the other way, and after "Later" you find the update in the settings under "Updates".
- **Ukrainian** is the twelfth language.
- **You choose the language after every installation and update.** The setup no longer preselects one, and on the first start of a new version the app asks itself, also after an update from within the app and in the portable version. It does not ask again when the setup of this version already did. The choice applies to the sign-in screen at once.
- **Help opens in the language of the app** where the website has it, otherwise in English.
- **`.pyc` and `.pyo` files from a server ask before they run.** Windows opens them with the Python launcher, which also runs plain source code saved under these names. The app now checks the program Windows assigns to every file type, not only to known ones: a file that opens in Python, Perl, Ruby, PHP, Lua, Tcl, AutoHotkey or AutoIt counts as a program, whatever its extension.
- **The terminal of a host no longer shows the session of another host.** Opening the terminal of a host without a session left the shell of the host opened before on screen, under the new host's name, and what you typed ran on that other server. The terminal now stays empty until the new session is up. A session that comes up while you look at another host stays in the background, and cancelling the login question goes back to the host's details.
- **Terminal: a session that ended is shown at once.** After `exit`, a server restart or a lost network, "Session closed" and "Reconnect" appeared only after the next key press; until then the terminal looked frozen.
- **Terminal: dropping a file onto it no longer ends the session.** The file replaced the terminal page, and the session could not be reached any more.
- **Terminal: hyperlinks work** (`ls --hyperlink`, gcc, systemd). They asked and then opened nothing. As their text can differ from where they lead, the app shows the address first, with host names spelled in plain letters (Punycode) so that a look-alike name stands out, and opens it in your browser if you agree. Only http and https addresses.
- **FTP: names that begin with a space are taken as they are.** Deleting the folder ` backup` emptied and deleted `backup`. A link whose name contains ` -> ` is left out of the listing, as the line does not show where its name ends: deleting `a -> b -> c` deleted the file `a`.
- **A lockout no longer blocks other accounts.** After too many wrong passwords for one name, the name field was locked too, so nobody could sign in on the PC until the lockout ran out (up to 7 days). Only the password of that name is locked now. A new account does not take over the lockout of a deleted account with the same name, and wrong guesses for a name before its account existed do not count.
- **Starting the app a second time brings the app to the front**, not a browser window that shows the app's website.
- **CLI: vim, less and htop fit the console window** and follow when you resize it. The session always told the server 220 × 50 characters.
- **"Restart Explorer" only restarts your own Explorer.** Run with administrator rights, the app could also end the Explorer of other users signed in to the PC, for example over Remote Desktop. The same happened after "Fix ghost drives".

<details>
<summary>Technical details</summary>

#### Terminal

- `assets/terminal/term-tools.js` (search over the buffer with cell columns for wide characters, key mapping, font limits) runs without the DOM and is tested with node (`tests/test_terminal_tools.py`). The page gets its new texts as JSON; Ctrl+F stays with the shell (bash, less, vim), AltGr is never taken. Clipboard access goes through `TerminalWebBridge.copyText/clipboardText`. Checked in headless Edge with the real xterm.js.
- `terminal_font_size` (8–32) and `terminal_display` ("panel"/"window") are new per-user settings with database columns. `TerminalWindow` (new) shows the panels of one host; MainWindow keeps the sessions and decides the place with `_terminal_location()`: where the host's sessions are, else the setting.
- Snippets (`src/snippets.py`) are one encrypted JSON document per user (`snippets_enc`); the page types them with `term.paste()`, Enter only when asked.
- The terminal stack got an empty page (`terminalBlank`). `_show_terminal_of()` shows the active tab of the host or that page; `_open_terminal_panel()` calls it before a new session starts and opens the host's details when no session was started. `_on_terminal_connected()` only shows the new session when its host is the one in the panel; in a host's own window it becomes the active tab.
- `TerminalBridgeServer._ssh_to_ws()` closes the WebSocket (1000, "Session ended") after the last output of an ended channel.
- New `TerminalPage` (a `QWebEnginePage`): `NavigateOnDropEnabled` is off, and `acceptNavigationRequest()` accepts only the first main-frame navigation, the `data:` URL of `setHtml()`. The page also cancels `dragover` and `drop`.
- xterm.js gets a `linkHandler` (http and https only) that calls the new slot `TerminalWebBridge.openLink()`. It shows the encoded address (`QUrl.toEncoded()`, hosts in Punycode, a break allowed every 60 characters) in a `StyledMessageBox` and opens it with `QDesktopServices` on "Open in browser". The default handler used `confirm()` and `window.open()`, which do nothing in the embedded page. New keys `terminal.open_link.*` in all languages.

#### Connections

- `notes_enc`/`notes_iv` columns; `UserConnectionManager.set_order()`; `src/ui/card_order.py` handles the drag and drop (`reordered()`, `CardDragController`).
- `src/key_setup.py`: Ed25519 via `cryptography`, OpenSSH format, owner-only DACL; `authorized_keys` appended once, taken out again when the test login with the key fails. Checked with Windows OpenSSH (`sftp.exe`, BatchMode) and a real sshfs mount, also from a user folder like "Jörg Müller".
- `src/connection_import.py` reads `~/.ssh/config` like OpenSSH (first value wins over all matching Host blocks, negation, Include, Match skipped) and PuTTY's sessions from the registry; `FileZillaImportDialog` takes texts and reader from class attributes for the new dialogs.
- `src/backup.py`: JSON file with Argon2id parameters, salt and nonce in an authenticated header and AES-256-GCM data; minimum password length 10; Argon2id parameters above sane limits are refused. Import gives new ids and remaps template links and snippets.

#### Tray

- `SystemTray.update_connections_menu()` builds a submenu per connection; `_open_terminal_from_tray()` and `_open_file_browser_from_tray()` bring the main window to the front where needed.

#### Languages

- `src/translations/uk.json` and the aliases `ukrainian`, `українська` and `ua`.
- `src/language_choice.py` asks once per app version with `LanguageChoiceDialog` (nothing selected), unless the setup of this version wrote its version into `install_prefs.json`. The choice seeds the first account of a new installation and is applied to the user who signs in next.
- `help_links.help_url()` picks the page in the UI language, English where the site has none (Arabic).
- `uk.json` also has the 71 texts added to the other languages while it was written (reviews, prerequisite installer, FileZilla import), and no longer the three `prereq.dialog.text_*` that #61 removed. `LanguageChoiceDialog` shows its texts with `PlainLabel`.

#### Opening files from the server

- `runs_on_open()` asks Windows for the program of every type. A type outside `_RUNS_ON_OPEN` and `PATHEXT` counts as running when that program is an interpreter (`_INTERPRETERS`: Python, Perl, Ruby, PHP, Lua, Tcl, AutoIt, AutoHotkey, the Windows script hosts, ...); for listed types `_SCRIPT_HOSTS` also counts Explorer, rundll32, mmc, control and hh, which open archives and pictures too. `_is_one_of()` ignores version numbers (`python3.12.exe`). `.pyc` and `.pyo` are listed: `py.exe` runs plain source saved under these names on any Python version.

#### FTP, accounts, start and CLI

- `_UNIX_LIST_RE` expects exactly one space between the date and the name; `\s+` dropped the leading spaces of the name. `_parse_list_line()` leaves out link lines with more than one ` -> `.
- `LoginDialog` locks only the password field; changing the name ends the countdown when the lockout was for another name (`_on_login_user_changed()`). New `_forget_login_attempts()` in `auth_manager`, called by `admin_reset_password()`, `delete_user()` and `register()`.
- `single_instance.is_app_window()` requires the title and the program of the window's process (`QueryFullProcessImageNameW`) to be this app's.
- The CLI opens its PTY with the console size (`shutil.get_terminal_size()`) and passes changes on with `resize_pty()`, checked at most every 0.25 s (`_ConsoleSizeWatch`).
- `restart_explorer()` ends only the Explorer of the own session (`taskkill /FI "SESSION eq <id>"`, id from `ProcessIdToSessionId`) and does nothing when the session cannot be read.

#### Hardening

- The IPC listener creates every pipe instance with `FILE_FLAG_FIRST_PIPE_INSTANCE`, not only the first, and closes each instance in a `finally`. A name taken by another process between two requests is not joined. Clients connect with `SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION`, so a server can identify them but not act under their account.
- New `src/utils/system_programs.py`: `explorer.exe`, `taskkill.exe`, `net.exe` and `label.exe` are started from the Windows folder (`%SystemRoot%`) by full path. Windows searches the folder of the app and the current folder first for a bare program name.
- The release workflow checks out with `persist-credentials: false`, so the token is not stored in `.git/config` for later steps.
- `cryptography` 48.0.1: its wheels bring a fixed OpenSSL (GHSA-537c-gmf6-5ccf).
- Removed modules nothing used: `settings_dialog.py`, `add_edit_dialog.py`, `system_info_dialog.py`, `loading_overlay.py` and `UserManagementDialog`. `tests/test_ui_translations.py` checks every module for fixed texts now and fails if a removed one comes back.
- New `tests/test_fifth_review.py`; tests that expected bare program names now expect full paths.

#### WinFsp update

- New `WinfspUpdateDialog`; it shares the new base `SetupDialog` with `PrereqDialog` and runs the same checked download (release URL, size, SHA-256, signer). `install_with_setups()` takes a `before_install` hook that runs once every setup is ready, right before the first one starts: there the dialog disconnects the app's drives, waiting for one that is just being connected, and stops if a drive stays connected.
- The outcome is read from the version of the installed WinFsp. Mount records are kept while the drives are away. After exit code 3010 or 1641 the drives wait for the restart.
- Checked with the real setups on a clean Windows runner, silently: 2.1.25156 to 2.2.26323 without a restart, the drive came back and was writable. A drive that was still connected was ended by the setup without a question and stayed gone, so the text names drives of other programs.
- `FramelessDialog` applies its theme again at the first show: dialogs without a main window kept the dark title colour in the light theme.

#### Dependencies

- PyQt6 6.12.1, PyQt6-WebEngine 6.140.1 (Riverbank now numbers Qt WebEngine apart from Qt), pywin32 312, PyInstaller 6.22.3, pytest 9.2.0, Pillow 13.0.0, cryptography 51.0.1, paramiko 5.1.0, psutil 7.2.2 and websockets 17.4; keyring 25.7.0 and pwinput 1.0.3 were current. Checked with the full test suite and a PyInstaller build of the GUI (WebEngine process, resources and the terminal page are in the exe).
- paramiko 5 offers no SHA-1 (`ssh-rsa` signatures, `diffie-hellman-group1/14-sha1`, `diffie-hellman-group-exchange-sha1`) and negotiates `mlkem768x25519-sha256` first. `_ALGORITHMS_FOR_KEY_TYPE` keeps `ssh-rsa`: it only orders what paramiko offers. `test_sftp_hostkey.py` expects the RSA algorithms paramiko offers; `test_node_network.py` gives `pytest.approx()` flat lists (pytest 9.2 refuses nested ones).
- xterm.js 6.0.0 with `@xterm/addon-fit` 0.11.0 and `@xterm/addon-web-links` 0.12.0 (the unscoped `xterm` packages are deprecated), byte for byte from npm; the addons are now `addon-fit.js` and `addon-web-links.js`. xterm.js 6 no longer sends Ctrl+arrow for Alt+arrow: `TermTools.altArrow()` keeps Alt+Left/Right as word jumps in bash (AltGr, Shift and the Windows key keep their own sequences). It scrolls 50 px per wheel step where 5.3 scrolled about 100 px: `scrollSensitivity: 2` keeps the speed (5, 14 and 24 lines for 1, 3 and 5 steps in both). Checked with real mouse and keyboard input in headless Edge (DevTools protocol) against 5.3: wheel, Ctrl+wheel, the keys, search, mouse selection, copy, paste, links and OSC 8 links behave the same.
- Release workflow: `actions/checkout` v7.0.1, `actions/setup-python` v7.1.0 and `actions/upload-artifact` v7.0.2 (Node 24), still pinned to commit SHAs. Their inputs used here did not change.
- The setup skips its new language page in silent runs (`ShouldSkipPage`): without an answer there, in-app updates and winget installations stopped without a message. The release workflow installs the finished setup silently and stops before the upload when that fails. Checked on a clean Windows with the released 1.8.0 under a standard account and as administrator: it updates itself to 1.9.0, starts again and keeps its connections and passwords.
- `repair_owner()` enables SeTakeOwnership-, SeRestore- and SeBackupPrivilege only for the repair (`_privileges()` restores the earlier state). An elevated app that repaired its folder at the start kept them for the whole session, so listing a folder skipped its permissions; on the elevated runner of the release workflow this also made a later test fail.
- `test_prereq_install.py` starts Windows PowerShell without the module path of PowerShell 7, the workflow's shell: with it, `Get-AuthenticodeSignature` could not be loaded.
- Code scanning (CodeQL), first run on 17 December: the paste test in `test_third_review.py` no longer accepts the test server's host key blindly (`AutoAddPolicy`); it knows the key beforehand and refuses others (alert #1). Alert #2 is the SSH_ASKPASS hand-over in `main.py`: OpenSSH reads the password from the helper's standard output, a pipe it opened; nothing is logged. Dismissed as a false positive, with a comment at the line.

New tests: `test_terminal_tools.py`, `test_terminal_window.py`, `test_notes_and_order.py`, `test_tray_menu.py`, `test_connection_import.py`, `test_snippets.py`, `test_key_setup.py`, `test_backup.py`.

</details>

---


## [1.8.1]

Not released on its own, part of 1.9.0. Fixes from four security reviews of 1.8.0: protection against manipulated servers and import files, file operations that could lose data, and several things that did not work.

### What changes for you

- **Files from a server no longer run without a warning.** Opening a `.js`, `.bat`, `.vbs`, `.hta`, `.jar`, `.py` or similar file from a server with the Windows default program runs it as a program. The app now warns every time and suggests an editor instead. If an editor is assigned to the file type in Windows, nothing changes.
- **A server that suddenly shows a key of another type is refused.** A known server that presents none of its stored host keys is now blocked like in OpenSSH, instead of showing the harmless question for a new server. The terminal also says why a connection was refused.
- **Text from servers and import files is shown as plain text.** File names, server messages and system details could contain markup that made Windows contact another computer and send your login there.
- **"Download as archive" only unpacks what you selected**, and asks before it replaces a file, like a normal download.
- **File names cannot run commands any more.** With a `.bat` or `.cmd` file set as the program to open files with, a file named like `notes&command&.txt` ran the command.
- **Deleting a link to a folder on the server deletes only the link**, no longer the contents of the folder it points to.
- **"Move to the recycle bin" never deletes for good without asking.** When the recycle bin cannot take the files (one is open in a program, the drive has no recycle bin), nothing is deleted and you are asked.
- **Transfers that failed are no longer shown as done.** A write the server refused (disk full, quota), a URL download the web server cut short and a retry after a failed start ended as "done" with a wrong or empty file.
- **A refused FTP download keeps your local file** instead of emptying it.
- **Synchronizing no longer overwrites or deletes the wrong files.** `Readme.md` and `README.md` are the same file on Windows; a folder that cannot be read stops the comparison instead of counting as empty (a mirror then deleted its files on the server); links and junctions are not followed out of the chosen folder.
- **FTP:** existing hidden files such as `.htaccess` are no longer overwritten without asking, file times from servers without MLSD are in the right time zone, and FTPS works with servers that require TLS session reuse (vsftpd, ProFTPD).
- **Mounting and the OpenSSH console work when the Windows user folder or the key folder has a space in its name**, for example `C:\Users\John Smith`. The key path can no longer add options to ssh.
- **PuTTY keys (.ppk) without a passphrase work in the terminal and the file browser.** A connection with only a PuTTY key opens in PuTTY when PuTTY is the terminal client; otherwise a message says how to convert the key.
- **The FileZilla import gives names the app can mount** ("Büro" becomes "Buero", a second "web" becomes "web 2"), shows the key file of each site and does not take over key files on a network path.
- **System information works with PuTTY**, and passwords never go to plink's command line.
- **The terminal's "Reconnect" button works.**
- **"Always run as administrator" works.**
- **"Quit and disconnect" only disconnects this app's drives**, no longer SSHFS drives of other programs or users.
- **Resetting another user's password says what happens:** that user's connections cannot be read without the old password and are deleted, instead of staying in the list without name and server.
- **Single-user mode without its stored password** (after copying the app data to another PC, reinstalling Windows or clearing the Credential Manager) explains what happened and offers to try again or to start over. Starting over keeps the old database file.
- **CLI:** `--exec` no longer hangs when a command writes a lot of error output, and the output appears while the command runs. IPv6 addresses work as host names.

- **File names on Windows servers can no longer run PowerShell commands.** A typographic apostrophe (’) in a file or folder name ended the quoting of Pack, Extract, Duplicate, "Download as archive" and the SHA-256 checksum (also the check after a transfer), so the rest of the name ran on the server under your account. Ordinary names such as `Gregor’s Report.docx` made these actions fail; they work now.
- **"Terminal here" no longer types control characters from folder names.** A folder name on a Linux server could hold characters that erase the typed `cd` line and run a command of its own. Such folders open the terminal in the nearest parent folder.
- **FTP: a file name cannot make the app act on another folder.** A name like `..\..\public_html` in a listing addressed that other folder, so deleting the parent folder, renaming the entry or uploading into it hit the real `/public_html`. Such names are left out of the listing.
- **A `known_hosts` file with `@cert-authority` or `@revoked` lines no longer turns off the host key check.** With such a line every server looked new, so a changed key got the question for a new server instead of being refused. Keys marked `@revoked` are refused now. The command line tool checks host keys the same way as the rest of the app and works with servers whose stored key has another type.
- **Server addresses are checked.** Addresses with commas, backslashes, spaces, quotes or `@` are refused in the connection form, left out of a FileZilla import, and never handed to Explorer, PuTTY, ssh or sshfs. A prepared FileZilla file could make "Open in Windows Explorer" contact another computer and send your Windows login there. IPv6 addresses now work with "Open in Windows Explorer".
- **User names that sshfs would read as a file or pattern are refused** before mounting, for example one starting with `@`.
- **F2 no longer shows passwords.** Outside debug mode the key did a debug lookup anyway; over a password field it showed the password in the status bar and wrote it to the log.
- **"Start with Windows" works.** The setting was only saved and never reached Windows. It now uses the same autostart entry as the installer, and the box shows what Windows will do.
- **"Auto-reconnect on connection loss" works.** It was saved but had no effect: drives always reconnected.
- **Passwords that begin or end with a space keep it.** Saving a connection removed the spaces, and the login failed afterwards.
- **A connection made from a template can be saved.** When the name was taken, the form suggested `web#2`, which the name check refuses. It now suggests `web 2`.
- **Logging out or installing an update while files are transferring asks first.** Cancelling the question after logging out left the app without a signed-in user. With "Install now", the update was already started before the question and installed anyway.
- **Resetting a user's password lifts the lockout** after too many wrong attempts. The new password used to be refused for up to 7 days.
- **Single-user mode keeps its old password when it gets a new one.** "Start over" and switching to single-user mode replaced the only stored password of the database that was set aside. It is now kept in the Windows Credential Manager as `single_user_password.<name of the old file>` or `single_user_password.before-<time>`.
- **Several Windows users on the same PC** (Remote Desktop, fast user switching) each get a working command line tool and password login in the SSH console. The second user's requests used to fail without a message.
- **"Download as archive" works with folders that contain links pointing outside them**, such as Laravel's `public/storage`. The whole download used to fail; the links are now skipped and reported.
- **FTP: links to folders open**, and deleting a link deletes only the link, also on servers that report links as folders.
- **FTP: hidden files are listed on servers without MLSD** (vsftpd and others). A mirror download proposed deleting your local `.git`, `.env` or `.htaccess` because the server did not list them.
- **Two-way sync no longer replaces newer server files** when the server sends no file time or one that cannot be read, or only shows the day for older files.
- **"Upload folder as archive" leaves out junctions.** It packed content from outside the folder, and junctions like "My Music" made it fail.
- **Files named like Windows devices** (`nul`, `con.txt`, `COM1`) are skipped. A download of such a file "finished" without a file, and `COM1` could hang.
- **Files you open from a server are marked as coming from the internet**, as a browser does for downloads: Windows shows SmartScreen for programs, and Office opens documents in Protected View with macros blocked. Files you download into a folder are not marked.
- **More file types ask before they run** when opened from a server: `.appref-ms`, `.msixbundle`, `.appxbundle`, `.website`, `.rdp`, `.theme`, `.themepack`, `.deskthemepack`, `.diagcab` and `.xll`.
- **Terminal:** with many tabs open, new tabs no longer stay blank. Pasting a lot of text (more than 256 KB) no longer closes the session. Links in the output open in your browser when clicked.
- **System information works for connections set to "Ask when connecting"**, with the stored key or password. Switching hosts while it loads can no longer crash the app.
- **Opening the SSH console no longer freezes the window** for up to 16 seconds when the server does not answer.
- **The desktop shortcut** is created when your desktop is in OneDrive or your user folder has an apostrophe in its name.

- **Mounted drives are closed to other Windows accounts on the same PC.** Another account, also one without administrator rights, could read and change the files on the server through the drive, with your login. Now only the account that mounted the drive can use it. Programs that run under another account or as a Windows service no longer see the files.
- **Two hosts with the same drive letter that connect at the same moment** no longer end up on one letter, where one drive hid the other. The second one is offered a free letter.
- **FTP: names with a space at the end are taken as they are.** Deleting the folder `photos ` emptied and deleted `photos` instead; opening, renaming and uploading hit the wrong one too. The path bar and "Synchronize folders" did the same on SFTP servers.
- **Synchronizing leaves folders alone that are links or junctions on one side.** With "Delete files on the target", everything the other side had in such a folder was deleted; without it, files were written through the link into a folder outside the chosen one. The comparison shows such a folder and says why nothing happens to it. A file that appears on the target after the comparison is no longer overwritten without asking.
- **"Pack" no longer destroys an archive you selected.** Packing `site.zip` suggested the name `site.zip` and overwrote the file before it was read. The app now suggests a free name and asks before it replaces an archive that exists.
- **Copying a file from a mounted drive into the same folder on the server no longer empties it.** Source and target are the same file then; the transfer is skipped and says so.
- **Pasting a lot of text into the terminal works while a program is busy.** The session ended when the program did not read its input fast enough.
- **"Upload folder as archive" as root no longer creates files every account on the server can change.**
- **"Download as archive" keeps its temporary archive private and cleans it up.** Other accounts on the server could read it while it existed, and it stayed there after cancelling, after an error and when the window was closed.
- **File names cannot run commands on servers with the fish shell.** A name with a backslash and an apostrophe ended the quoting of "Terminal here", Pack, Extract, Duplicate and the checksum.
- **The mark "from the internet" is set for names that end in a dot or a space**, such as `report.docm.`. It went to a second, empty file, so Office opened the document without protection.
- **The permission repair at startup cannot be led out of the data folder**, also not by swapping a folder for a junction while it runs with administrator rights. It refuses to hand the data of one Windows account to another.

- **Properties no longer set wrong permissions.** Without a selection the dialog showed and applied `000` for the open folder (nobody could open it any more), for a link it showed `777` and set that on the target, and setuid, setgid and sticky were lost. It now shows the real permissions, leaves blank what it does not know, and changes nothing unless you change something.
- **"Also apply to everything inside" no longer follows links** out of the folder, and files no longer get setuid or setgid from the folder's value.
- **A paused transfer starts over when the file has changed meanwhile.** It went on after the bytes it had, made a file of two versions and showed it as done.
- **"Cancel all" also stops folders that are still being read.** Files of a large folder were still transferred afterwards.
- **"Cancel" in the "file exists" question cancels the whole batch in the list**, and "Retry" asks again. A cancelled URL upload or a cancelled transfer that had been paused before no longer leaves its partial file behind.
- **"Extract here" asks first.** It replaced files of the same name on the server without asking.
- **Deleting a connected host no longer freezes the window**, and the host is only deleted once its drive is disconnected. If that fails, you see why and the host stays, so you can still disconnect it.
- **"Quit and disconnect"** tries a normal disconnect for a drive whose process could not be ended, instead of counting it as disconnected.
- **Wildcards and exclusions in `known_hosts`** (`*.example.com`, `!host`) are read like OpenSSH does. A changed key of such a host got the question for a new server instead of being refused.
- **Folders such as `R&D`, `Clients (old)` or `Büro 2` can be mounted**, and mounting works when your Windows user folder has letters like ö and a space in its name (`C:\Users\Jörg Müller`). Such folders were refused, failed with "Permission denied", or nothing could be mounted at all.
- **An outdated WinFsp is reported.** WinFsp up to 2.2.26112 has security holes through which a program under an ordinary Windows account could gain full control of the PC (CVE-2026-3006, CVE-2026-7162). The app says so once per version and links to the download; it keeps working.
- **Terminal:** what the server writes just before it ends a session (for example "This account is currently not available.") is shown. "Reconnect" keeps the tab when you cancel the login question or the server does not answer. A tab closed while it was loading can no longer end a later session.
- **A crash at startup** is written to `%APPDATA%\SSHWinManager\crash_report.txt`, not into the current folder.

- **WinFsp and SSHFS-Win can be installed from the app.** When one is missing, the app used to show two download buttons and quit. The window now offers two ways side by side. "Install now" downloads the official setups from GitHub, checks that they are signed by the makers of WinFsp and opens them one after the other. "Open in PowerShell" opens PowerShell with the winget command already typed in, so you only press Enter. A third line links to the download pages. As soon as both are installed, the app starts, without a restart.
- **Connecting a drive without WinFsp or SSHFS-Win says which one is missing** and shows the winget command to install it, in your language. The message used to be German only and did not notice a missing WinFsp.

<details>
<summary>Technical details</summary>

#### Host keys

- `HostKeyVerifier.is_known()` raises `HostKeyChanged` when known_hosts holds keys for the host but none matches, whatever its type. Before, only a different key of the same type was refused; a key of a type not stored led to the first-contact question, and after "Yes" it was saved. `check_host_key()` (sshfs, ssh.exe with askpass) uses the same check. Regression from 92e7889.
- `TerminalBridgeServer.take_connect_error()` passes the reason (`fb.hostkey.changed`, `fb.hostkey.rejected`, an unusable .ppk) to the error dialog instead of the generic "SSH connection failed".

#### Plain text

- New `src/ui/plain_label.py`: `PlainLabel` sets `Qt.TextFormat.PlainText` before its text, `plain_tooltip()` escapes tooltips that contain markup. Every `QLabel` in the app is a `PlainLabel` except the four that need rich text (credits, release notes, the two PuTTY links), which set their format explicitly; the host-key `QMessageBox`es use plain text; the password prompt is a `StyledInputDialog` instead of `QInputDialog`; the compare progress dialog gets a plain label. `tests/test_plain_text.py` fails for new labels or message boxes without a format.

#### Opening files from the server

- `model.runs_on_open()` combines a list of types Windows runs (plus `PATHEXT`) with the program Windows has assigned (`AssocQueryStringW`): script hosts (wscript, mshta, python, java, …) or the file itself count as running, any other program as an editor. Trailing dots and spaces are ignored.
- `_open_remote()` asks every time before a running type is opened with the Windows default; `OpenWithDialog` suggests Notepad for these types.
- With a `.bat`/`.cmd` program, paths containing `& | < > ^ % ! "` are refused (`is_safe_batch_argument()`), and the path is passed quoted, so names with `,` `;` `=` arrive whole.

#### Transfers and file operations

- `_RemoteBase.rmtree()` uses `lstat()` (new `SftpFS.lstat()`), so a link is removed as a link.
- `_transfer_with_retries()` resumes only when the target is not larger than what this job wrote; otherwise it starts over.
- `SftpFS.upload_stream()` compares the size the server stored with the bytes sent (paramiko does not report refused pipelined writes) and truncates an older, longer file that was resumed into.
- `FtpFS.download()` opens the local file when the first data arrives.
- `LocalFS.remove_many()` raises `RecycleFailed` instead of falling back to `shutil.rmtree()`; the view asks and then calls `delete_permanently()`. `FOF_WANTNUKEWARNING` is set.
- `LocalFS.walk()` raises `FsError` for folders it cannot read and does not enter links or junctions.
- `_run_url_client()` compares the bytes received with `Content-Length`.
- `_extract_selected()` unpacks the archive into an empty folder next to the target and moves only the selected entries, without links, through `_resolve_conflict()`.
- `compare_trees()` matches paths case-insensitively; names that differ only in case on the server are listed unticked (`case_clash`) and never deleted.
- `download()` returns its batch again; `_report_unsafe()` raised a `NameError`.
- `tests/sftp_test_server.py` reports links like OpenSSH (`lstat`, link attributes in listings). New tests in `tests/test_transfer_safety.py`.

#### FTP

- `FtpFS.stat()` asks `SIZE`/`MDTM` (or lists the path as a folder) when the parent listing does not show the name.
- LIST times are read as UTC and corrected by the server's offset, learned once per session from `MDTM` of a listed file; without `MDTM` they stay local time as before.
- `_FTP_TLS.ntransfercmd()` wraps data connections with `session=self.sock.session`; `_ImplicitFTP_TLS` inherits it.

#### External programs

- The OpenSSH console was started as `cmd.exe /k` with a list, so subprocess quoted the ssh command line a second time and cmd.exe passed `\"` through: every argument with a space was split, and a key path could add ssh options (e.g. from an imported FileZilla file). `_cmd_line()` puts every argument in quotes and refuses `"`, `%` and control characters; the key path must also be an existing file without `" % ^`.
- `openssh_config_path()` (in `host_key_utils`) quotes paths with spaces in `-o` values for sshfs, ssh.exe and the system info; OpenSSH and the Cygwin ssh of SSHFS-Win split such values at spaces. Checked with a real mount against the test server with known_hosts and key in folders with spaces.
- System info: `_is_safe_file_path()` refused every Windows path (backslash); it now requires an existing file that cannot be read as an option. Password logins always go through ssh.exe with askpass, never plink `-pw`.
- `kill_mount_processes()` ends the sshfs process of each of the app's drives by PID instead of `taskkill /IM sshfs.exe`; `_find_sshfs_pid_for_drive()` skips processes of other accounts.
- sshfs gets `user@[addr]:path` for IPv6; the launchers accept IPv6 literals.
- `_read_exec_output()` reads stdout and stderr of `--exec` together.
- The terminal page calls the new slot `TerminalWebBridge.reconnect()`; the old `resize(-1, -1)` signal never reached the Python override.
- `save_startup_flags()` writes `require_admin` to config.json, which `main.py` reads before the database is open.
- New tests in `tests/test_launch_arguments.py`.

#### PuTTY keys and the FileZilla import

- New `src/ppk.py` reads PPK format 2 and 3 without encryption (RSA, ECDSA, Ed25519) for paramiko; encrypted keys raise `PpkEncrypted` with a hint. The terminal and the file browser pass the key as `pkey`.
- `launch_ssh_terminal()` accepts a connection with only a `.ppk` key when PuTTY is the client; mounting one explains that an OpenSSH key is needed.
- `filezilla_import.import_name()` makes names `_is_safe_label()` accepts (umlauts spelled out, accents dropped, other characters replaced, the host when nothing is left); `unique_name()` appends " 2" instead of " (2)". `is_local_key_path()` refuses network, device and relative paths; the import dialog shows the key file and notes renamed sites and PuTTY keys with a passphrase. Template names get " 1" instead of " (1)" too.

#### Accounts

- `admin_reset_password()` deletes the connections whose metadata are encrypted with the old key, CLI history and active mounts of that user, clears the encrypted settings blobs and CLI keys, with `secure_delete`. The confirmation text says so in every language.
- `authenticate(..., stored=True)` skips the lockout for the password from Credential Manager, so guesses at the `default` account no longer block the automatic login.
- When single-user mode is on but its password is missing, `main.py` shows `SingleUserRecoveryDialog` instead of the login dialog: try again, start over (`AuthManager.start_over()` renames `data.db` with its `-wal`/`-shm` to `data-<time>.db` and creates an empty one) or quit.

#### Permission repair

- `repair_owner()` refuses paths that are not the `SSHWinManager` folder or are reached through a link, and skips links, junctions and hard-linked files while walking: run elevated, it followed junctions out of the folder.

#### Tests

- New: `tests/test_audit_fixes.py`, `tests/test_launch_arguments.py`, `tests/test_plain_text.py`, `tests/test_transfer_safety.py`; changed expectations in `tests/test_sftp_hostkey.py`, `tests/test_host_key_checks.py`, `tests/test_ssh_identities.py` and `tests/test_filezilla_import.py`.

#### Second review: commands and input checks

- `commands.ps_quote()` doubles the ASCII apostrophe and U+2018 to U+201B, as `[CodeGeneration]::EscapeSingleQuotedStringContent` does. Before, a server name with `’` ended the PowerShell string in `pack_command`, `extract_command`, `duplicate_command`, `checksum_command` and `fetch_url_command`. `tests/test_filebrowser_integration.py` runs such a name through PowerShell and checks that no marker file is created.
- `commands.terminal_cd_input()` replaces a path holding a control character (Unicode category Cc) by its nearest ancestor without one, on Linux and Windows: the line is typed into a PTY, whose line editing acts before the shell parses it.
- New `ssh_args.is_valid_host()` (host name of letters, digits and `. - _`, IPv4, IPv6 with or without brackets, scope only of plain characters) and `is_safe_sshfs_value()` (no `@` or `~` at the start, none of `' " * ? [ ] { }`, because Cygwin re-parses sshfs.exe's command line). Used by the connection form, `filezilla_import._site()` (`import.fz.note.invalid_host`), `_open_ftp_in_explorer()`, `_mount_direct()`, the system info and the ssh/PuTTY launchers. `_is_ipv6_literal()` no longer accepts any text as scope.
- `_debug_widget_under_mouse()` returns unless debug mode is on; `_log_widget_debug_info()` logs `<hidden>` for line edits in password echo mode.

#### Second review: host keys

- New `sftp_client.read_known_hosts()` reads known_hosts line by line: `paramiko.HostKeys()` raised `InvalidHostKey` (not an `SSHException`) for `@cert-authority`/`@revoked` lines, and `HostKeyVerifier._load()` then returned no keys. `@revoked` keys raise `HostKeyRevoked` (a `HostKeyChanged`); all stored keys of a type count.
- `launch_ssh_in_current_terminal()` (CLI) uses `HostKeyVerifier` with its `transport_factory` instead of `load_host_keys()` + `RejectPolicy`.

#### Second review: FTP and the file browser

- `ftp_client._is_listable_name()` drops listed names with `/` or `\`; `_normalize()` keeps turning `\` into `/` for paths the user types.
- `SftpEntry`/`FileEntry` got `is_link` and `mtime_precision`. `FtpClient._resolve_links()` asks with `CWD` whether a link is a folder; `FtpFS.lstat()` takes the entry from the parent listing; `_RemoteBase.rmtree()` passes the listed child entries down.
- `_list_line_based()` tries `LIST -a` first and remembers when a server refuses it.
- `compare_trees()` compares times within `max(tolerance, precision of both sides)` and gives no winner in two-way sync when a time is 0.
- `_extract_selected()` extracts with a filter that skips what `tarfile.data_filter` refuses; `upload_folder_as_archive()` leaves out links and junctions (`tar.add(filter=...)`).
- `is_safe_local_name()` refuses Windows device names; new `mark_from_internet()` writes `Zone.Identifier` (ZoneId=3) for files opened from a server; `_RUNS_ON_OPEN` lists more types.

#### Second review: app, accounts and terminal

- New `src/autostart.py` reads and writes `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\NeoSSHWinManager` (the installer's value) for "Start with Windows"; development runs leave it alone. `auto_remount_on_lost` decides `-oreconnect` (`MountWorker` → `mount(reconnect=...)`).
- `_safe_lineedit_raw()` reads the password field without `strip()`; `_next_unique_name()` appends " 2" instead of "#2".
- `_on_logout()` and the update dialog's `_install_now()` call `_confirm_quit_with_transfers()` before `Session.logout()` / `launch_pending_installer()`, then `quit_app(confirm=False)`.
- `admin_reset_password()` clears the user's entry in `_login_attempts` and `login_attempts`. `_keep_single_credential()` copies `single_user_password` before `start_over()`, `initialize_single_user_mode()` or `enable_single_user_mode()` replaces it.
- `ipc_security.pipe_name()` appends the account SID and the session id to the pipe name; server, askpass helper and CLI use it.
- `TerminalBridgeServer._ssh_to_ws()` reads in a thread per session (bounded by a semaphore) instead of the default executor; input goes through `run_in_executor` so `sendall()` cannot block the loop. The page sends input in 64 KiB pieces and opens links through the new slot `TerminalWebBridge.openUrl()` (http and https only).
- `SSHSystemInfoThread` resolves "ask" to the stored key, else the password; running threads are kept in `_RUNNING_THREADS` until they finish.
- `_launch_console()` runs `launch_ssh_terminal()` in a `TaskRunner`.
- `_create_desktop_shortcut()` uses `IShellLink` and `SHGetKnownFolderPath(FOLDERID_Desktop)`.
- New `tests/test_review_fixes.py`; more tests in `test_audit_fixes.py`, `test_transfer_safety.py`, `test_sftp_hostkey.py`, `test_terminal_bridge.py`, `test_ipc_security.py`, `test_sshfs_controller.py` and `test_filebrowser_model.py`.

#### Third review: mounting

- sshfs gets `-oumask=077` instead of `000`. WinFsp turns the mode into the DACL of every file and enforces it: with `000` "Everyone" had `0x1201ef` (read and write). The drive letter belongs to the logon session, but the volume can be opened by any account as `\\?\GLOBALROOT\Device\Volume{...}`. `007` is not enough, as the group (`gid=-1`) holds every local account. Checked with a real mount: the own account reads, writes, renames, deletes and starts programs as before, a token of another logon session with only "Everyone" gets "Access denied".
- `SSHFSController.mount()` reserves the letter in `_pending_letters` until the mount has finished; `_resolve_mount_letter()` counts the letters of running mount workers (`_mount_targets`) as taken. WinFsp lets two volumes take one letter.

#### Third review: the file browser

- `ftp_client._normalize()` no longer strips the path. `Breadcrumbs` emits `navigate` for existing folders and `typed` for entered text, and only the latter is trimmed; `SyncDialog` takes the prefilled server folder as it is.
- `commands.sh_quote()` puts backslashes and apostrophes into double quotes when a name holds a backslash, which POSIX shells and fish read alike.
- `walk()` of both file systems reports the links it skips, `SyncSide.links` holds them, and `compare_trees()` leaves out everything at or below one, with one `ACT_NONE` row per link. Regression from 4224f09: before, the walk went through the link. `sync()` decides "overwrite" in advance only when the comparison saw both files.
- `default_archive_name()`/`free_archive_name()` avoid the names to pack, `PackDialog` refuses them, and `pack()` checks the target with `stat()` first. `zip` gets `rm -f` before it, as it would add to the old archive.
- `_is_same_file()`: a transfer that would overwrite or resume is skipped when the local path is on a server volume (`fs.on_server_volume()`: file system "FUSE...", network drive or UNC) and size and time are equal. `_check_complete()` fails a transfer whose source shrank while it was read.
- `upload_folder_as_archive()` removes the write permission for others from the stored modes and unpacks with `--no-same-permissions` (repeated without it for a tar that does not know the option).
- `download_as_archive()` packs with `umask 077`. The queue keeps track of its temporary archives (`_archives`) and deletes them when packing fails, a job is cancelled or removed from the list, or the session is closed; a failed download keeps its archive for "Retry". Trying again packs a new one.
- `mark_from_internet()` and `_open_remote()` use the name Windows gives the file.

#### Third review: terminal and permission repair

- `TerminalBridgeServer._send_to_shell()` replaces `sendall()`: the channel does not block, so `sendall()` raised `socket.timeout` as soon as the SSH window was full. The WebSocket has no ping timeout any more; while input waits, the answers to pings are not read.
- `repair_owner()` opens every file and folder itself (`FILE_FLAG_OPEN_REPARSE_POINT`), checks on the handle that it is no link, has one name and lies where it should (`GetFinalPathNameByHandle`), and changes owner and DACL through the same handle. `_is_in_foreign_profile()` refuses folders in the profile of another account (`ProfileList`).
- New `tests/test_third_review.py`.

#### Fourth review: file browser

- `PropertiesDialog._load_modes()` asks the server for the mode when the entry has none (the open folder without a selection, FTP without permissions in MLST) or is a link (`stat()` follows it, like chmod); FTP falls back to the parent's listing (`lstat()`). Unknown or differing modes stay blank, and `_apply()` only sends chmod after the boxes or the octal field were changed. The special bits are shown and kept (`_boxes_changed()`).
- The recursive chmod skips `is_link` entries (OpenSSH's `setstat` follows links), gives files `mode & 0o777` and keeps the special bits of folders, like GNU chmod.
- `_source_changed()` remembers size and mtime of the source per job; a resume or retry starts at offset 0 when they differ. `extra["created"]` survives pause and resume and is set for KEEP_BOTH and URL jobs, so a cancel deletes the partial file of a job that created it. A cancelled `URL_SERVER` job still leaves its file (not testable with the test server, which has no exec).
- `_scan()` takes the batch and gives the scan a `check()`; `cancel_all()` sets a stop event per running scan. Jobs a stopped scan had already sent are added as cancelled; an archive upload that is being packed removes its temporary file. The transfer list's "Cancel all" is enabled while a scan runs (`TransferQueue.scanning()`).
- `_apply_decision(CANCEL)` emits `_batch_cancelled`; the main thread cancels the batch through `cancel()`, which tells the list and drops archives. `retry()` forgets a remembered CANCEL.
- `extract()` asks before `tar -xf`, `unzip -o` or `Expand-Archive -Force` runs.

#### Fourth review: hosts, drives and WinFsp

- `_delete_connection()` starts the `UnmountWorker` and deletes in `_on_unmount_finished()` on success; a host whose mount or unmount is running is not deleted.
- `kill_mount_processes()` checks the return code of `taskkill` and returns drives whose process still exists.
- `_host_matches()` reads `*`, `?` and `!` like OpenSSH's `match_hostname()`, case-insensitively; hashed entries as before.
- `_is_safe_remote_path()` refuses only `..` components, control characters, backslashes and what Cygwin reads (`CYGWIN_SPECIAL`, now public in `ssh_args`). It refused `& ( ) ; $ !` and any `..` in a name, though the path never reaches a shell.
- `_cygwin_command()`: started from a Windows process, Cygwin leaves the quotes on an argument whose glob expansion fails, which happens for non-ASCII arguments with a space. ssh then got `"user` as user name and `"C:/Users/Jörg Müller/..."` as option value. For such command lines sshfs runs with `CYGWIN=noglob`, and quoted `-o` paths go through environment variables (`${NEOSSH_PATH_n}`, expanded by OpenSSH 8.4 for `UserKnownHostsFile` and `IdentityFile`). Other command lines are unchanged. Checked with real mounts on SSHFS-Win 3.5.2 against the test server: folders `Büro 2`, `日本 語`, `R&D (ä)`, user folders `Jörg Müller`, `John Smith`, `Jörg, Müller`, password and key login, key in `Schlüssel, alt`.
- `winfsp_version()` reads the file version of `winfsp-x64.dll` (`-a64`, `-x86`); `outdated_winfsp()` compares it with 2.2.26183, the first build without CVE-2026-3006 and CVE-2026-7162. The main window shows the notice once per version (`take_winfsp_notice()` in config.json).

#### Fourth review: terminal, start and README

- `_recv_channel()` reads until the buffer is empty before it reports a closed channel.
- `_close_session_async()` drops the pending tokens of the session; an expired token closes its session. Session keys are no longer reused after all tabs of a host were closed.
- `_on_terminal_reconnect()` asks for the login first and keeps the tab; `_on_terminal_connected()` puts the new session in its place (`_terminal_replaces`).
- `main.py` writes every crash report through `_write_crash_report()` (data folder, owner only).
- README: "How mounting works" described `net use \\sshfs.r\…`, which the app does not use; SSHFS-Win connects those paths without checking the host key.
- New `tests/test_fourth_review.py`.

#### Installing WinFsp and SSHFS-Win

- New `src/prereq_installer.py` without Qt; `src/ui/dialogs/prereq_dialog.py` replaces the plain dialog in `main.py`. The dialog checks every 2 s, so an installation made elsewhere is noticed as well; closing is ignored while a setup runs.
- Setups: the MSI of `releases/latest` of `winfsp/winfsp` and `winfsp/sshfs-win` (x64; pre-releases are never "latest"). The download URL must be an https asset of the project's own releases, redirects away from https are refused, 64 MB at most, and the SHA-256 must match GitHub's asset digest where there is one (WinFsp; the SSHFS-Win release of 2020 has none). `WinVerifyTrust` must accept the signature and the signer must be Navimatics LLC. From that check until msiexec ends, the app holds the file open for reading only, so nobody can swap it. Both setups are checked before the first one starts; `msiexec /i` runs each with its normal windows. 1602 = cancelled, 3010/1641 = Windows wants a restart.
- PowerShell: Windows PowerShell 5.1 with `-NoExit -NoProfile -EncodedCommand`, started in the user folder (a short prompt keeps the line from wrapping; a wrapped line typed in while Windows Terminal resized the new window was drawn twice). PSReadLine types the command in from its `PowerShell.OnIdle` event; without PSReadLine the command is printed. Control characters are refused (a line break would run the command), and single quotes, also the typographic ones, are doubled. `_PYI_*` variables are not passed on.
- `_mount_direct()` also checks WinFsp and returns the code `prereq_missing`; the main window shows it like `sftp_unavailable`, without the troubleshooting steps for the server.
- The translation keys `prereq.dialog.text_both`, `prereq.dialog.text_winfsp` and `prereq.dialog.text_sshfs` are gone (they asked for a restart).
- New `tests/test_prereq_install.py`: quoting checked with PowerShell's own parser for every language, signature against `Get-AuthenticodeSignature`, release and URL checks, the order of the setups, the dialog. `tests/conftest.py` treats WinFsp as installed, because the GitHub runners have none.

</details>

---


## [1.8.0]

This version also brings everything that was planned for 1.7.3, which was never released. It has new features, among them the import from FileZilla and Chinese, so the middle number goes up.

**No way back after the update.** The update converts the app's database so that your saved passwords are better protected. An older version (1.7.x or earlier) can no longer sign you in afterwards, so do not reinstall one over 1.8.0.

### What changes for you

- **Import your sites from FileZilla.** "Import from FileZilla…" at the top of the form for a new connection reads FileZilla's Site Manager on this computer, or a file you pick, for example a copy from another computer or a FileZilla export. You see every site with its server, protocol and folder and choose which ones to add. FileZilla's folders become groups, SFTP sites get a free drive letter, and sites already in your list start unchecked. Nothing changes in FileZilla.
  - Stored passwords come along. If FileZilla protects them with a master password, the connection asks for the password when it connects.
  - SFTP, FTP and FTPS are imported; other protocols of FileZilla Pro, such as S3 or WebDAV, are listed but cannot be imported.
- **Mounting checks the server's key against your known servers again.** Because of a path mistake, mounting never read the list of known servers (`known_hosts`) that the rest of the app uses. Depending on your Windows account it kept a list of its own or accepted any server key. Now a server whose key has changed is refused when you mount it, and the error window says so.
- **Servers that accept SSH keys only can be mounted.** For a connection with a password, mounting and the system info now try your SSH keys first (`id_ed25519`, `id_ecdsa` and `id_rsa` in your `.ssh` folder), as the terminal and the file browser always did. Keys with a passphrase are left out.
- **The error window says why mounting failed**, for example "Permission denied (publickey)", instead of only "code 1".
- **A clear message when a server does not offer SFTP.** If you are logged in but the server does not start SFTP for that user, the file browser and mounting now say so, show what the server said instead (for example "Please login as the user "ubuntu" rather than the user "root"."), and what to do, instead of "EOF during negotiation" or "code 1". This happens on web hosting without SSH access, for an extra FTP user, or when logging in as root on many cloud servers. A wrong password now shows "Authentication failed" in your language.
- **Mounting no longer asks for the password over and over.** When the server refuses your SSH key and a password is stored, the app offers to try the password once. If that does not work either, the error window says why.
- **Chinese.** The app now also speaks Simplified Chinese (简体中文) and Traditional Chinese (繁體中文). Choose it on the login screen, in the settings or in the installer.
- **SSH config file can be skipped when mounting.** If SSHFS-Win refuses your local SSH config with "Bad owner or permissions", turn on "Ignore SSH config file when mounting" in the settings under Mount status. It is off by default and applies from the next mount. Your SSH files stay untouched and host keys are still checked; proxies, host aliases and other entries of the config file do not apply while it is on, so leave it off for connections that need them.
- **The file browser no longer waits on offline network drives.** Listing the drives of this PC does not touch every drive any more, and folders open with fewer queries per file. Both help most with disconnected network drives and slow mounts.
- **"Open in Explorer" no longer blocks the app.** Explorer is started directly and opens the mounted drive in its own process.
- **Your saved passwords are better protected.** Someone who got hold of the app's database file could, for accounts set up with an older version, read the stored SSH passwords without knowing your app password. That is no longer possible: the database is converted when the app starts, and your next login finishes the switch to the stronger protection.
- **No server is trusted behind your back.** The system information panel, drive mounting and the SSH console used to accept the key of a new server silently, and from then on the terminal did not ask either. Now you are always asked once, with the fingerprint of the key the server really presents, and only that key is saved. A changed key is refused.
- **Downloads stay in the folder you chose.** A manipulated server could name files so that a download landed somewhere else on your PC, for example in the Windows startup folder. Such files are now skipped, and you are told about them.
- **Files you create on a mounted drive are no longer writable for everyone on the server.**
- **Updates are only installed when they can be verified.** An installer that cannot be checked against the release's checksum is discarded, and it is checked again right before it starts. An update you had already downloaded with an older version is downloaded once more.
- **"Fix ghost drives" only removes SSHFS drives.** It used to disconnect every mapped network drive, SMB shares included.
- **Pasting into the terminal always arrives.** Pasted text that looked like a certain kind of JSON was silently dropped.

Thanks to cn-maomao for Chinese, the SSH config option and the faster drives in the file browser.

<details>
<summary>Technical details</summary>

#### Chinese

- New catalogs `zh-cn.json` and `zh-tw.json` with every key. `i18n._normalize_lang()` maps `zh`, `zh-CN`, `zh-SG`, `zh-MY` and `zh-Hans` to `zh-cn`, and `zh-TW`, `zh-HK`, `zh-MO` and `zh-Hant` to `zh-tw`; an explicit script wins over the region (`zh-Hant-CN` is Traditional).
- The settings dialog takes its language names from `i18n.LANGUAGE_NAMES` instead of a list of its own. The installer offers both variants. `NeoSSHWinManager.spec` keeps Qt's `zh_CN`/`zh_TW` and WebEngine's `zh-CN`/`zh-TW` locale files.
- The tip about the app's languages names Chinese in every language.

#### Ignoring the SSH config file

- New setting `sshfs_ignore_config` (column `app_settings.sshfs_ignore_config`, default 0, added to existing databases), in the settings page and the settings dialog. `MountWorker` passes it to `SSHFSController.mount()`, which then adds `-F /dev/null` to the `sshfs.exe` call. The host-key options and the `known_hosts` path stay as they are.

#### Drives in the file browser, Explorer

- `_list_drives()` falls back to `GetLogicalDrives()` on Windows when `os.listdrives()` is not available, instead of an `os.path.exists()` on every drive root. `LocalFS.listdir()` uses `DirEntry.stat()` and `DirEntry.is_symlink()` from `os.scandir()`, still with the fallback for broken links and entries that disappear while listing.
- "Open in Explorer" starts `explorer.exe <drive>:\` with `subprocess.Popen` instead of `os.startfile()`.
- New tests in `tests/test_chinese_i18n.py`, `tests/test_sshfs_ignore_config.py`, `tests/test_windows_file_loading.py` and `tests/test_explorer_launch.py`; the translation and tip tests cover both Chinese catalogs.

#### Password hash no longer doubles as a key

- `users.pw_hash` was `PBKDF2(password, pw_salt)`, the same value `derive_key()` uses to wrap the encryption key while `enc_key_kdf` is `'pbkdf2'`. The new column `users.pw_hash_ver` records the format: version 1 hashes are wrapped as `SHA-256(tag || hash)` at every start (no password needed, so accounts that have not signed in are covered); new hashes are `SHA-256(tag || Argon2id(password, salt))`. The first login re-hashes with a fresh salt and re-wraps the key with Argon2. Backups of the database from before the update keep the old weakness.
- An unknown user name now costs the same hash as a real one.

#### Host keys

- `host_key_utils.check_host_key()` / `confirm_host_key()` read the key over a paramiko handshake and compare it with `known_hosts` (hashed entries included); `ssh-keygen -F`, `ssh-keyscan` and the silent `ensure_host_known()` are gone. The system information panel asks on the main thread; sshfs and `ssh.exe` with `SSH_ASKPASS` ask through the main window's prompt and then run with `StrictHostKeyChecking=yes`. The interactive `ssh.exe` console uses `StrictHostKeyChecking=ask`.
- The embedded terminal checks the key inside its own handshake (`HostKeyVerifier`) instead of asking about the key of a separate `ssh-keyscan` connection.
- Host and user names starting with `-` are refused before they reach `ssh.exe`, PuTTY or `sshfs.exe` (`src/ssh_args.py`).

#### File browser

- Names from the server must be one plain path component (`model.is_safe_local_name()`): no `/`, `\`, `:`, control characters, or names of only dots and spaces. Applies to downloads, folder sync, "open" and "compare".
- Opening the terminal in a Windows folder whose path contains `$`, a backtick or typographic quotes uses the nearest ancestor without them; PowerShell evaluated `$(...)` in the `cd` line.

#### sshfs

- `create_umask=022` instead of `000`.
- Host, user and remote path are no longer logged.
- The purge removes only `net use` connections to `\\sshfs…` instead of `net use * /delete`.

#### Updater

- The SHA-256 check fails closed; the verified hash is stored with the pending update and checked again before the handover. The installer is started only from the updates folder, and only files inside it are ever deleted. Downloads are restricted to https assets of this repository's releases.

#### IPC pipe

- The owner-only security descriptor was passed through a pointer into a temporary object and fell back to the default DACL on errors. It is now built once from the process token as a protected DACL, without which no pipe is created. The first instance uses `FILE_FLAG_FIRST_PIPE_INSTANCE`, remote clients are rejected, and the askpass helper and the CLI check that the pipe server runs under the same account before sending anything (`src/ipc_security.py`).

#### Terminal

- Input travels as binary WebSocket frames; text frames are control messages only. The bridge uses the websockets asyncio server API.

#### Release workflow

- A manual run builds the given tag instead of the branch it was started from; actions are pinned to commit SHAs.

#### Tests no longer touch the real app data

- `tests/conftest.py` points `APPDATA` at a throwaway folder for the whole run. `TestWindowsACL.test_init_db_sets_acl_on_new_database` and `TestBruteForceProtection` used to work on the developer's own `%APPDATA%\SSHWinManager\data.db`: they left login attempts in it and ran the migrations of the code under test, which made an installed 1.7.2 refuse the automatic single-user login. `tests/test_app_data_isolation.py` fails if the suite ever reaches the real folder again.

#### FileZilla import

- `src/filezilla_import.py` parses `%APPDATA%\FileZilla\sitemanager.xml` (or an export, both `<FileZilla3><Servers>`), walking nested `<Folder>` elements; the folder path ("A / B") becomes the connection's group, with commas removed because they separate groups.
- Protocols: 1 → SFTP; 0 (FTP, TLS if offered) and 4 (explicit TLS) → FTPS with explicit TLS, 0 with a note that plain FTP is the fallback; 3 → FTPS with implicit TLS (port 990 by default); 6 → FTP. Others (HTTP, S3, WebDAV, cloud storage) are listed as not supported. `PasvMode` `MODE_ACTIVE` turns passive mode off.
- Logon types: anonymous → user `anonymous`; normal with a base64 or plain password → password; a password encrypted with the master password (`encoding="crypt"`), "Ask for password" and "Interactive" → `ask`; key file → `key`, a `.ppk` going to `putty_key_path`, any other key to `key_path`.
- `RemoteDir` ("1 0 4 home 4 user") is decoded with its length-prefixed segments into `/home/user`, or `C:\Users\me` for DOS paths.
- `FileZillaImportDialog` lists the sites with a check box each and the remarks above; a site with the same host, port, user and protocol as an existing connection starts unchecked. `MainWindow._import_from_filezilla()` keeps names unique ("Name (2)") and gives SFTP sites a drive letter that is free on the system and not configured for another host.
- Tests in `tests/test_filezilla_import.py` cover the protocols, logon types, folders, remote paths, files that are not from FileZilla, duplicates and the dialog.

#### Fixed: sshfs never used the user's known_hosts

- sshfs treats a backslash in an `-o` value as an escape and drops it, so `-oUserKnownHostsFile=C:\Users\me\.ssh\known_hosts` became the relative `C:Usersme.sshknown_hosts`, resolved from the SSHFS-Win folder. Running as administrator, ssh kept its own list there (`C:\Program Files\SSHFS-Win\C?Users….sshknown_hosts`). Without write access to that folder it could not save one and, with `StrictHostKeyChecking=accept-new`, accepted any host key on every mount.
- The path now uses forward slashes, as the `IdentityFile` path already did. Verified against a real server: with wrong keys for it in `known_hosts`, 1.7.2 mounted anyway; 1.8.0 refuses with "REMOTE HOST IDENTIFICATION HAS CHANGED".
- sshfs runs with `-oCheckHostIP=no`. The ssh of SSHFS-Win (OpenSSH 8.4) also compares the key stored for the server's IP address and, under strict checking, refused a server whose IP had a key of another type in `known_hosts` ("the ED25519 host key for … differs from the key for the IP address", "Host key verification failed"). `confirm_host_key()` checks the key for the host name before sshfs starts; OpenSSH turned this check off by default in 8.5.

#### Fixed: password connections on servers that accept keys only

- The terminal and the file browser log in with paramiko, which tries `~/.ssh/id_*` before the password. sshfs and the system info tried the password only. Both now pass the user's default keys first (`src/ssh_identities.py`: only keys that load without a passphrase, `IdentitiesOnly=yes`, `PreferredAuthentications=publickey,password,keyboard-interactive`). Without such keys the command is unchanged.
- Verified against Ubuntu 26.04 (OpenSSH 10.2, `PasswordAuthentication no`): a password connection with a wrong password mounted through `id_ed25519`, and the system info showed the server.
- sshfs splits `-o` at commas like FUSE, so `-oPreferredAuthentications=publickey,password,keyboard-interactive` reached ssh as `PreferredAuthentications=publickey`: with default keys present, no password connection could be mounted unless a key was accepted. `_sshfs_opt()` escapes commas as `\,` in `PreferredAuthentications`, `IdentityFile` and `UserKnownHostsFile`. Verified against two servers that want the password: both keys are offered, then the password, and the drive mounts.

#### Improved: the mount error shows sshfs's own message

- sshfs's error output goes to `%TEMP%\NeoSSHWinManager\sshfs-<letter>.log` (a file, not a pipe, because a mount outlives the GUI). When a mount fails, the dialog shows its last lines, and for a changed host key also ssh's headline.
- New tests in `tests/test_ssh_identities.py`.

#### Improved: a server that logs the user in but does not start SFTP is explained

- `SftpClient.connect()` let paramiko's error from `open_sftp()` through unchanged, so a server that logs the user in and then ends the SFTP channel showed "EOF during negotiation" (or "Channel closed." when `Subsystem sftp` is missing, "Garbage packet received" when a forced command prints text). When the SSH transport is still up after such a failure it now raises `SftpUnavailable`. Before closing, it opens one more SFTP channel and reads for up to 3 seconds what the server writes there instead (`_server_notice()`), such as cloud-init's "Please login as the user "ubuntu" rather than the user "root"." from root's `authorized_keys`. `SftpUnavailable.user_text()` shows that notice, hints and the original error as technical details.
- Mounting: sshfs only says "remote host has disconnected" in this case. `_mount_direct()` then logs in once more with paramiko (`_sftp_unavailable()`, known hosts only, no questions from the mount thread) and returns `code="sftp_unavailable"` with that explanation; the main window shows it without the password question or a retry. Verified against Ubuntu 26.04 logged in as root with a key: 1.7.2 showed "code 1" and then asked for the password in a loop; 1.8.0 shows the server's notice.
- Wrong credentials and a connection without any raise `AuthenticationFailed` and `NoCredentials`; the file browser shows the existing translations `sftp.error.auth_failed` and `sftp.error.no_credentials` instead of the English text.
- `tests/sftp_test_server.py` can refuse the subsystem, close it after the login or print a notice instead; tests in `tests/test_sftp_unavailable.py`.

#### Fixed: the password question after a refused SSH key came back in a loop

- `_on_mount_finished()` changed only the copy of the connection to password auth for the retry, and reloaded the stored one, still on "key", when the retry failed too, so it asked again every time. The question now appears only for `code="auth_failed"` (sshfs reported "Permission denied", or the key file is missing or unreadable) and not after a failed password retry (`_password_retry`); that failure opens the normal error window with sshfs's message. The German question now has its umlauts.

</details>

---

## [1.7.2]

### What changes for you

- **New servers work in the terminal straight away.** For a server you had just added, the terminal did not ask whether to trust the server's key, and after half a minute it reported that the connection had failed, as if the host or the password were wrong. It now asks, and the terminal opens once you confirm.

<details>
<summary>Technical details</summary>

#### Fixed: no host-key question in the embedded terminal

- Since 1.5.2 the SSH handshake of the embedded terminal runs in `TerminalConnectWorker`. For an unknown host key, `MainWindow._terminal_tofu_callback()` is called from that thread. It scheduled the dialog with `QTimer.singleShot(0, ...)`, which never fires in a thread without an event loop, waited 30 s and returned "rejected", so the user only saw "SSH connection failed. Check host, credentials, and network."
- The question now runs on the main thread through `MainThreadInvoker`, as in the file browser, and the worker waits for the answer without a time limit. `quit_app()` closes the invoker, so a waiting worker gives up.
- Verified with the app against a local SSH server and an empty `known_hosts`: 1.7.1 failed after 30 s without a question. With the fix the question appears at once; Yes opens the terminal and saves the key, No refuses, an answer after 40 s still connects, and a second session does not ask again.
- New tests in `tests/test_terminal_host_key.py`.

</details>

---

## Version 1.7.1

A small update that makes updating smooth again. It also brings everything that is new in 1.7.0 – you find it below.

### What changes for you

- **The app starts again on its own after an update.** After the in-app update to 1.7.0 the installation went through, but starting the new version failed with the message "Failed to load Python DLL", and you had to start the app yourself. From 1.7.1 on, the app opens again by itself after every update, also when you update from 1.7.0 or 1.6.1.
  - If you saw that message: nothing is broken, the update was installed. Start NEO SSH-Win Manager once by hand; all your connections and settings are there.

<details>
<summary>Technical details</summary>

#### Fixed: "Failed to load Python DLL" after an in-app update (1.6.1 to 1.7.0)

- The app hands over to the installer with its own environment, which included the PyInstaller onefile variables (`_PYI_*`). The installer passed them on to the app it starts again. The new app has the same exe path, so the PyInstaller 6 bootloader took it for a child of the old process and loaded `python314.dll` from the old process's `_MEI…` folder, which was gone by then.
- `updater.installer_environment()` now starts the installer without the `_PYI_*` variables.
- Because 1.6.1 to 1.7.0 still pass them on, the installer's `DeinitializeSetup` starts the app through `cmd /d /c set "PYINSTALLER_RESET_ENVIRONMENT=1" & start "" "<exe>"`, which makes the bootloader start fresh. `ShellExec` cannot set a variable, hence `cmd`.
- Verified end to end with frozen builds and installers under an own AppId, folder and `APPDATA`, the handing-over app running from the install folder: a 1.7.0 client updating with the old installer showed the error (reproduced); with the fixed installer the new version started and created its database; a fixed client updating to a newer fixed build started as well.
- New test in `tests/test_updater.py`: the installer gets no `_PYI_*` variables.

#### Release notes in the update window

- The update window shows the `CHANGELOG.md` sections of every version newer than the installed one. Clients on 1.7.0 would therefore have shown 1.7.1 only, although their update to 1.7.0 ended in the error above. The 1.7.0 heading is written without brackets ("## Version 1.7.0"), so every client — the ones already released included — reads it as part of the 1.7.1 section: coming from 1.7.0 or 1.6.1, the window shows 1.7.1 and then 1.7.0, each once. Tests in `tests/test_updater.py` check both cases.

</details>

---

## Version 1.7.0

Quicker to get started and easier to find your way around: a new installation is ready without setting up an account, a filter finds any connection as you type, and the login screen and the dark look have been redesigned. NEO SSH-Win Manager is now free and open source in full: the Pro licence is gone.

### Highlights

- **Start right away, no account to set up.** A new installation signs you in automatically (single-user mode). Its password is a random one, kept in Windows Credential Manager and protected by your Windows sign-in.
  - If several people use the computer, or you would rather sign in with a password, create an account under User Management → "Application login mode". Your connections and settings stay as they are.
  - An installation with one account can switch to single-user mode in the same place. The account is then renamed to "default".
  - Installations that sign in with a password keep doing so after the update. If Windows Credential Manager is not available, the app asks you to create an account as before.
- **Find any connection as you type.** The magnifier above the connection list, or Ctrl+F, opens a filter field. It looks at the name, the host and the user name, several words narrow the list further, and you see how many connections match. What you type stays there, across restarts too, until you clear it with the × in the field.
- **A redesigned login screen.** A cleaner layout with icons in the fields, a button to show the password you are typing, a warning when Caps Lock is on, and error messages in a clearly visible box.
  - A language menu at the top right switches the login screen at once. The language you pick there becomes your language in the app.
  - The login screen uses the theme, the accent colour and the language of the user who signed in last.
- **Black replaces Dark.** A classic dark mode in plain black and gray, without the blue tint. If you used Dark, you now have Black. The previous blue look is still there as "Blue (classic)", in the settings and in the installer.
- **Free and open source, with everything.** The Pro licence is gone for good. The app no longer contains a licence check and no longer contacts the licence server.

### Also new

- **Tips in the empty overview.** Where "Ready for the next step" used to stand, you now get a tip ("Did you know?"): 60 short notes on features, shortcuts and settings, and a few jokes, in all six languages. You only see tips that fit your setup, a new one each time the overview comes back, and "Next tip" shows another one.
- **Help right in the connection form.** A ? at the top of the form and beside every field opens the online documentation at the explanation of that field. Below the remote path, a tip says that it is usually your home directory on the server and that the command `pwd` shows it after an SSH login.
- **Choose the text colour on your accent colour.** The accent colour picker has a new row for the text on accent-coloured buttons: automatic, white, black or a colour of your own, with a sample. The automatic choice is better too: bright accents such as orange, a vivid green or cyan now get dark text, while blue, violet, red or pink keep white text.
- **A network of linked nodes in the background** of the empty overview, a connection's details, User Management, your profile and the login screen. Every page, and every connection, has a pattern of its own, and the text stays easy to read. You can switch it off under Settings → Appearance.

### Improved

- **The whole interface follows your language.** Some texts stayed in German or English whatever language you had chosen: the tooltips of the window buttons, "Cancel" when you rename or create a file in the file browser, the buttons of some confirmations, "Copy details" after an unexpected error, the error prefix in the status bar and the number of CPU cores in the system info. They are now translated.
- **Confirmations that delete something are red in every language.** Deleting a connection, user or template, deleting files on the server and clearing the CLI history showed the red confirm button only in English and German.
- **A tidier header and title bar.** The buttons above the connection list sit in the middle of their bar, and the "… active · … mounted" badge is no longer cut off. The header bar runs on across the gap between the connection list and the right panel, and in every theme the title bar takes the darker tone of the sidebar.
- **A friendlier check interval field.** In the settings, the check interval sits between two round buttons, − and +. Holding a button keeps counting, and the number can still be typed.
- **The login window appears a little sooner.** The main window is now loaded after you have signed in.
- **In single-user mode, the profile button is hidden**, because there is no password to change. It comes back when you create an account.

### Fixed

- **No more small windows flashing up after the login.** While the main window was being built, a small empty window appeared and vanished again for every SFTP host in your list.
- Button texts with "&", such as "Create account & start", no longer lose the "&".

Single-user mode comes from a community fork by notstevy, kept in [dennisbitsonline/neosshwinmanager-single-user](https://github.com/dennisbitsonline/neosshwinmanager-single-user). Thank you!

<details>
<summary>Technical details</summary>

#### Adopted from the fork

Taken from `ultrabuild-katzi/neosshwinmanager-single-user` (no longer online, the links lead to the copy [dennisbitsonline/neosshwinmanager-single-user](https://github.com/dennisbitsonline/neosshwinmanager-single-user)), which is based on 1.6.1, in its final state (branch `newmain2`):

- [`04241d7`](https://github.com/dennisbitsonline/neosshwinmanager-single-user/commit/04241d7a1c4809d6b14385304ee145bc2e69b5f1) / [`26256dc`](https://github.com/dennisbitsonline/neosshwinmanager-single-user/commit/26256dc6f1ae11ea674a1bc10ae37f87e4fc8322) "Single-user, automatic login": a new `application_mode` table (one row with a `single_user` flag) in `init_db()`; `AuthManager.authenticate_single_user()`, `initialize_single_user_mode()`, `enable_single_user_mode()` and `migrate_single_user_to_multi_user()`; `main.py` tries the automatic login before it shows `LoginDialog`; a first-run button in the login dialog and a login mode card in the users panel. Switching modes re-wraps the existing encryption key with the new password (a random `secrets.token_urlsafe(32)` in single-user mode), so the account id and all encrypted data stay untouched.
- [`b77e06f`](https://github.com/dennisbitsonline/neosshwinmanager-single-user/commit/b77e06f042c958d8ba782d4a610b45cc45948bd1) "Fix security issues with the single-user/multi-user mode switching": single-user mode can no longer be switched on from the login dialog with a freely chosen username and password. It is switched on only from a signed-in administrator session, and only when exactly one account exists. The users panel then shows neither the user list nor the form for new users.
- [`4970ab3`](https://github.com/dennisbitsonline/neosshwinmanager-single-user/commit/4970ab39864c9a3ad77cb85d38403834a99287be) "Improve translation": wording of `login.single_unavailable_users`.
- [`e105613`](https://github.com/dennisbitsonline/neosshwinmanager-single-user/commit/e1056134dc467ce7a28a2147c609b18fa3f14667) "Improve startup performance": `src.auth_manager`, `LoginDialog` and `MainWindow` are imported inside `main()`. Importing `src.auth_manager` reads the stored login attempts from the database; this now happens after the permission repair and `init_db()` instead of before them. Measured from source, the login dialog appears about 50 ms sooner; the time until the main window is shown is unchanged.
- `crypto.is_keyring_available()` asks the keyring backend instead of only checking that the `keyring` package can be imported.

The identifiers are the same as in the fork (table `application_mode`, Credential Manager entry `NeoSSHWinManager` / `single_user_password`, account `default`). An installation that ran the fork keeps signing in automatically after the update; this was checked against a copy of such a database.

#### Changed while adopting

- Translations for all six languages; the fork had English only.
- Switching back to multi-user login asks for the new password twice, in fields on the users panel. The fork used two plain input boxes without confirmation, so a typo would have locked the account at the next start.
- Switching to single-user mode asks for confirmation first.
- In single-user mode, the profile shows a hint instead of the password change form, which needs the current password and so could not work.
- The main window keeps its `UserConnectionManager` when the mode changes, because the account id and key stay the same. Components that hold it, such as the file browser, are not left with a second instance.
- After a mode change the users panel is rebuilt in place; `_open_users_panel()` alone would close it, since it toggles an open panel.
- In single-user mode, a missing Credential Manager entry or an unavailable keyring is logged before the login dialog is shown.
- `Session` is now imported in `main()` before its first use. Before, the import inside the `USERNAME` block made `Session` a local name of `main()`, so starting without a `USERNAME` environment variable raised `UnboundLocalError`.
- Not adopted, because nothing used them: `AuthManager.set_single_user_mode()` and the strings `login.enable_single`, `login.single_title`, `login.single_username` and `login.single_password`.
- New tests in `tests/test_single_user_mode.py` cover the first setup, the automatic login, both switches with an existing connection, the rollback when Credential Manager cannot store the password, input checks and the import order in `main.py`.

#### Login screen

- `LoginDialog` is rebuilt: a frame with a soft glow in the accent colour, a card with the form, leading icons in the fields (`QLineEdit.addAction`, new `user.svg` and `eye-off.svg` in the style of the other icons), a show/hide action in password fields, and errors in a box with the `alert-triangle` icon instead of a "⚠" prefix. A Caps Lock hint (`GetKeyState(VK_CAPITAL)`) appears while a password field has the focus. The first-run form puts single-user mode below an "or" divider.
- A language menu (names from the new `i18n.LANGUAGE_NAMES`, which the settings page now uses too) rebuilds the form in the picked language, keeps what was typed and switches the layout direction for Arabic. A successful login stores the picked language for that user (`AuthManager.set_user_language()`); a registration always stores the language shown.
- New column `users.last_login_at`, set by `AuthManager.record_login()` after every sign-in in `main.py`, including single-user mode. `AuthManager.login_screen_appearance()` returns theme, accent colour and language of the user who signed in last; accounts from before the column count as never signed in, so the oldest account decides until someone signs in. Before the first account exists, the installer's choices apply. `main.py` applies them before it shows the dialog, and `LoginDialog(theme=…)` passes the theme on to the dialog's title bar. Theme, accent colour and language are stored unencrypted, so no password is needed to read them.
- The styles are in the dark and light stylesheets; the gray theme derives them as usual. `primaryBtn` and `secondaryBtn` have a `size="large"` variant. The language menu draws its chevron in the theme's icon colour, because the shared chevron uses `currentColor`, which renders black in a stylesheet `url()`.
- The lockout countdown writes days as "d" instead of the German "T", and keeps running when the language is switched.
- The network of linked nodes from the About banner moved to `src/ui/node_network.py` (`paint_node_network()`). The banner draws it from there, pixel for pixel as before; the login screen's backdrop draws two copies in the accent colour, offset against each other and running past the window edges beside the header.
- New README screenshot of the login screen.
- `NodeFieldBackdrop` (also in `node_network.py`) draws a field of node clusters behind the content of a widget: a child that follows the host's size and is lowered below its other children. The user management and the profile use one on the scroll area's viewport, so it stays put while the cards scroll over it (checked in a real window: after scrolling, the screen matches a full repaint pixel for pixel); the right panel keeps one on its scroll viewport for the empty overview and a connection's details, where the seed is the connection's id (`host:<id>`), so every connection has a pattern of its own; `show_field()` takes the widget to keep clear (`quiet`). `node_field()` builds the field from a seed per page: two opposite corners and one or two edges get a cluster each, in one of three styles (a mesh with shaded triangles, a star around a hub, a winding chain with side shoots), the other corners often a smaller, paler one; dashed long links join some clusters, and loose dots sit near the edges. Clusters are laid out in px from their anchor, so they keep their shape at any window size, and some of their nodes lie beyond the edge, so links run out of the page. The opacity falls from the edges towards the middle; around the overview's text it drops to nothing, and links that would cross the text are left out. Right-to-left layouts mirror the field. Tests in `tests/test_node_network.py`.
- New tests in `tests/test_login_dialog.py` cover the look of the last user, the installer fallback, the language switch, storing the picked language, the password toggle, the Caps Lock hint and the error box.

#### Themes, header and title bar

- The theme id `dark` now means black: `build_stylesheet("dark")` returns `BLACK_STYLESHEET = _to_black(STYLESHEET)`, derived from the navy sheet like the gray one, through `_BLACK_MAP` and `_BLACK_RGBA`. Every neutral becomes an untinted gray (r = g = b): black (`#000000`) for the frame (title bar, sidebar, headers, status bar), `#0a0a0a` for the content and `#121212` for cards, all darker than in the gray theme. Accent shades, accent tints and the semantic colours stay as in the navy sheet, which is now the theme `blue` ("Blue (classic)").
- Settings and `install_prefs.json` that store `dark` get black without a migration, and so do new installations, where `dark` was and stays the default. `THEMES` is `("dark", "blue", "gray", "light")`; `THEME_COLORS`, `dark_tone()` (unchanged colours only for `blue`), the title bar palettes (`DARK_PALETTE` black, `BLUE_PALETTE` navy) and the file browser palettes (`DARK`, `BLUE`) follow. The settings and the installer list Black, Blue (classic), Gray and Light; the installer writes `dark`, `blue`, `gray` or `light`.
- The title bar painted no background of its own: `CustomTitleBar` is a `QWidget` subclass, which draws a stylesheet background only with `WA_StyledBackground`. What showed was `#fwOuter`, the window colour (gray: `#1f1f1f` against the `#181818` frame). It now sets the attribute, and the title bar palettes take the sidebar's colour: `#000000` (black), `#0a0a0f` (blue), `#181818` (gray), `#e4e8ef` (light, with darker hover and pressed fills). A test compares the palette with the `#sidebar` colour of every sheet.
- The header rows above the connection list and the right panel are 52 px high but had 12 px margins at the top and bottom, which left 28 px for 30–32 px controls: they sank onto the bottom border and the badge was cut off. The margins are now 0, so the controls are centred. The badge is hidden while there are no connections instead of showing as an empty pill.
- The splitter handle (`_PillHandle`) carries a `#splitterHeaderBand` child, 53 px high (the 52 px header plus its border), in the header colour and border, so the window colour no longer shows between the two headers. The connection list's header border has the right panel's colour (`#1f2b3a`) instead of a darker one. The handle's pill follows the accent colour.
- New setting `background_network` (column `app_settings.background_network`, default 1, a checkbox under Appearance): `node_network.set_background_enabled()` switches every `NodeFieldBackdrop` and the login screen's networks off; the About banner keeps its network. `AuthManager.login_screen_appearance()` returns it as well, so the login screen follows the user who signed in last.
- In single-user mode the sidebar hides the profile button (`_sync_profile_btn()`, also run after switching the login mode).
- New `Stepper` widget (`src/ui/widgets/stepper.py`) for the check interval: a `QSpinBox` without its buttons between two round 24 px buttons with the `minus` and `plus` icons, which repeat while held and turn pale at the ends of the range. It offers `value()`, `setValue()`, `setRange()` and `valueChanged`, so the settings form reads and checks it as before. Styles `#stepper` and `#stepperBtn` in the dark and light sheets; tests in `tests/test_stepper.py`.
- `accent_text_color()` finds the text colour on the accent with APCA (SAPC 0.0.98G): white while its lightness contrast is 65 or more, otherwise white or near-black (`#111111`), whichever has the higher WCAG contrast. The old rule (relative luminance above 0.36 gives dark text) put white text on orange `#f97316` (2.8:1) and on green `#00b62f` (2.7:1); now every tested accent gets at least 3:1.
- A text colour of the user's own: setting `accent_text_color` (column `app_settings.accent_text_color`, "" = automatic), passed with the accent through `set_current_accent(accent, text_color)` and `build_stylesheet(theme, accent, text_color)`. `text_on_accent()` returns the colour in use for the current accent; the About banner, the "Active" pill, the file browser's selected rows and the primary buttons use it. `AccentColorDialog` has radio buttons for automatic (naming its pick), white, black and custom with a HEX field, a sample, `textColorChanged` for the live preview, and `pick()` returns (colour, text colour); "Standard" also resets the text to automatic, and Cancel restores both. The accent button in the settings shows an "A" in the text colour. The login screen takes the text colour of the user who signed in last.
- Tests in `tests/test_theme_accent.py` cover the black sheet (untinted, darker than gray, every navy neutral mapped), `dark` showing black and `blue` the navy look, the palettes, the title bar storing the new settings, the automatic and the chosen text colour on the accent and the picker's text colour row; `tests/test_node_network.py` covers switching the network off.

#### Help links and screenshots

- `src/help_links.py` builds the docs URLs: a page (`connections`, `settings`, `interface`, `users`) and an anchor, on the German site while the UI speaks German and on the English one otherwise. The connection form has a help button in the right panel's header (anchor `connection-form`) and a 16 px "?" (`#fieldHelpBtn`) beside the label of every field and section; their anchors are listed in `help_links.CONNECTION_FIELDS`, and a test checks that the form uses no other. New hint `addedit.path.hint` below the path.
- New README screenshots: every screen in the four themes as one 2x2 picture (Black and Gray with the accent `#228c2b`, Light and Blue (classic) with the default accent), with fictional hosts and data. They were taken from the running app against a local demo SSH/SFTP server; the old single-theme pictures are gone.

#### Connection filter

- A new `magnifier.svg`, drawn for this button (a lens with a glint and a heavier grip), opens the filter field below the connection list's header; Ctrl+F does the same and is switched off on the file browser page like the other main window shortcuts, so the browser's own Ctrl+F stays unambiguous.
- `src/connection_filter.py`: a connection matches when every word of the query appears, ignoring case, in its name, host, user or "user@host". `_apply_list_filters()` replaces `_apply_group_filter()` and applies the group filter and the text filter together on every keystroke; the field shows "3 of 8" (out of the connections in the selected group) or "No matches".
- The filter text is stored per user in `app_settings.connection_filter_enc`/`connection_filter_iv`, encrypted with the user's key like the connections it may name, in columns of their own that saving the settings never overwrites (`get_connection_filter()`, `save_connection_filter()`). It is saved with every change and restored at the start, with the field open. It is cleared only by hand: the × in the field. A second click on the magnifier or Esc closes the field only while it is empty; Esc in a filled field just leaves it.
- Tests in `tests/test_connection_filter.py` cover matching, the encrypted storage and that saving the settings keeps the filter.

#### Tips in the empty overview

- `src/tips.py` holds the tips: each is a translation key (`tip.<id>`) and a condition on a `TipContext`, which holds the user's settings, the number of connections and of SFTP connections, mounted drives, groups, templates, plain FTP hosts, password or key login, CLI access, single-user mode, whether single-user mode could be switched on, and admin rights. `TipContext.collect()` derives it from the connections; the main window builds it in `_tip_context()` and asks `AuthManager.can_enable_single_user_mode()`, which probes Credential Manager, only for an admin with password login.
- The tips share the heading `tip.title`; every joke has one of its own (`tip.<id>.title`, see `Tip.title_key`).
- `pick_tip()` picks at random among the tips that apply and avoids the last 20 shown; while there is no connection, the tip on adding one comes first. The texts `panel.placeholder.title` and `panel.placeholder.body` are gone.
- The overview's body text has a minimum height instead of a fixed 45 px, so longer tips are not cut off. New style `#tipNextBtn` in the dark and light sheets, in the accent colour.
- Tests in `tests/test_tips.py` cover the translations (every tip in every language, no texts left without a tip), the conditions (single-user mode, settings that are already on, the chosen terminal, no connections, FTP hosts) and that tips do not repeat.

#### Single-user mode by default

- `main.py` starts with `AuthManager.sign_in_automatically()`. It signs in single-user mode as before; when no account exists yet, it sets single-user mode up through `initialize_single_user_mode()`, so the first start shows no login dialog. If that fails (Windows Credential Manager unavailable, or the password cannot be stored), it logs why and the registration form appears as before. Installations with password login are not affected.
- The new account takes the installer's language and theme, like any first account.
- In the users panel and the profile, single-user mode now talks about creating an account: the button reads "Create account" instead of "Enable multi-user login", in all six languages.
- New tests in `tests/test_single_user_mode.py` cover the first start with and without Credential Manager, a failed store and an installation with password login.

#### Fixed: texts that bypassed the translations

- Texts written into the code instead of going through `tr()` now have translation keys in all six languages: the tooltips of the window buttons (`custom_titlebar.py`, `frameless_dialog.py`) and of the dialog height button (`dialog_utils.py`); "Cancel"/"OK" in `StyledInputDialog` and "OK" in `StyledMessageBox`; the confirm buttons for deleting a user and resetting a password; the "Copy error message" tooltip; the "Error:" prefix in the status bar; "Copy details" in the crash dialog; the "Exit {code}" badge in the CLI history; the debug window titles.
- `StyledMessageBox.question()` defaulted to the German "Ja"/"Nein". The defaults are now `tr("dialog.yes")`/`tr("dialog.no")`, resolved when the dialog opens, because the language is only known at runtime. This affected the confirmation for deleting a template.
- `StyledMessageBox` chose the red confirm button by looking for "löschen", "delete", "entfernen" or "remove" in the message, so it worked only in German and English. A `destructive` parameter replaces the word list; the six confirmations that were red in English pass `destructive=True`. Deleting local files, which go to the Recycle Bin, stays blue as before.
- The CPU line in the system info used a hard-coded "cores"; it now uses the existing `sysinfo.cores` key.
- The warning shown when the GUI exe is started with `--connect-cli` uses the language chosen in the installer (`install_prefs.json`), since no user is signed in at that point.
- `QPushButton` reads "&" as a shortcut marker. The texts of `login.create_account`, `logout.quit_unmount` and `update.btn.install_now` are escaped to "&&", as the file browser already did for `fb.settings.confirm_move`.
- Errors from switching the login mode are raised as `SingleUserModeError` with a translation key instead of English messages. Unexpected errors show a translated sentence with the technical detail in brackets.
- Adding a user whose name already exists showed SQLite's "UNIQUE constraint failed" text; it now says that the name is taken.
- `tests/test_ui_translations.py` checks that all languages have the same keys, that every `tr()` key exists, that no live module passes a fixed text to a widget, and that the dialogs, title bar and message boxes show translated texts in English, Spanish and Russian. Three modules that nothing imports any more (`settings_dialog.py`, `add_edit_dialog.py`, `loading_overlay.py`) and the unused `UserManagementDialog` are left out of the text check; a test fails if one of them is used again.

#### Fixed: windows flashing up after the login

- `ConnectionCard._build_ui()` made the SSH button visible before adding it to the card's layout. A widget shown without a parent is a top-level window, so every SFTP card showed a 32×32 window until the layout adopted it a moment later; FTP cards hide the button and were not affected. `setVisible()` now comes after `addWidget()`.
- Found by logging every window shown (`SetWinEventHook`) while the app started without a console, the way the built exe does, and by recording each widget shown as a window inside the app. The automatic reconnect started `sshfs.exe` and `label` with `CREATE_NO_WINDOW` and showed no window; after the fix, the login, the telemetry question and the main window are the only windows left.
- `tests/test_no_flashing_windows.py` fails if building a connection card (SFTP, SFTP mounted, FTP) shows any window.

#### Removed: Pro licence

- `src/pro_manager.py` is deleted: the licence activation against `neo_pro_validate.php`, the local HMAC check, the machine ID read via `wmic` and the switches `SHOW_PRO_UI` and `FREE_TERMINAL_SESSION_LIMIT`.
- The hidden licence section of the settings (`_build_pro_settings`, `_sf_activate_pro`) and the terminal session limit (`_terminal_limit_reached`, `_show_pro_session_limit_dialog`) are removed from `src/ui/main_window.py`. `_add_terminal_session()` now opens the session directly.
- The `pro_licenses` table is no longer created, and a migration drops it from existing databases together with any stored licence token.
- The translation keys `settings.section.pro`, `settings.pro.*` and `pro.session_limit.*` are removed from all six languages.

</details>

---

## [1.6.1] — 2026-09-28

### What changes for you

- **Updates install themselves again.** Since version 1.5.4, an update that was downloaded and set to install at the next start was never installed: the installer did not start. From 1.6.1 on, the app hands over to the installer, which installs the update in the background and then starts the app again.
  - If you are still on 1.6.0 or older, install 1.6.1 once by hand: click "Download in browser" in the update window, or download the setup from the [releases page](https://github.com/gregorkrebs/NeoSSHWinManager/releases/latest) and run it. Your connections and settings are kept.
- **The update window is easy to read.** Headings, lists and bold text are shown formatted instead of as raw markup, and you see the changes of every version since the one you have installed.
- **Drag & drop in the file browser works again.** In 1.6.0, dropping files onto the file list or the folder tree showed an error message and nothing was transferred, whether the files came from the other side of the browser, from Windows Explorer or from a mounted drive. Uploads, downloads and moves by drag & drop now work as intended. Dropping onto the path bar was not affected.

<details>
<summary>Technical details</summary>

#### Fixed

- **In-app updates never installed (1.5.4 to 1.6.0).** `launch_pending_installer()` handed over to a hidden `cmd.exe` script that waited for the app to exit and then ran the installer. Started from the windowed app, which has no console, the script inherited invalid standard handles and died at the first `find` of its wait loop. The installer never ran, and the script never started the app again. A frozen stand-in app reproduced this; with valid standard handles, the same script ran through.
  - The script is gone. The app now starts the installer itself with `/SILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS /WAITPID=… /RELAUNCH=… /LOG=…`, with valid (`DEVNULL`) standard handles, and quits.
  - The installer's `[Code]` section waits in `InitializeSetup` until the app's processes have exited: the app itself and, in the onefile build, its bootloader, which keeps the exe locked a little longer. It waits up to 60 seconds for each. `DeinitializeSetup` starts the app again, also when the installation failed or was cancelled.
  - The installer writes its log to `%APPDATA%\SSHWinManager\updates\install.log`. A `run_update.cmd` left over by an older version is removed.
- A silent installation (an in-app update) no longer overwrites `install_prefs.json` with the default language and theme. The preferences page is not shown in a silent run, so there is nothing to save.
- **The update dialog showed release notes as plain text**, so Markdown and the `<details>` block of the technical notes appeared as raw markup. The dialog now renders Markdown (`Qt.TextFormat.MarkdownText`) with clickable links, leaves out the technical details, and uses the better readable `dialogLead` style. In the light theme, the notes no longer sit on a dark background.
- **Release notes cover every version between the installed and the new one.** They are taken from `CHANGELOG.md` at the release tag, with the release text as a fallback.
- New tests in `tests/test_updater.py` cover the installer command line, the one-time handover at startup and the release notes.
- `FileView.dropEvent` (`src/filebrowser/ui/pane.py`) and `FsTree.dropEvent` (`src/filebrowser/ui/tree.py`) called `QAbstractItemView.stopAutoScroll()`, which PyQt6 does not expose. Every drop onto a file list or folder tree raised `AttributeError` before the transfer or move was queued. Both now reset the view through the base class's `dragLeaveEvent()`, which stops the auto-scroll timer and returns the view to `NoState`.
- A new UI test drops files from the PC side and as Explorer URLs onto the server's file list and folder tree and checks that they arrive.

</details>

---

## [1.6.0] — 2026-09-27

The biggest update so far: Windows servers now work throughout the app, and the file browser has been rebuilt from scratch and moved into the main window.

### Highlights

- **Full support for Windows servers.** Servers running OpenSSH for Windows now work everywhere in the app, not only in the terminal:
  - Browse, upload and download files. The file browser opens in your Windows home folder and understands Windows paths such as `C:\Users\me` or `W:\data`.
  - Mount a Windows server as a drive, including a subfolder such as `C:\Projects`. Mounting `/` now gives you your home folder instead of a list of drive letters that Explorer cannot show.
  - System info shows the Windows version, CPU, memory and the server's drives, just like on Linux.
  - Packing and extracting archives, "Fetch from URL" and "Open terminal here" use PowerShell on Windows servers.
- **A completely new file browser, built into the main window.** Open it with the new folder button in the sidebar, or from any host.
  - All your hosts in one place, each in its own tab. "Connect" (Ctrl+Shift+O) opens another saved host without leaving the browser.
  - This PC and the server side by side (F9), with drag & drop between them, optional folder trees and a clickable path bar that also accepts dropped files.
  - A transfer queue you can pause, resume, cancel and retry. Interrupted transfers continue where they stopped, and a dropped connection reconnects on its own.
  - Undo and redo (Ctrl+Z / Ctrl+Y) for moves, renames and new folders.
  - When a file already exists, you choose: overwrite, skip, keep both, or compare the two files first.
  - Files open in the program of your choice, and saving uploads them back to the server.
  - Folder sync with a preview, archives packed and extracted on the server, files fetched from a web address straight onto the server, permissions and folder sizes.
- **No more limit on terminal sessions.** The integrated terminal used to allow three sessions at a time. That limit is gone, and the Pro licence section has been removed from the settings.
- **No more crash on startup on security-hardened Windows systems** ([#22](https://github.com/gregorkrebs/neosshwinmanager/issues/22)). Versions 1.4.0 to 1.5.5 could lock themselves out of their own data folder and then crash on every start. 1.6.0 repairs the folder permissions on its own, usually without asking anything.

### Also new

- A "..." row at the top of every folder list takes you one level up.
- Moving files or folders by drag & drop asks before it moves anything. You can switch the question off, and back on under Settings → View.
- The server folder tree starts at the connection's folder, so it also works for hosting accounts that may not open `/` or `/home`.
- If you agreed to the anonymous usage statistics, they now also include which interface language you use, so we can see which translations matter. Nothing is sent without your consent. The consent dialog now lists exactly what is sent and appears in your language.

### Improved

- The status row in the connection panel:
  - The green "Connected" badge and the green folder open the drive in Explorer.
  - A grey folder means "not mounted"; one click mounts the connection.
  - A second folder marked "FTP" opens the file browser.
- The unmount button is now red, so it is clear that it disconnects.
- System info on Linux reads memory and disk sizes more reliably, and no longer shows "Loading…" behind its loading popup.
- The first system info request to a new host no longer ends in an error.

### Fixed

- The file browser turned many hosts away with "Host key was rejected" without asking. It now asks, showing the fingerprint of the key the server actually presents, and warns clearly when a known host's key has changed.
- Opening the file browser again for a host that failed to connect now tries again.
- The permission repair offered at startup could not fix the problem behind the crash above. When it was confirmed with a different administrator's password, it could also hand the data folder to that administrator. Both are fixed. If the folder still cannot be opened, the app now explains how to fix it instead of crashing.

### Removed

- The old SFTP browser window, replaced by the new file browser.

<details>
<summary>Technical details</summary>

1.5.6-dev was a test build for issue #22; its fixes are part of this release.

#### File browser (`src/filebrowser/`)

- **A page of the main window.** `FileBrowserView` (`src/filebrowser/ui/view.py`, a `QWidget`) is page 2 of the main window's stack, created on first use and kept until the app quits. Leaving the page only hides it: connections and transfers keep running, also while the window is minimised to the tray. `shutdown()` disconnects everything when the app quits, after the main window has asked about running transfers.
  - While the page is shown, the main window's own shortcuts (F2, Del, Esc, Ctrl+S/N/E) are disabled; otherwise Qt would treat the browser's F2/Del as ambiguous and trigger neither.
  - "Open terminal here" switches back to the connections page, where the terminal lives.
  - A theme switch re-colours the browser in place (`set_theme()`); hosts stay connected.
  - Sidebar button with the host panel's "FTP" folder icon, tooltip `sidebar.file_browser`.
- **One browser for all hosts.** "Connect" (Ctrl+Shift+O) opens any saved connection in a new tab. Opening the browser from the main window adds the host as a tab, or brings its tab to the front if it is open already.
  - Tabs of the same host share one login, one transfer queue and one undo history. The transfer list and log show the host of every job.
  - Closing a host's last tab logs out of it; the browser stays open and can connect again.
  - A host that fails to connect keeps its tab, with the error and a "Connect again" button.
- **Split mode** (one click or F9): this PC on the left (starts in `C:\`), the server on the right, transfers by drag & drop, F6 or context menu. The divider goes all the way to either edge and folds that side away. Both sides shrink to about the same width: the path bar moves leading segments into a "…" menu instead of demanding the width of the whole path.
- **Optional folder trees** on the outer sides, loaded lazily and showing folders and files.
- Tabs, clickable breadcrumbs with typed paths, per-connection bookmarks, a filter field, multi-selection, and mouse back/forward buttons.
- A "..." row at the top of every list leads one level up (double-click or Enter), and files dropped onto it go to the parent folder. It stays on top in every sort order, is never filtered away, and is not counted or selected as a file.
- The full set of standard shortcuts: F2, F5, Del, F7, Alt+Enter, Ctrl+L, Ctrl+F and more; F1 lists them all.
- **Transfer queue** with separate limits for parallel uploads and downloads, and upload/download speed limits. Pause, resume, cancel and retry are available per job, alongside a transfer log with CSV export.
  - SFTP transfers run over extra channels of one SSH login; FTP uses a small session pool.
  - Interrupted transfers resume from their offset (SFTP seek, FTP `REST`/`APPE`), and a dropped connection is re-established automatically.
  - Timestamps are preserved; optional SHA-256 verification runs after each transfer.
- **Conflict dialog** with overwrite, skip, keep both (`name_1.ext`, counting up), resume, and "apply to all" for the current action.
  - "Compare" shows both files side by side with metadata on top: text files as a line diff, images as previews, binaries as an identical/different check.
- **Open with**: files open in the program chosen for their extension. The program is asked for once per extension and remembered; the mapping can be edited under Settings → Programs. Saving a file uploads it back, with a warning if the server copy changed in the meantime.
- **Fetch from URL** (upload menu, Ctrl+Shift+L) puts a file from the web onto the server. The server downloads the file itself (curl/wget, PowerShell on Windows) or it is streamed through the PC without a temporary file. Only `http`/`https` URLs are accepted.
- **Server-side archives** via SSH exec for Linux and Windows servers: pack, extract, upload a folder as one archive, and download as an archive.
  - Windows commands are shipped as PowerShell `-EncodedCommand` and call `System32\tar.exe` explicitly, never a GNU tar from `PATH`.
- **Folder sync** (upload, download or both directions, optional mirror delete) with a preview list before anything runs.
- **Other tools:** properties dialog with a chmod editor and folder size; duplicate; copy path; new empty file; "Open terminal here", which starts an integrated terminal session already `cd`'d into the folder.
- **Drag & drop onto the path bar and the folder tree.** Files and folders can be dropped onto any path segment, for example the parent folder, or onto a folder in the tree; the target is highlighted while dragging. Collapsed tree folders open when the drag rests on them. The same move works on the local side in split mode.
- **Undo / redo** (Ctrl+Z, Ctrl+Y / Ctrl+Shift+Z, toolbar and context menu) for moves, renames, and new folders or empty files. Undoing a new folder or file only removes it while it is still empty. Items that can no longer be undone are reported and dropped from the history. Panes and tabs inside a moved folder follow it.
- **Confirmation before moving by drag & drop**, with "Don't ask again". The question can be switched back on under Settings → View.
- The server folder tree starts at the connection's path, or the account's login folder when none is set, instead of `/`. Many hosting accounts may not list `/` or `/home`, so the tree could never be opened down to their own folder. A setting shows the tree from `/` again.
- Browser settings are stored per user in two new encrypted `app_settings` columns (`sftp_browser_enc`/`_iv`), separate from the regular settings form so that neither can overwrite the other.
- Tab close buttons are drawn in the theme's colours with room to their right; Qt's white tab-bar base line is switched off.
- A listing that finishes after its tab was closed no longer shows a "Server connection dropped" error.
- `src/ui/sftp_browser.py` and `src/ui/sftp_worker.py` are removed (superseded by `src/filebrowser/`).

#### Windows servers

- **Windows OpenSSH servers are detected** from the SSH banner without logging in (`src/remote_os.py`).
  - The file browser starts in the user's home and accepts Windows paths (`W:\data`, `src/remote_path.py`).
  - SSHFS mounts accept Windows subpaths; mounting `/` on a Windows server mounts the home folder instead of the drive list, whose `C:`-style names Explorer cannot display.
- **System info supports Windows servers** (PowerShell/CIM) and lists attached drives with usage:
  - Linux: mounted block devices; tmpfs, loop, network and FUSE mounts are skipped.
  - Windows: lettered volumes on a disk partition; mapped UNC, SSHFS/WinFsp and `subst` drives are skipped.
  - USB devices are marked as external.
- Linux system info reads memory and disk as raw KiB figures and formats them itself, instead of splitting localized `free -h`/`df -h` output.
- The host key is added to `known_hosts` before the system-info SSH call, so a first-time host no longer shows an error.

#### Host keys

- **The file browser rejected hosts whose key it could have verified or asked about.** Unknown hosts were fingerprinted with a separate `ssh-keyscan` run. When that run returned nothing, for example after a timeout, the connection failed with "Host key was rejected" without asking. The fingerprint it did show was of whichever key `ssh-keyscan` listed first, not necessarily the key that was then trusted. The question now shows the fingerprint of the key the server actually presented during the connection.
  - Every key type stored in `known_hosts` for the host is preferred during negotiation. paramiko's own check only prefers the first stored type and fails when the server picks another one.
  - A changed key is refused with an explicit warning that names the `known_hosts` file.
  - New entries are written with LF line endings on a fresh line.

#### Pro, telemetry, About

- Pro is switched off in the UI: `SHOW_PRO_UI = False` hides the licence section in the settings, and `FREE_TERMINAL_SESSION_LIMIT = None` removes the three-session limit of the integrated terminal (both in `src/pro_manager.py`). Activation, the licence check and the `pro_licenses` table are unchanged, so both can be switched on again there. Opening the settings no longer runs the licence check (it queries `wmic`).
- Telemetry sends a `language` query parameter (`i18n.current_language()`: `en`, `de`, `es`, `ru`, `nl` or `ar`) with every event. The stats server stores it in a new `events.language` column, added automatically to existing databases; values that are not a language code are stored empty rather than rejected.
- The telemetry consent dialog is translated into all six languages (it was German only) and, like the settings hint, lists everything that is sent: install/login/update counters, app version and interface language.
- About window: author website `https://www.gregorkrebs.dev`; the docs link is `/de/docs/erste-schritte` for a German interface and `/en/docs/getting-started` otherwise (`docs_url()`). The "Additional contributors" entry and the second author link are gone.

#### Connection panel

- The status row in the connection panel now works like this:
  - The green "Connected" pill and the green folder open the mounted drive in Explorer.
  - The folder is always shown: grey while unmounted, where a click mounts the connection.
  - A second, always-visible folder marked "FTP" opens the file browser.
- The unmount dash is red, both in the list and in the panel header.
- System info no longer shows a "Loading…" text behind the loading popup.

#### Fixed (issue #22 and permission repair)

- **The app locked itself out of its own data folder on startup and then crashed on every launch (GitHub issue #22, affects 1.4.0–1.5.5).** The CWE-732 ACL hardening introduced in 1.4.0 replaced the DACL on `%APPDATA%\SSHWinManager` and `data.db` with a single ACE granting the owner `FILE_GENERIC_READ | FILE_GENERIC_WRITE` — a mask that omits `FILE_TRAVERSE`, `DELETE` and `WRITE_DAC`, and that removed SYSTEM and Administrators entirely. Without `FILE_TRAVERSE` nothing inside the folder can be opened on any installation that does not hand out `SeChangeNotifyPrivilege` ("bypass traverse checking"), which security-hardened Windows 10 policies routinely withhold: startup died with `GetFileSecurity: Access denied` (1.5.2) or `sqlite3.OperationalError: unable to open database file` (1.5.3–1.5.5). Without `WRITE_DAC` the next start could not undo it, and because the app re-applied the same ACL on every launch, a manual `icacls /reset` held only until the next start. Removing Administrators is why launching as administrator did not help either. The owner ACE now grants full access (SYSTEM included — it can take ownership of any file regardless, so excluding it bought no security), directory ACEs are inheritable, and hardening that would cost the app access to its own data is detected and rolled back instead of persisted. Other users on the machine still have no access to the credential database.
- **The permission repair could not repair permissions.** `repair_owner()` only ever rewrote the *owner* field, never the DACL, so it had no effect on the failure above — hence "regardless of whether you click Yes or No, the app crashes" in the report. It now resets the DACL as well. The startup check also tests whether the folder is actually usable instead of inferring it from the owner field, and repairs what it can in-process first: rewriting a DACL only needs `WRITE_DAC`, which the owner always holds implicitly, so the common case is fixed silently with no UAC prompt and no dialog at all.
- **An elevated repair could hand the data folder to the wrong account.** If the UAC prompt was answered with a *different* administrator's credentials, the elevated helper took ownership for that administrator, since it read `%USERNAME%` from its own environment. The user's SID is now passed to the helper explicitly (`--repair-permissions "<paths>" "<sid>"`).
- The current user's SID is read from the process token instead of being looked up from `%USERNAME%`. The environment variable is inherited from whatever started the app and can resolve to a different account (renamed account, a domain account sharing the name, `runas`, a scheduled task) — writing an owner-only DACL for the wrong SID is what makes the lockout permanent.
- A data folder that still cannot be opened after the repair now explains the problem, names the folder and gives the `takeown`/`icacls` commands to fix it, instead of crashing with a stack trace into `crash_report.txt`.
- Opening the file browser again for a connection whose first attempt failed now retries the connection instead of only raising the old window.

</details>

---

## [1.5.5] — 2026-08-16

### What changes for you

- **See what ran over the command-line tool.** A new "View CLI history" button in the connection details lists every command run through `NeoSSHWinManager-cli.exe` with its output and exit code, and complete interactive sessions. The history can be downloaded as a text file and is stored encrypted.
- **Mounted drives stay mounted.** Drives no longer disappear on their own, and disconnecting works reliably.
- **The command-line tool is dependable in scripts.** It now reports failures through its exit code, its output can be redirected to a file, and long commands are no longer cut off after 30 seconds.

<details>
<summary>Technical details</summary>

#### Added

- **CLI history: what was run over the CLI companion is now visible in the app.** Every `NeoSSHWinManager-cli.exe` invocation against a saved connection is recorded and can be reviewed inside the GUI — both `--exec` calls (command, output, exit code) and interactive sessions (full screen transcript). A new "View CLI history" button in the connection details opens a dedicated panel (`src/ui/cli_history_panel.py`) listing entries newest first — a Session/Command badge, timestamp (start–end for sessions), the command line and its exit code, with the output collapsed until clicked so long histories stay scannable — plus "Download as .txt" for the complete history and "Clear history". UI strings ship in all six supported languages.
- History entries are stored in a new encrypted `cli_history` table: command and output are encrypted with the same per-user key as connection passwords, never written in plaintext, and are capped at 500 entries per host (oldest pruned by insertion order) and 256 KB per entry to bound database growth. The CLI process never holds the GUI session's encryption key, so it hands the entry to the running GUI instance over the existing user-restricted IPC pipe (new `cli_log` action, same access-key check and per-PID rate limit as `cli_connect`), which does the encrypting and storing.
- Interactive session transcripts are rendered the way the screen actually looked rather than dumped as a raw byte stream: backspace and DEL now delete the character to the left instead of leaving `\x08` litter in the log after a typo, and a bare carriage return repositions the cursor instead of being treated as a newline — so progress bars (pip, apt, curl, docker pull, npm) show their end state instead of one line per redraw. ANSI/VT100 escape sequences are stripped. Recording is strictly best-effort and fully exception-swallowed; it can never affect the SSH session, its exit code, or its runtime.
- `NEOSSH_EXEC_TIMEOUT` (seconds) sets an optional time limit for `--exec`; unset means no limit.

#### Fixed

- SSHFS drives no longer disappear because their long-running process lost or blocked on GUI-owned debug pipes. Mounts now run in foreground mode with parent-independent standard handles, retain their process handle, and require a free drive letter that becomes stably available.
- Disconnect now finds the exact SSHFS process through the bundled psutil dependency instead of the deprecated WMIC command, treats an already absent drive as success, and cancels stale Explorer label updates that could create ghost-drive entries.
- **The CLI tool always exited with code 0, even when nothing worked.** `launch_ssh_in_current_terminal()` returned nothing and `cli_main.py` reported success unconditionally, so a failed connection, a rejected host key or a failed authentication was indistinguishable from a successful run — scripts calling the CLI could not detect failure at all. The function now returns an exit code, and `--exec` propagates the *remote command's* exit status (via `recv_exit_status()`) instead of discarding it.
- **`--exec` output was lost whenever the caller redirected stdout.** Output was written to the `CONOUT$` console screen buffer through `WriteFile`, which is not the process's stdout: `NeoSSHWinManager-cli.exe --connect-cli … --exec "…" > out.txt` reported success and produced an empty file. Non-interactive mode now writes exclusively to the real process streams, and the interactive path falls back to them if no valid console handle exists instead of writing into the void.
- **`--exec` aborted after 30 seconds.** The hardcoded timeout was too short for anything substantial (test runs, `npm install`, backups) and cut execution off mid-command; `ssh` itself imposes no such limit. There is no default limit anymore — see `NEOSSH_EXEC_TIMEOUT` above.
- `--exec` status messages ("Connecting to …") went to stdout and contaminated the command output that scripts parse; they now go to stderr, leaving stdout to the remote command alone. Execution errors with an empty `str(e)` — common for `socket.timeout` — no longer produce a bare "Error executing command:" with no cause, and a timeout now says so explicitly and points at `NEOSSH_EXEC_TIMEOUT`.
- **The IPC listener silently dropped any request larger than 64 KB.** A single `ReadFile` against a message-mode pipe signals an oversized message with `ERROR_MORE_DATA` rather than an error, so the GUI just saw a truncated payload fail to parse and handled no request at all. The listener now drains the full message (with a 2 MB ceiling) and the pipe buffers were raised to 1 MB — required for `cli_log` entries carrying command output, and a latent bug for any future large request.

</details>

---

## [1.5.4]

### What changes for you

- **Updates actually install.** Before, the update function could download a new version and then silently keep starting the old one. Updates are now installed with the Windows installer on the next start, or right away with "Restart and install now".
- Downloaded updates are checked against a checksum before they are installed.
- If you agreed to the anonymous usage statistics, they now also count how the update function is used.

<details>
<summary>Technical details</summary>

#### Added
- **Use of the update function is now part of opt-in telemetry.** Users who have consented to telemetry transmit additional information regarding whether they use the update function, how they access it, and whether an update was actually performed: `update_check` (with `source=startup|settings` and `result=available|uptodate|failed`), `update_action` (which button was pressed: Download, Browser, Later, Install Now, Enable/Disable for next startup), `update_download` (`ok|failed`), and `update_result`. Each event also includes the currently running version. No new personal data is collected; the events act as counters without any identifying markers, and the entire transmission remains subject to the `telemetry_enabled` setting.
- It is not possible to determine whether an update was actually successful while the process is underway: the installer provides no feedback and only executes after the application has closed. Therefore, `launch_pending_installer()` creates a file named `update_attempt.json` alongside the pending update marker. Upon the next startup, the running version is compared with the recorded target version: the result is `installed` if they match, and `not_installed` if the installation was aborted or failed. Entries older than one week are discarded without analysis rather than being included in the statistics for the wrong day.

#### Changed
- **Auto-update now installs via the Windows installer instead of swapping the exe.** The update check downloads the release's `Setup.exe` (never the portable exe again) into `%APPDATA%\SSHWinManager\updates` and remembers it in `pending_update.json`. If the update is armed, the *next* program start hands over to a helper script that waits for the app to exit, runs the installer, and starts the app again afterwards — whether the installer completed or was cancelled. This guarantees the update is actually applied and keeps the installed copy's registry entries, shortcuts and uninstall information in sync.
- Releases now ship a `sha256sums.txt` asset, so the SHA-256 verification the updater has always attempted actually runs — a downloaded installer whose hash does not match is discarded instead of installed.
- The update dialog now offers "Install update at next program start" (a checkbox that can be toggled at any time) and "Restart and install now". A running update check also reports an installer that was already downloaded earlier, so a declined update can be armed later without downloading again — including when the app is offline and the GitHub check fails.

#### Fixed
- **Auto-update silently did nothing; the old version kept starting.** The settings screens called `install_on_exit()` immediately after the download finished, not on exit: the generated batch script waited 3 seconds and then tried to `del` the *running* executable, which Windows refuses. The subsequent `move` failed too, so the old exe was simply restarted. Every step was unchecked and its output discarded, so nothing was logged or shown. On top of that, an installed copy usually lives in a directory the user may not write to at all, and the path validation used to reject perfectly normal paths (anything containing `(`, `)` or `~`, e.g. `C:\Program Files (x86)\…`) without any user-visible error. The whole exe-swap mechanism is gone — see above.
- The update check picked the portable `NeoSSHWinManager.exe` release asset, so even a successful swap left an installed copy registered under the old version. It now looks for the `Setup` asset and falls back to the release page in the browser if a release does not ship one.

</details>

---

## [1.5.3] — 2026-07-31

### What changes for you

- Fixed a crash on startup when the app's data folder had broken permissions.
- Activating a Pro licence works again (it always failed with a network error).

<details>
<summary>Technical details</summary>

#### Fixed
- **Startup crash on broken/orphaned ACLs:** `_set_secure_permissions()` in `src/database.py` only treated the DACL *write* step as best-effort; the *read* step right before it (`GetFileSecurity`) was unguarded and crashed the whole app with `pywintypes.error: Access is denied` whenever the data directory had a broken ACL that `permission_repair.py` couldn't fully resolve (ownership repair alone doesn't fix a broken DACL). Now degrades to a logged warning instead, matching the existing best-effort handling of the write step.
- **Pro activation always failed with a network error:** `VALIDATION_ENDPOINT` pointed at the apex domain (`neosshwinmanager.org`), which 301-redirects to `www.neosshwinmanager.org`. Python's `urllib` never replays a POST body across that redirect (it either downgrades to a bodyless GET, or refuses outright on 307/308), so every activation attempt failed before reaching the validation endpoint. Now points directly at `https://www.neosshwinmanager.org/neo_pro_validate.php`, no redirect involved.

</details>

---

## [1.5.2] — 2026-07-27

### What changes for you

- **Windows installer.** A regular `Setup.exe` with desktop shortcut, "start with Windows", and your choice of language and light or dark theme before the first start.
- **FTP and FTPS.** Connections can use FTP or FTPS instead of SFTP; the file browser handles all three.
- **The command-line tool is back** as an optional part of the installation.
- **Fixed:** files written through a mounted drive could end up as empty zeros; new files and folders on a drive only appeared after a manual refresh; command-line access to saved connections never worked; the integrated terminal froze the window while connecting.

<details>
<summary>Technical details</summary>

#### Added
- **Windows installer** (`installer/NeoSSHWinManager.iss`, built with Inno Setup 6): a proper `Setup.exe` alongside the existing standalone executables, with a setup wizard offering desktop shortcut and "start with Windows" tasks, an optional CLI component (`NeoSSHWinManager-cli.exe` can be excluded via a Compact install), and an app-preferences page to pre-select the application's language and dark/light theme before first launch. The installer's own UI is available in English, German, Spanish, Russian and Dutch. Preferences chosen in the wizard are written to `install_prefs.json` and applied by `AuthManager.register()` when the first local user account is created, instead of the hardcoded `en`/`dark` defaults.
- **CLI companion executable restored:** `NeoSSHWinManager-cli.exe` (console subsystem, `cli_main.py`) is back in the build (`NeoSSHWinManager-cli.spec`, `build_dual.ps1`) after being dropped from distribution in 1.5.1. Lets a saved connection with CLI access enabled be reached non-interactively via `NeoSSHWinManager-cli.exe --connect-cli <access_key> [--exec "command"]` while the main GUI is running and logged in. The GUI's own build stays a standalone onefile executable, unaffected.
- **FTP and FTPS support:** Connections now carry a protocol (SFTP / FTPS / FTP). The file browser speaks all three — the new `src/ftp_client.py` implements FTP over `ftplib` with explicit TLS (AUTH TLS, port 21), implicit TLS (port 990) and plain unencrypted FTP, MLSD listings with a LIST fallback for older servers, passive/active mode, progress-reporting up- and downloads and automatic re-login after an idle timeout.
- Add/Edit form gained a protocol selector plus FTP options (implicit TLS, passive mode, certificate verification); the port follows the protocol default (22 / 21 / 990) unless a custom port was entered, and SSH-only fields (key file, drive letter, CLI access, PuTTY key) are hidden for FTP connections.
- Plain-FTP connections can be handed to the on-board Windows Explorer FTP client from the card context menu (the password stays out of the URL — Explorer asks for it).

#### Changed
- FTP/FTPS connections cannot be mounted as a drive and have no SSH terminal: their card shows a protocol badge and opens the file browser, and mount/terminal/system-info actions report that they are unavailable instead of failing later.
- Database migrations now run each `ALTER TABLE` independently, so one column that SQLite refuses (e.g. adding a `UNIQUE` column to an old table) no longer silently skips every migration after it.

#### Fixed
- **SSHFS write corruption:** Files could end up as pure NUL bytes after writing/overwriting through a mounted drive. Caused by `FileInfoTimeout=-1`, which turns on WinFsp's write-back file *data* caching; a hard-killed `sshfs.exe` (e.g. on unmount) could drop not-yet-flushed pages and leave the server-side zero-fill in place. Mounts now use a finite `FileInfoTimeout`, synchronous SFTP writes (`sshfs_sync`) and disabled read-ahead (`no_readahead`) instead.
- **New folders/files invisible until refresh:** `sshfs.exe` carries its own directory-entry cache (`dir_cache`/`dcache_dir_timeout`, default 20s) entirely separate from — and underneath — the WinFsp-side cache timeouts this app already sets, so the existing "disable directory cache" setting never fully applied. Mounts now also tune the sshfs-side cache (fully disabled when that setting is on, tightened to match otherwise).
- **"New Folder"/new file silently duplicated 4x in Explorer:** on a mounted drive, creating an item in Windows Explorer could appear to fail (no rename prompt) and then show up to 4 times after a manual refresh. Root cause is an upstream WinFsp/Windows security-token mismatch (`TokenUser` vs `TokenOwner`) that only affects the built-in Administrator account when UAC Admin Approval Mode is disabled for it (Windows' default for that account) — not fixable from the app's mount options. Documented for anyone else hitting it: enable "User Account Control: Admin Approval Mode for the Built-in Administrator account" (`secpol.msc` or `FilterAdministratorToken=1`) and log back in.
- **Startup crash after fixing the account-token issue above:** files created earlier under the affected account end up owned by the `BUILTIN\Administrators` group instead of the user; once that account's token no longer carries the group, the app's own permission-hardening (`SetFileSecurity`) started failing with access denied and crashing startup. That call is now best-effort (logs a warning instead of crashing), and the app now detects this exact ownership mismatch on its own at startup and offers a one-time, UAC-elevated automatic repair (`src/permission_repair.py`) — so anyone hitting this after an update or reinstall gets a guided fix instead of a crash.
- **CLI access key could never match, for any connection:** `get_by_cli_key()` re-encrypted the incoming key with a fresh random AES-GCM IV and compared the result against the stored ciphertext — which uses a different random IV from when the key was originally saved, so the comparison could never succeed even for the correct key. Lookup now uses a deterministic `cli_access_key_hash` (SHA-256 of the plaintext key) instead; existing connections get this hash backfilled automatically on next login.
- **CLI SSH connections always rejected:** `launch_ssh_in_current_terminal()` (used by `--connect-cli`) set a `RejectPolicy` host-key policy but never actually loaded `known_hosts` into paramiko first, so every connection was rejected as "unknown host" regardless of what was already trusted on disk. Now loads the same `known_hosts` file the rest of the app uses before checking the policy.
- **Embedded terminal froze the whole window while connecting:** opening an SSH session in the integrated xterm.js terminal (`terminal_client` setting = "xterm") called `TerminalBridgeServer.create_session_token()` — which runs a blocking `paramiko.SSHClient.connect()` — directly on the Qt main thread. A slow or unresponsive host could freeze the entire UI for the length of paramiko's auth timeout (30s by default) on top of the connect timeout. Connection setup now runs in a background `TerminalConnectWorker` (`src/ui/worker.py`), matching the existing `MountWorker`/`UnmountWorker` pattern; the tab is only created once the SSH session is actually up.

#### Security
- CLI access over `--connect-cli` now also works for password-authenticated connections: the local IPC response includes the password (previously withheld per an earlier finding). The pipe was already restricted to the current user's SID (`_make_pipe_security_attributes`), the 64-byte access key itself is a strong bearer secret, and requests are already rate-limited per PID — sending the password over this already-restricted channel was the missing piece for a CLI feature whose whole purpose is unattended access to saved connections, not an added exposure.

</details>

---

## [1.5.1] — 2026-07-04

### What changes for you

- **Integrated terminal.** SSH sessions can run inside the app, several per connection, in tabs.
- **File browser** for mounted connections: browse, upload, download, rename, delete.
- **Connection templates**, and a warning when two connections would get the same name.
- A right-click menu on connection cards, a logout dialog that asks whether to keep drives mounted, and a check at startup for WinFsp and SSHFS-Win.
- Security hardening for passwords, session tokens and user management.

<details>
<summary>Technical details</summary>

#### Added
- **Integrated in-app terminal:** New `xterm.js`-based SSH terminal embedded directly in the app (via `QWebEngineView`/`QWebChannel`, bridged to a local WebSocket server), selectable in Settings alongside the existing external SSH/PuTTY launchers. Supports multiple concurrent sessions per connection with a tab bar, background persistence when switching panels, and a reconnect button after disconnect.
- **Native SFTP browser:** New file-browser window (`src/ui/sftp_browser.py`) reachable from the connection card once a host is mounted — directory navigation, upload/download with progress, rename, delete and new-folder, all run off the UI thread via dedicated worker threads.
- **Pro license system:** Machine-fingerprint based activation (`src/pro_manager.py`) with an offline, HMAC-verified license check and a new "Pro License" section in Settings. The free tier is capped at 3 concurrent integrated-terminal sessions; exceeding it surfaces an upgrade prompt.
- **Connection templates & duplicate-name detection:** Add/Edit dialog gained a template dropdown (save/apply/delete) and now blocks duplicate connection/template names, auto-suggesting a unique alternative.
- **Connection card context menu:** Right-click menu for mount/unmount, open in Explorer, open SFTP browser, and connect via OpenSSH/PuTTY/integrated terminal.
- **Logout confirmation dialog:** Choose between staying logged in, quitting while keeping drives mounted, or quitting and unmounting everything.
- **Startup prerequisite check:** Blocks launch with download links if WinFsp and/or SSHFS-Win are not installed.
- **Settings:** New terminal-backend selector (SSH/PuTTY/integrated xterm) and a toggle to disable SSHFS attribute/directory caching for hosts where stale cache data is an issue.
- New GitHub Actions release-build workflow and a nightly version/push helper script for the release process.

#### Changed
- The connection card's SSH button now opens the integrated terminal when that backend is selected in Settings, falling back to the external client otherwise; "open mounted path" now opens the new SFTP browser instead of the system file explorer directly.
- Title bar redesigned with a unified look matching the selected Dark/Light theme; accent color updated app-wide (`#00b4d8` → `#0077b6`).
- SSHFS mounts now set explicit WinFsp attribute/directory/volume-info cache timeouts (tightened further when caching is disabled), and unmounting escalates to force-killing a stuck `sshfs.exe` process after a 10s grace period.
- Password-based `SSH_ASKPASS` hardening (one-time IPC token instead of plaintext env var) now applies starting at security level 1 instead of requiring level 2, for both the native SSH launcher and PuTTY.
- System tray "Quit" now routes through the same mount-cleanup/logout confirmation flow as the main window instead of calling `QApplication.quit()` directly.
- Frameless window resize-cursor handling now works correctly when the mouse is over child widgets, not just the window frame itself.
- Build: CLI companion executable dropped from `build_dual.ps1` (GUI-only distribution going forward); PyInstaller build now strips symbols and excludes unused stdlib modules (tkinter, unittest, pytest, etc.) to reduce executable size.

#### Security
- `get_user_by_username` no longer selects sensitive columns (password hash/salt, encrypted key) it doesn't need, reducing accidental exposure of credential material in memory.
- Admin-only account operations (password reset, delete user, list users) now enforce authorization at the `auth_manager` layer instead of relying solely on UI-level gating.
- Login lockout timers switched from monotonic to wall-clock time so a lockout can no longer be bypassed by restarting the app.
- The updater validates executable/update file paths before embedding them in its self-replace script, and now verifies a SHA-256 checksum of the downloaded update before applying it (falls back to a warning if the release provides no checksum).
- Telemetry action parameters are now URL-encoded before being sent, closing a parameter-injection edge case in the query string.
- Terminal and SFTP sessions use single-use, expiring session tokens, wipe passwords from memory immediately after use, and bind the local bridge server to loopback only; both features share the same TOFU host-key verification and confirmation dialog used elsewhere in the app.
- The Pro license validation secret (`neo_pro_validate.php`) is excluded from the repository.

#### Fixed
- Second app launch now correctly restores/focuses the main window even when it was hidden to the system tray, instead of doing nothing.

</details>

---

## [1.5.0] — 2026-05-11

### What changes for you

- **Groups and templates** for connections, a group filter, and mounting or unmounting several connections at once.
- A profile page where you change your own password.
- A manual update check with download progress.
- Optional anonymous usage statistics, asked for once and switchable in the settings.
- A redesigned main window and settings, and consistent themed dialogs.

<details>
<summary>Technical details</summary>

#### Added
- Connection groups/tags and reusable templates across the data model, database migration, add/edit flows and translations
- Bulk mount/dismount actions and a group filter in the main connection header
- Dedicated profile panel for end users to review their account and change their password
- Manual GitHub update checks with download progress and an install-on-exit flow
- Telemetry opt-in prompt, persisted telemetry settings and asynchronous telemetry submission

#### Changed
- Reworked the main window, settings screen and right-panel forms for the 1.5.0 release layout
- Connection cards now show group pills and compact host details with the drive letter in the subtitle
- Add/Edit connection flows now support templates explicitly and surface group metadata in the UI
- Replaced many native message boxes with a themed custom dialog for warnings, confirmations and success messages
- Pinned core Python dependency versions for the 1.5.0 release environment
- Updated visible application version strings in the main window, about dialog and single-instance mutex
- Reduced debug logging of sensitive command-line arguments in the PuTTY launcher
- Hardened in-memory handling of temporary password tokens used by SSH ASKPASS

#### Security
- Hardened SSH_ASKPASS password exchange by replacing plaintext environment transfer with one-time IPC tokens
- Relaxed first-contact host-key handling to OpenSSH `accept-new` for SSH and sysinfo flows while keeping changed-host failures
- Increased minimum password length from 6 to 8 characters in registration and user-management flows
- Restricted crash report file permissions so stack traces are no longer world-readable
- Masked PuTTY password arguments in debug logs to prevent credential leakage

#### Fixed
- Added password fallback when a stored SSH key fails but a password is still available for the same connection
- Unified destructive confirmation prompts and dirty-form handling through the styled dialog layer
- Corrected multiple German translation strings and save-label spellings used in the 1.5.0 UI

</details>

---

## [1.4.0] — 2026-05-09

### What changes for you

- **Important security update.** Server addresses, user names and paths are now stored encrypted, logins are protected against password guessing, and passwords never appear in the process list. Anyone still on 1.3.0 or earlier should update: those versions are open to man-in-the-middle attacks on SSH connections.
- PuTTY key (`.ppk`) support, and system info with either a key or a stored password.
- A redesigned About window and a countdown after too many failed logins.
- **Fixed:** all drives disconnecting at once, a crash when unmounting, dark-mode message boxes.

<details>
<summary>Technical details</summary>

#### Security
- **Comprehensive Security Audit:** Hardened credential storage, session handling, encryption routines and key derivation across `auth_manager`, `crypto`, `database`, `ssh_launcher` and `sshfs_controller`
- **CWE-312 · Connection Metadata Encryption:** Host, username, connection name and remote path are now encrypted with AES-256-GCM (using the per-user `enc_key`) before being stored in the database. Existing entries are migrated automatically on first login. Plaintext columns are zeroed out after migration — the SQLite file no longer exposes server addresses or usernames at rest.
- **CWE-732 · Windows ACL hardened:** `win32security` is now a hard module-level import (was: optional with silent fallback). A missing `pywin32` installation now raises an explicit `ImportError` on startup rather than leaving the database file world-readable. 5 new unit tests verify ACL correctness.
- **CWE-307 · Brute-Force Protection:** Login attempts are now rate-limited per username. After 5 consecutive failures the account is locked for 30 seconds; each subsequent block escalates (10 attempts → 10 min, 5 → 1 h, and further). The counter resets on successful login.
- **CWE-362 · Session Race Condition fixed:** `Session._current_user` is now protected by a `threading.RLock`. The `enc_key` update after a password change is performed atomically via `Session.update_enc_key()` — concurrent access can no longer observe a partially updated session object.
- **CWE-591 · Memory-Lock failures now visible:** `mlock_memory()` / `munlock_memory()` previously returned `False` silently on failure. Both functions now emit a `WARNING` log entry explaining that secrets may be swapped to disk.
- **CWE-214 · CLI Key via stdin:** `--connect-cli -` now reads the access key from stdin instead of the command line, preventing exposure in process listings and shell history. The argument form still works for backwards compatibility.
- **CWE-78 · Shell Injection Prevention:** Removed unsafe shell interpolation in `ssh_launcher`; added `_is_safe_label()` validation in `sshfs_controller` to block injection via mount labels. SSH terminal now launched via `cmd.exe` + `CREATE_NEW_CONSOLE` instead of `shell=True`.
- **CLI Keys Migration:** Plaintext CLI-access-keys are automatically encrypted on first login after the update — closes the legacy plaintext storage path.
- **SSH_ASKPASS for Password Auth:** Password-based SSH connections pass the password via the `SSH_ASKPASS` environment mechanism — the password is never exposed in the process list.
- **Connection Name Validation:** Connection names are validated on save; names containing shell metacharacters are rejected before database insertion.
- **MITM Fix (v1.3.1 omission corrected):** The change from `StrictHostKeyChecking=no` to `StrictHostKeyChecking=yes` in `ssh_launcher.py` was applied in v1.3.1 but not documented. Any installation running v1.3.0 or earlier is vulnerable to trivial MITM attacks on SSH connections — upgrade immediately.

#### Features
- **PuTTY PPK Integration:** Auto-detection and configurable PPK key path for PuTTY-based connections
- **Native SSH Terminal Improvements:** Overhauled terminal launch logic in `main_window` for both PuTTY and native OpenSSH
- **SysInfo available with key or password:** System information is now retrieved whenever an SSH key or stored password is configured — the security level setting no longer gates sysinfo access. Password auth uses `SSH_ASKPASS_REQUIRE=force` for non-interactive, secure credential passing.
- **SysInfo Auth Overlay:** When neither key nor password is configured, a 🔑 overlay with a clear explanation is shown instead of a generic error.
- **Login Lockout Countdown:** After a tier-boundary lockout, the login form shows a live countdown (1 s tick) with human-readable time remaining. Input fields and the submit button are disabled for the full lockout duration.
- **Login Button gated on input:** The Sign-in button is disabled until both username (≥ 1 char) and password (≥ 1 char) fields are filled, preventing the misleading "fill all fields" error when submitting wrong credentials.
- **About Dialog Redesign:** Card layout with grouped clickable link buttons for project, documentation, GitHub and author links
- **Sidebar About Button:** Persistent About button added to the sidebar (always visible between Debug and Logout)

#### Fixed
- **SSHFS Mass Disconnect Bug:** Fixed a race condition in `sshfs_controller` that caused all mounted drives to disconnect simultaneously
- **Drive Unmount Crash:** Prevented a crash when a drive was unmounted while the UI still held a reference to it (#1)
- **QMessageBox Dark Mode:** Corrected background color of message boxes in dark mode (#3)
- **F2 Crash on Non-Standard Widgets:** Prevented crash when pressing F2 on widgets that don't support the debug inspector (#4)
- **Form Scroll Behavior:** Fixed scrolling in Add/Edit connection dialog on smaller screens
- **Copy Button in Error Popup:** Icon in the error popup copy button was misaligned due to incorrect CSS object name — fixed to use icon-only button style
- **PuTTY Error Messages:** PuTTY terminal error messages (password login disabled, password missing) are now fully translated and available in English and German
- **Crash Report Path:** Crash reports are now written to `%APPDATA%\SSHWinManager\crash_report.txt` instead of the working directory
- **Worker Thread Error Propagation:** Mount and unmount worker threads now catch exceptions and emit a `MountResult` error instead of crashing silently

#### Changed
- **Add/Edit Dialog:** Live validation and allowed-character hint for connection name field
- **Theme:** Extended styling for new UI components; corrected dark mode inconsistencies; THEME_COLORS dict extracted for native Qt popup palette sync
- **Translations (EN/DE):** Added i18n keys for brute-force lockout countdown, sysinfo auth-missing state, PuTTY errors, About dialog and new overlay states
- **Removed:** Legacy build spec files (`NeoSSHWinManager-cli.spec`, `NeoSSHWinManager.spec`)

</details>

---

## [1.3.1] — Earlier

(Earlier releases documented separately if needed)
