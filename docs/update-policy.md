# Update policy: notices for outdated versions

`update-policy.json` in the root of `main` tells installed copies that their version is no longer supported or has a known security problem. The app reads it each time it checks for updates (at every start and with "Check for updates") from

    https://raw.githubusercontent.com/gregorkrebs/NeoSSHWinManager/main/update-policy.json

and, if a rule covers the running version, shows

| Level | In the main window | At the start |
|---|---|---|
| `unsupported` | amber banner with "Update now"; can be hidden for the session | the text in the update window |
| `insecure` | red banner with "Update now"; cannot be hidden | the text in the update window; without one, a question with "Open download page" and "Continue anyway" |

The app never stops working because of the file. Versions before the one that brought this feature do not read it; for them only the release text helps (their update window shows the body of the latest GitHub release).

## Limits the app enforces

- **Signature:** Ed25519 over the policy, with a key from `PUBLIC_KEYS` in `src/update_policy.py`. Anything else is ignored.
- **Serial:** must not be lower than the highest one this PC has accepted, so an old, genuine file cannot be played back. Every new file needs a higher serial.
- **Expiry:** `expires` is required, at most 400 days after `issued`. An expired file is ignored, so the notices stop by themselves if nobody signs a new file.
- **Content:** plain text only, at most 500 characters per language, no control characters, at most 20 rules, no links and no other fields. The "Update now" button always uses the app's own update check; the download page is fixed in the code.
- **Failure:** without network or with a broken file, the last accepted file is used; without one there is no notice.
- **Opt-out for administrators:** `DisableUpdateNotices` = 1 (DWORD) under `HKLM` or `HKCU\Software\Policies\NeoSSHWinManager`.

## Format

The bare policy, as you write it:

```json
{
  "schema": 1,
  "serial": 2,
  "issued": "2027-03-01",
  "expires": "2027-09-30",
  "rules": [
    {
      "level": "insecure",
      "from": "1.10.0",
      "to": "1.10.2",
      "message": {
        "en": "1.10.0 to 1.10.2 can run commands from a manipulated server. Please update.",
        "de": "1.10.0 bis 1.10.2 können Befehle eines manipulierten Servers ausführen. Bitte aktualisieren."
      }
    },
    {
      "level": "unsupported",
      "to": "1.9.9"
    }
  ]
}
```

- `from` (optional) and `to` are versions; both ends are included. Without `from` the rule covers every older version.
- If several rules cover a version, the most urgent one wins (`insecure` over `unsupported`).
- `message` is optional. The app picks the user's language, then its base language (`pt` for `pt-br`), then `en`; without any it shows its own general text.
- `rules: []` clears all notices.

## Signing a new file

The private key lies outside the repository (created on 21.12.2026 as `update-policy-2026-12.pem`). Keep it offline and apart from the GitHub account: whoever holds it can show a text to every user. It is not encrypted; to encrypt it, create a new key with `--passphrase` and add its public key.

```
python scripts/update_policy.py sign --key <path>\update-policy-2026-12.pem --in policy.json
python scripts/update_policy.py show
```

`sign` checks the policy with the app's own rules, refuses a serial that is not higher than the one in the current `update-policy.json`, signs and verifies the result. Commit `update-policy.json` to `main`; installed copies see it at their next update check (raw.githubusercontent.com caches for about five minutes).

`tests/test_update_policy.py` checks that the committed file is signed with the built-in key. It does not check expiry: put a reminder in the calendar before `expires`, and sign a new file (same rules, higher serial, new dates) in time.

## A new key

1. `python scripts/update_policy.py keygen --out <folder outside the repository> --key-id 2027-06`
2. Add the printed line to `PUBLIC_KEYS` and release a version with it.
3. Once most installations run that version, sign with the new key (`--key-id 2027-06`) and remove the old key in a later release.

If the key is lost or stolen, remove it from `PUBLIC_KEYS` in the next release. Until then, an attacker with the key could show a text (not a link, not a download) to users of the releases that trust it.
