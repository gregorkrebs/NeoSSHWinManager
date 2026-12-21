"""
scripts/update_policy.py – Create the signing key and sign update-policy.json.

    python scripts/update_policy.py keygen --out <folder outside the repository>
    python scripts/update_policy.py sign --key <private key> --in <policy.json> [--out update-policy.json]
    python scripts/update_policy.py show [update-policy.json]

`sign` reads the bare policy (schema, serial, issued, expires, rules), checks it
with the same rules as the app, refuses a serial that is not higher than the
one in the current update-policy.json, and writes the signed file. `show`
verifies a signed file with the keys built into the app and prints which
versions get which notice. See docs/update-policy.md.

The private key never belongs in the repository. Keep it offline, apart from
the GitHub account: whoever holds it can show a text to every user.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import update_policy as up  # noqa: E402

DEFAULT_OUT = ROOT / "update-policy.json"


def _keygen(args) -> int:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    folder = pathlib.Path(args.out).resolve()
    if ROOT in folder.parents or folder == ROOT:
        print("Refusing to write the private key into the repository.", file=sys.stderr)
        return 2
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"update-policy-{args.key_id}.pem"
    if target.exists():
        print(f"{target} exists already.", file=sys.stderr)
        return 2

    key = Ed25519PrivateKey.generate()
    encryption = (serialization.BestAvailableEncryption(args.passphrase.encode("utf-8"))
                  if args.passphrase else serialization.NoEncryption())
    target.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                         serialization.PrivateFormat.PKCS8, encryption))
    public = key.public_key().public_bytes(serialization.Encoding.Raw,
                                           serialization.PublicFormat.Raw)
    print(f"Private key: {target}")
    print("Add to PUBLIC_KEYS in src/update_policy.py:")
    print(f'    "{args.key_id}": "{base64.b64encode(public).decode()}",')
    return 0


def _load_private_key(path: str, passphrase: str | None):
    from cryptography.hazmat.primitives import serialization
    return serialization.load_pem_private_key(
        pathlib.Path(path).read_bytes(),
        password=passphrase.encode("utf-8") if passphrase else None,
    )


def _current_serial(path: pathlib.Path) -> int:
    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
        return int(envelope["policy"]["serial"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def _sign(args) -> int:
    from cryptography.hazmat.primitives import serialization

    policy = json.loads(pathlib.Path(args.input).read_text(encoding="utf-8"))
    try:
        up.validate_policy(policy, dt.date.today())
    except up.PolicyError as e:
        print(f"Policy not valid: {e}", file=sys.stderr)
        return 1

    out = pathlib.Path(args.out)
    previous = _current_serial(out)
    if policy["serial"] <= previous:
        print(f"serial must be higher than {previous} (the current {out.name}).", file=sys.stderr)
        return 1

    key = _load_private_key(args.key, args.passphrase)
    public = base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    if up.PUBLIC_KEYS.get(args.key_id) != public:
        print(f"Key {args.key_id!r} is not the one built into src/update_policy.py.", file=sys.stderr)
        return 1

    envelope = {
        "policy": policy,
        "key_id": args.key_id,
        "signature": base64.b64encode(key.sign(up.canonical_bytes(policy))).decode(),
    }
    raw = (json.dumps(envelope, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    up.parse_signed(raw, dt.date.today())          # the app must accept it
    out.write_bytes(raw)
    print(f"Signed {out} (serial {policy['serial']}, expires {policy['expires']}).")
    return 0


def _show(args) -> int:
    path = pathlib.Path(args.file)
    try:
        policy = up.parse_signed(path.read_bytes(), dt.date.today())
    except up.PolicyError as e:
        print(f"Not accepted by the app: {e}", file=sys.stderr)
        return 1
    print(f"Valid. serial {policy['serial']}, issued {policy['issued']}, expires {policy['expires']}")
    if not policy["rules"]:
        print("No rules: no version gets a notice.")
    for rule in policy["rules"]:
        span = f"{rule.get('from', 'any')} to {rule['to']}"
        print(f"- {rule['level']}: {span}, languages: {', '.join(sorted(rule.get('message', {}))) or 'none'}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("keygen", help="create a new signing key")
    p.add_argument("--out", required=True, help="folder outside the repository")
    p.add_argument("--key-id", default=dt.date.today().strftime("%Y-%m"))
    p.add_argument("--passphrase", help="encrypt the private key with this passphrase")
    p.set_defaults(func=_keygen)

    p = sub.add_parser("sign", help="sign a policy")
    p.add_argument("--key", required=True, help="private key (PEM)")
    p.add_argument("--key-id", default=next(iter(up.PUBLIC_KEYS)))
    p.add_argument("--passphrase")
    p.add_argument("--in", dest="input", required=True, help="the bare policy as JSON")
    p.add_argument("--out", default=str(DEFAULT_OUT))
    p.set_defaults(func=_sign)

    p = sub.add_parser("show", help="verify a signed file and list its rules")
    p.add_argument("file", nargs="?", default=str(DEFAULT_OUT))
    p.set_defaults(func=_show)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
