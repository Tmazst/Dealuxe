"""Privacy-safe, read-only inventory for an existing staging database."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", required=True, type=Path)
    args = parser.parse_args()
    values = dotenv_values(args.env_file.expanduser().resolve())
    database_uri = str(values.get("DEALUXE_DATABASE_URI") or "").strip()
    if not database_uri:
        raise RuntimeError("DEALUXE_DATABASE_URI is not configured")
    url = make_url(database_uri)
    if url.get_backend_name() != "mysql":
        raise RuntimeError("The staging audit requires MySQL")
    engine = create_engine(url, poolclass=NullPool, pool_pre_ping=True)
    inspector = inspect(engine)
    tables = inspector.get_table_names()
    facebook_tables = sorted(
        table for table in tables
        if table.startswith("external_") or table == "account_deletion_requests"
    )
    with engine.connect() as connection:
        alembic_version = None
        if "alembic_version" in tables:
            alembic_version = connection.execute(text(
                "SELECT version_num FROM alembic_version"
            )).scalar()
        report = {
            "alembic_version": alembic_version,
            "database": url.render_as_string(hide_password=True),
            "database_name": url.database,
            "facebook_tables": facebook_tables,
            "mysql_version": str(connection.execute(text("SELECT VERSION()")).scalar()),
            "table_count": len(tables),
            "tables": sorted(tables),
            "tournaments": int(connection.execute(text(
                "SELECT COUNT(*) FROM tournaments"
            )).scalar()),
            "users": int(connection.execute(text("SELECT COUNT(*) FROM users")).scalar()),
        }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
