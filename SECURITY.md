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
