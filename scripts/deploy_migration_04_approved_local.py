"""Deploy the explicitly approved Migration 04 and verify without running ingestion."""

from getpass import GetPassWarning
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

import psycopg
from psycopg import sql

import verify_supabase_production_backup as backup
from check_supabase_migration_readiness_local import ReadinessError, hidden, parse_owner
from deploy_migration_03_approved_local import (
    TABLES, checked_sql, data_fingerprint, existing_triggers, require_workers_stopped,
)
from onboard_production_owner_local import check_isolation, inspect_owner, prerequisites
from preflight_migration_04_local import MIGRATION, SHA256, check_04
from test_supabase_production_connection import HOST, PORT, ROOT, USER, find_ca


STATUS = ROOT / ".local-archive" / "production-migration-04-approved.log"
ORIGINAL = "spending_private.promote_discord_slash_expense(text,text,text,timestamptz,numeric,uuid)"
LEDGER = ("spending_private", "production_discord_replay")


def report(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as stream:
        stream.write(message + "\n")


def routine_definition(connection: psycopg.Connection) -> tuple:
    return connection.execute("""
        SELECT pg_get_functiondef(oid), pg_get_userbyid(proowner), prosecdef, proconfig
        FROM pg_proc WHERE oid=to_regprocedure(%s)
    """, (ORIGINAL,)).fetchone()


def verify_after(connection: psycopg.Connection, baseline: list, counts: dict, fingerprints: dict,
                 triggers: list, definition: tuple, owner, discord_id: str) -> None:
    check_04(connection)
    after, after_counts = backup.inventory(connection)
    old_function = "promote_discord_slash_expense("
    if not set(row for row in baseline if not (
        row[0] == "function" and row[1] == "spending_private" and row[2].startswith(old_function)
    )) <= set(after):
        raise ReadinessError("An existing application catalog object changed unexpectedly.")
    if (after_counts != {**counts, LEDGER: 0} or fingerprints != data_fingerprint(connection)
            or triggers != existing_triggers(connection) or definition != routine_definition(connection)):
        raise ReadinessError("Existing data, triggers, or the Migration 03 function changed.")
    if inspect_owner(connection, owner, discord_id, lock=False) != ("keep verified link", 1):
        raise ReadinessError("Existing owner binding or category changed.")
    closed, = connection.execute("""
        SELECT NOT EXISTS (
            SELECT FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.roleid
            WHERE r.rolname='spending_discord_expense_owner' AND (m.set_option OR m.inherit_option)
        ) AND to_regrole('spending_discord_bot_prod') IS NULL
    """).fetchone()
    if not closed:
        raise ReadinessError("Unexpected role membership or Production runtime login.")
    check_isolation(connection, owner)


def main() -> None:
    STATUS.write_text("", encoding="utf-8")
    committed = False
    stage = "input and verified backup"
    try:
        manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
        baseline = [tuple(row) for row in manifest["expected_catalog"]]
        counts = {(s, t): n for s, t, n in manifest["expected_counts"]}
        raw = MIGRATION.read_bytes()
        if sha256(raw).hexdigest() != SHA256:
            raise ReadinessError("Migration 04 checksum differs from the approved file.")
        source = raw.decode("utf-8").strip()
        if source.count("\nBEGIN;") != 1 or not source.endswith("COMMIT;"):
            raise ReadinessError("Unexpected reviewed transaction boundaries.")
        ddl = source.split("\nBEGIN;", 1)[1].removesuffix("COMMIT;")
        _, audit_03 = checked_sql()
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise ReadinessError("Visible interactive terminal required.")
        report("Approved scope: Migration 04 only. Enter the existing operator credentials and verified owner pair.")
        password = hidden("PRODUCTION POSTGRESQL PASSWORD (hidden): ")
        if not password:
            raise ReadinessError("Password input empty; authentication not attempted.")
        pair = parse_owner(hidden("DISCORD USER ID (hidden): ").strip(),
                           hidden("SUPABASE AUTH USER UID (hidden): ").strip())
        if not pair:
            raise ReadinessError("Both verified owner identifiers are required.")
        discord_id, owner = pair
        for key in tuple(os.environ):
            if key.upper().startswith("PG"):
                del os.environ[key]
        require_workers_stopped()
        stage = "Production transaction"
        with psycopg.connect(host=HOST, hostaddr="", port=PORT, dbname="postgres", user=USER,
                             password=password, sslmode="verify-full", sslrootcert=str(find_ca()),
                             gssencmode="disable", connect_timeout=10, autocommit=True) as connection:
            del password
            connection.execute("BEGIN")
            try:
                connection.execute("SET LOCAL statement_timeout='45s'")
                connection.execute("SET LOCAL lock_timeout='5s'")
                connection.execute("SET LOCAL TIME ZONE 'UTC'")
                quiet, = connection.execute("""
                    SELECT NOT EXISTS (SELECT FROM pg_locks WHERE locktype='relation'
                        AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
                        AND pid IS DISTINCT FROM pg_backend_pid()
                        AND relation IN ('public.users'::regclass,'public.categories'::regclass,'public.transactions'::regclass))
                    AND NOT EXISTS (SELECT FROM pg_prepared_xacts WHERE database=current_database())
                    AND NOT EXISTS (SELECT FROM pg_stat_activity WHERE datname=current_database()
                        AND pid<>pg_backend_pid() AND usename='spending_discord_bot_prod')
                """).fetchone()
                if not quiet:
                    raise ReadinessError("Conflicting lock, prepared transaction or runtime session detected.")
                connection.execute(sql.SQL("LOCK TABLE {} IN SHARE MODE NOWAIT").format(
                    sql.SQL(", ").join(sql.Identifier("public", table) for table in TABLES)
                ))
                prerequisites(connection, expect_read_only=False)
                if backup.inventory(connection) != (baseline, counts):
                    raise ReadinessError("Live catalog or counts differ from the verified post-03 backup.")
                connection.execute(audit_03)
                if inspect_owner(connection, owner, discord_id, lock=True) != ("keep verified link", 1):
                    raise ReadinessError("Verified owner binding is no longer present.")
                fingerprints = data_fingerprint(connection)
                triggers = existing_triggers(connection)
                definition = routine_definition(connection)
                report("Lock, catalog, Migration 03 grants and owner binding rechecked. Applying only Migration 04.")
                connection.execute(ddl)
                verify_after(connection, baseline, counts, fingerprints, triggers, definition, owner, discord_id)
                stage = "commit acknowledgment"
                connection.execute("COMMIT")
                committed = True
                report("Migration 04 commit confirmed.")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            stage = "post-commit read-only verification"
            connection.execute("BEGIN READ ONLY")
            try:
                connection.execute("SET LOCAL TIME ZONE 'UTC'")
                verify_after(connection, baseline, counts, fingerprints, triggers, definition, owner, discord_id)
            finally:
                connection.execute("ROLLBACK")
        report("MIGRATION 04: PASS. Commit, replay structure, exact grants, existing data and owner isolation verified.")
    except psycopg.Error as error:
        category = "authentication rejected" if "password authentication failed" in str(error).casefold() else error.sqlstate or "connection"
        report(f"MIGRATION 04: FAIL in {stage} (PostgreSQL {category}; commit confirmed: {committed}).")
    except ReadinessError as error:
        report(f"MIGRATION 04: FAIL in {stage}. {error} Commit confirmed: {committed}.")
    except (RuntimeError, OSError, ValueError, KeyError, GetPassWarning, EOFError, KeyboardInterrupt) as error:
        report(f"MIGRATION 04: FAIL in {stage} ({type(error).__name__}; commit confirmed: {committed}).")


if __name__ == "__main__":
    main()
