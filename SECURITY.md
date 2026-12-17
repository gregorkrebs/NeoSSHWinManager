# Security Policy

## Supported Versions

Security fixes are provided for the latest release only. Please update to the
newest version before reporting a problem.

| Version          | Supported |
| ---------------- | --------- |
| 1.8.x            | Yes       |
| 1.7.x and older  | No        |

## Reporting a Vulnerability

Please do not report security vulnerabilities through public GitHub issues,
discussions or pull requests.

Instead, report them privately via GitHub:
[Report a vulnerability](https://github.com/gregorkrebs/NeoSSHWinManager/security/advisories/new)

Please include as much of the following as you can:

- the affected version and Windows version
- a description of the problem and its possible impact
- steps to reproduce it, or a proof of concept
- any suggested fix or mitigation

Never include real passwords, private keys or other credentials in a report.

## What to Expect

- You will receive an acknowledgement of your report as soon as possible.
- The report will be investigated and you will be kept informed about the progress.
- Once the issue is confirmed, a fix will be prepared and published in a new release.
- You will be credited in the release notes, unless you prefer to stay anonymous.

Please give us a reasonable amount of time to fix the issue before disclosing it publicly.

## Past Security Fixes

Details for each version are in the [changelog](CHANGELOG.md).

- **Next release** (in the `[Unreleased]` section of the changelog)
  - `.pyc` and `.pyo` files from a server ran in the Python launcher without a
    warning, and so did other types that Windows opens with an interpreter.
  - Opening the terminal of a host without a session showed the shell of the host
    opened before, so commands typed for one server ran on another.
  - Run with administrator rights, "Restart Explorer" could end the Explorer of
    other users signed in to the PC.
- **1.8.1**
  - A file or folder name on a Windows SSH server could run PowerShell commands
    when the file browser packed, extracted, duplicated, downloaded as an archive
    or checksummed it (a typographic apostrophe ended the quoting).
  - "Terminal here" typed a folder name from the server into the shell, so control
    characters in it could run a command.
  - A file name on an FTP server could make deleting, renaming or uploading act on
    another folder.
  - A `known_hosts` file with `@cert-authority` or `@revoked` lines turned off the
    check for changed host keys, and keys marked `@revoked` were accepted. A known
    server that presented a key of another type got the question for a new server.
  - Text from servers and import files could contain markup that made Windows
    contact another computer and send the user's login there; so could the server
    address of an imported FileZilla site in "Open in Windows Explorer".
  - Key paths and user names from an import file could add options to ssh or sshfs.
  - Files from a server that Windows runs (`.js`, `.bat`, ...) were opened without a
    warning, and a `.bat` program could be made to run commands from a file name.
  - The F2 debug key showed passwords in the status bar and the log outside debug
    mode.
  - The startup permission repair, run as administrator, followed junctions out of
    the data folder.
  - Other Windows accounts on the same PC could read and change the files on the
    server through a mounted drive.
  - A file or folder name could run commands on servers whose login shell is fish.
  - Files uploaded as a folder archive by root were writable for every account on
    the server, and the temporary archive of "Download as archive" was readable for
    them.
  - Documents opened from a server under a name that ends in a dot or a space were
    not marked as coming from the internet.
  - A changed key of a server stored in `known_hosts` under a wildcard (`*.example.com`)
    got the question for a new server instead of being refused.
  - Setting permissions on a folder and everything inside it followed links out of
    the folder, and the properties of the open folder set `000`, those of a link `777`
    on its target.
  - An outdated WinFsp with known security holes (CVE-2026-3006, CVE-2026-7162) went
    unnoticed; the app now says so.
- **1.8.0**
  - For accounts set up with an older version, the stored SSH passwords could be
    read from a copy of the database file without knowing the app password.
  - Mounting did not check the server's key against `known_hosts`, and the system
    information, mounting and the SSH console accepted the key of a new server
    without asking. A changed key is now refused.
  - A manipulated server could name files so that a download landed outside the
    chosen folder.
  - Updates are installed only after the checksum of the release has been verified.
  - The IPC pipe could fall back to default permissions; it now accepts only
    processes of the same Windows account.
  - Files created on a mounted drive were writable for everyone on the server.
- **1.6.0**
  - The file browser showed the fingerprint of a separately fetched key instead of
    the key the server actually presented.
  - The startup permission repair could hand the data folder to another administrator.
- **1.4.0**
  - Server addresses, user names and paths are stored encrypted.
  - Logins are protected against password guessing.
  - Connections through OpenSSH (`ssh.exe`) no longer expose the password
    in the process list, and the CLI access key can be passed via stdin. This does
    not cover PuTTY and plink, which still receive a stored password on the command
    line when the app uses them for a password login.
  - Unsafe shell interpolation was removed.
- **1.3.1**
  - SSH connections no longer use `StrictHostKeyChecking=no`. Versions 1.3.0 and
    earlier are open to man-in-the-middle attacks.

## If You Used an Older Version

- Update to the latest release.
- Backups or copies of the database (`%APPDATA%\SSHWinManager\data.db`) made
  before 1.8.0 keep the old weakness. Delete copies you no longer need. If a copy
  may have been in someone else's hands, change the SSH passwords stored in it.
