"""Create a credential-safe, consistent backup of the staging MySQL database."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from dotenv import dotenv_values
from sqlalchemy.engine import make_url


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", required=True, type=Path)
    parser.add_argument("--confirm-database", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    values = dotenv_values(args.env_file.expanduser().resolve())
    url = make_url(str(values.get("DEALUXE_DATABASE_URI") or ""))
    if url.get_backend_name() != "mysql" or url.database != args.confirm_database:
        raise RuntimeError("The configured MySQL database does not match confirmation")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists():
        raise FileExistsError("Refusing to overwrite an existing backup")

    config_text = "\n".join([
        "[client]",
        f"host={url.host or '127.0.0.1'}",
        f"port={url.port or 3306}",
        f"user={url.username or ''}",
        f"password={url.password or ''}",
        "protocol=tcp",
        "",
    ])
    temporary_name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", prefix="umshova-mysql-",
            suffix=".cnf", delete=False,
        ) as config_file:
            temporary_name = config_file.name
            config_file.write(config_text)
        os.chmod(temporary_name, 0o600)
        command = [
            "mysqldump", f"--defaults-extra-file={temporary_name}",
            "--single-transaction", "--quick", "--routines", "--triggers",
            "--events", "--hex-blob", "--set-gtid-purged=OFF", url.database,
        ]
        with args.output.open("xb") as output:
            completed = subprocess.run(command, stdout=output, stderr=subprocess.PIPE)
        if completed.returncode:
            args.output.unlink(missing_ok=True)
            raise RuntimeError(
                "mysqldump failed: " + completed.stderr.decode("utf-8", "replace")[-1000:]
            )
        os.chmod(args.output, 0o600)
    finally:
        if temporary_name:
            Path(temporary_name).unlink(missing_ok=True)

    print(json.dumps({
        "backup": str(args.output),
        "bytes": args.output.stat().st_size,
        "database": url.database,
        "sha256": _sha256(args.output),
    }, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
