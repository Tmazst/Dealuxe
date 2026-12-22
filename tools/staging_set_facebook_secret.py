"""Privately set the Meta App Secret in the isolated staging environment.

Run this interactively as root on the staging VPS. The secret is read without
echoing, is never accepted as a command-line argument, and the environment file
is replaced atomically while preserving its ownership and permissions.
"""

from __future__ import annotations

import getpass
import os
from pathlib import Path
import tempfile


ENV_PATH = Path("/srv/umshova-staging/current/.env")
KEY = "FACEBOOK_APP_SECRET"


def main() -> int:
    if os.geteuid() != 0:
        raise SystemExit("Run this helper as root.")
    if not ENV_PATH.is_file():
        raise SystemExit(f"Environment file not found: {ENV_PATH}")

    secret = getpass.getpass("Meta App Secret (input hidden): ").strip()
    if not secret:
        raise SystemExit("No secret entered; environment was not changed.")
    if "\n" in secret or "\r" in secret:
        raise SystemExit("Secret must be a single line.")

    original = ENV_PATH.stat()
    lines = [
        line
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines()
        if not line.startswith(f"{KEY}=")
    ]
    lines.append(f"{KEY}={secret}")
    content = "\n".join(lines) + "\n"

    temp_name = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=ENV_PATH.parent,
            prefix=".env.",
            delete=False,
        ) as handle:
            temp_name = handle.name
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chown(temp_name, original.st_uid, original.st_gid)
        os.chmod(temp_name, original.st_mode & 0o777)
        os.replace(temp_name, ENV_PATH)
    finally:
        secret = ""
        if temp_name and os.path.exists(temp_name):
            os.unlink(temp_name)

    print("Meta App Secret stored. The staging service still needs a restart.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
