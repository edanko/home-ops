#!/usr/bin/env python3
"""Create WireGuard keypairs for the hub<->edge overlay, idempotently.

Usage: wireguard_keys.py <dir> <name> [<name> ...]

Each name gets <name>.key (0600) and <name>.pub. Existing pairs are left alone,
so this can run on every play without rotating keys. The output is only the
names it created, which the Ansible task uses for changed_when.
"""

import base64
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__, file=sys.stderr)
        return 2
    directory = Path(sys.argv[1])
    directory.mkdir(parents=True, exist_ok=True)
    for name in sys.argv[2:]:
        key = directory / f"{name}.key"
        pub = directory / f"{name}.pub"
        if key.exists() and pub.exists():
            continue
        private = X25519PrivateKey.generate()
        key.write_text(
            b64(
                private.private_bytes(
                    serialization.Encoding.Raw,
                    serialization.PrivateFormat.Raw,
                    serialization.NoEncryption(),
                )
            )
            + "\n"
        )
        key.chmod(0o600)
        pub.write_text(
            b64(
                private.public_key().public_bytes(
                    serialization.Encoding.Raw, serialization.PublicFormat.Raw
                )
            )
            + "\n"
        )
        print(name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
