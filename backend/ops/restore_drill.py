"""Rehearse recovery from a quiescent synthetic staging database."""

import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy.engine import URL

from backend.app.db.models import Base


def command(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout.strip()


def query(database: str, sql: str) -> str:
    return command(
        "psql",
        "--no-psqlrc",
        "--no-password",
        "--tuples-only",
        "--no-align",
        "--set=ON_ERROR_STOP=1",
        f"--dbname={database}",
        "--command",
        sql,
    )


def snapshot(database: str, tables: list[str], *, legacy: bool = False) -> str:
    ignored = (
        {
            "projects": " - 'purge_after'",
            "refinement_jobs": " - 'finished_at' - 'lease_token'",
        }
        if legacy
        else {}
    )
    return query(
        database,
        " UNION ALL ".join(
            f"SELECT '{table}', count(*), encode(sha256(convert_to("
            "coalesce(string_agg(row_value::text, chr(10) ORDER BY row_value::text), ''), "
            "'UTF8')), 'hex') FROM "
            f"(SELECT to_jsonb(t){ignored.get(table, '')} AS row_value FROM {table} AS t) AS rows"
            for table in tables
        )
        + " ORDER BY 1",
    )


# PostgreSQL rewrites the casts of an IN list when it restores a CHECK constraint or a partial
# index, so definitions compare without casts and parentheses.
CASTS = re.compile(r"::[a-z ]+(\[\])?|[()]")


def schema(database: str) -> list[str]:
    """Columns, constraints, and indexes, which the data snapshot alone does not cover."""
    listing = query(
        database,
        "SELECT 'column', table_name || '.' || column_name, "
        "concat_ws(' ', data_type, is_nullable, column_default) "
        "FROM information_schema.columns WHERE table_schema = 'public' "
        "UNION ALL SELECT 'constraint', conrelid::regclass::text || '.' || conname, "
        "pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE connamespace = 'public'::regnamespace "
        "UNION ALL SELECT 'index', tablename || '.' || indexname, indexdef "
        "FROM pg_indexes WHERE schemaname = 'public' "
        "ORDER BY 1, 2, 3",
    )
    return [CASTS.sub("", line) for line in listing.splitlines()]


def migrations(database: str, action: str, revision: str) -> None:
    url = URL.create(
        "postgresql+asyncpg",
        username=os.environ["PGUSER"],
        password=os.environ.get("PGPASSWORD"),
        host=os.environ["PGHOST"],
        port=int(os.environ.get("PGPORT", "5432")),
        database=database,
    )
    subprocess.run(
        [sys.executable, "-m", "alembic", action, revision],
        env={**os.environ, "DATABASE_URL": url.render_as_string(hide_password=False)},
        check=True,
    )


def verify(source: str) -> tuple[str, str]:
    if query(source, "SELECT count(*) FROM evaluation_runs WHERE status = 'completed'") == "0":
        raise ValueError("Seed the drill source database with a completed synthetic evaluation.")
    if query(source, "SELECT version_num FROM alembic_version") != "0009_provider_calls":
        raise ValueError("Apply the Phase 5 migration to the drill source database.")
    target = f"evalforge_drill_{uuid4().hex[:12]}"
    tables = sorted([*Base.metadata.tables, "alembic_version"])
    with TemporaryDirectory(prefix="evalforge-restore-") as directory:
        archive = str(Path(directory) / "staging.dump")
        expected = snapshot(source, tables)
        expected_schema = schema(source)
        ledger = (
            query(source, "SELECT count(*) FROM provider_calls"),
            query(source, "SELECT count(*) FROM provider_call_reconciliations"),
        )
        command(
            "pg_dump",
            "--no-password",
            "--format=custom",
            "--no-owner",
            "--no-privileges",
            f"--dbname={source}",
            f"--file={archive}",
        )
        command("createdb", "--no-password", target)
        try:
            command(
                "pg_restore",
                "--no-password",
                "--single-transaction",
                "--exit-on-error",
                "--no-owner",
                "--no-privileges",
                f"--dbname={target}",
                archive,
            )
            # Same-schema recovery: every row of every table, provider-call ledger included.
            if snapshot(target, tables) != expected:
                raise ValueError("The restored data differs from the source snapshot.")
            if schema(target) != expected_schema:
                raise ValueError("The restored columns, constraints, or indexes differ.")
            # Downgrade testing: tables added after 0007 are dropped by the round trip by design,
            # so only older data compares. Their contents survive only in the verified backup.
            newer = {
                "alembic_version",
                "audit_events",
                "provider_calls",
                "provider_call_reconciliations",
            }
            legacy_tables = [table for table in tables if table not in newer]
            baseline = snapshot(target, legacy_tables, legacy=True)
            migrations(target, "downgrade", "0007_refinement")
            migrations(target, "upgrade", "head")
            if snapshot(target, legacy_tables, legacy=True) != baseline:
                raise ValueError("The migration round trip changed legacy evaluation data.")
        finally:
            command("dropdb", "--no-password", target)
    return ledger


def main() -> int:
    source = os.environ.get("PGDATABASE", "")
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,62}", source) or not (
        os.environ.get("PGHOST") and os.environ.get("PGUSER")
    ):
        print(
            "Set PGDATABASE, PGHOST and PGUSER for the synthetic staging database.", file=sys.stderr
        )
        return 2
    try:
        calls, reconciliations = verify(source)
    except subprocess.CalledProcessError as error:
        print(f"{error.cmd[0]} failed with exit status {error.returncode}.", file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(
        f"Backup restored and verified, including {calls} provider calls and "
        f"{reconciliations} reconciliation records. The migration round trip preserved "
        "evaluation data; its downgrade dropped the ledger from the scratch copy as documented."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
