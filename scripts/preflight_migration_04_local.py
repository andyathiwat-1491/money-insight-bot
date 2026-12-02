"""Read-only Production snapshot and isolated Migration 04 preflight."""

from getpass import GetPassWarning
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import subprocess
import sys

import psycopg

import verify_supabase_production_backup as backup
from check_supabase_migration_readiness_local import ReadinessError, hidden, parse_owner
from deploy_migration_03_approved_local import checked_sql, data_fingerprint, existing_triggers, require_workers_stopped, verify_migrated
from onboard_production_owner_local import check_isolation, prerequisites
from test_supabase_production_connection import ROOT, check_tls, find_ca

STATUS = ROOT / ".local-archive" / "migration-04-preflight.log"
MIGRATION = ROOT / "database/supabase/migrations/04_production_discord_replay.sql"
SHA256 = "993e02b483c63ebc6651b372c0cdbac092b19a188ad44d2b9ef6d139f955fe08"


def report(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as output:
        output.write(message + "\n")


def check_04(connection: psycopg.Connection) -> None:
    conditions = connection.execute("""
        WITH objects AS (
          SELECT to_regprocedure('spending_private.promote_production_discord_expense(text,text,text,timestamptz,numeric,uuid,uuid,text)') AS wrapper,
                 to_regprocedure('spending_private.promote_discord_slash_expense(text,text,text,timestamptz,numeric,uuid)') AS original,
                 to_regclass('spending_private.production_discord_replay') AS ledger
        )
        SELECT p.prosecdef AND pg_get_userbyid(p.proowner)='spending_discord_expense_owner'
                    AND 'search_path=pg_catalog, pg_temp'=ANY(p.proconfig),
               has_function_privilege('spending_discord_expense_writer', o.wrapper,'EXECUTE')
                   AND NOT has_function_privilege('spending_discord_expense_writer',o.wrapper,'EXECUTE WITH GRANT OPTION')
                   AND NOT has_function_privilege('spending_discord_expense_writer',o.original,'EXECUTE'),
               pg_get_userbyid(l.relowner)='spending_discord_expense_owner'
                   AND NOT has_any_column_privilege('spending_discord_expense_writer',o.ledger,'SELECT,INSERT,UPDATE,REFERENCES')
                   AND NOT has_table_privilege('spending_discord_expense_writer',o.ledger,'DELETE,TRUNCATE,TRIGGER,MAINTAIN'),
               EXISTS (SELECT FROM pg_constraint c JOIN pg_index i ON i.indexrelid=c.conindid
                       WHERE c.conrelid=o.ledger AND c.contype='p' AND c.convalidated AND i.indisvalid AND i.indisunique
                       AND pg_get_constraintdef(c.oid)='PRIMARY KEY (application_id, interaction_id)'),
               EXISTS (SELECT FROM pg_constraint c WHERE c.conrelid=o.ledger AND c.contype='c'
                       AND c.convalidated AND pg_get_constraintdef(c.oid) LIKE '%^[0-9a-f]{64}$%'),
               NOT EXISTS (SELECT FROM pg_roles r WHERE r.rolname IN ('anon','authenticated','authenticator','service_role')
                    AND (has_function_privilege(r.oid,o.wrapper,'EXECUTE')
                         OR pg_has_role(r.oid,'spending_discord_expense_writer','SET')
                         OR pg_has_role(r.oid,'spending_discord_expense_owner','SET'))),
               NOT has_schema_privilege('spending_discord_expense_owner','spending_private','CREATE'),
               NOT EXISTS (SELECT FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
                  WHERE a.privilege_type='EXECUTE' AND a.grantee<>p.proowner
                    AND (a.grantee<>'spending_discord_expense_writer'::regrole OR a.is_grantable))
        FROM objects o JOIN pg_proc p ON p.oid=o.wrapper JOIN pg_class l ON l.oid=o.ledger
    """).fetchone()
    if not conditions or not all(conditions):
        raise ReadinessError("Migration 04 ledger, replay claim constraint or privilege audit failed.")


def main() -> None:
    STATUS.write_text("", encoding="utf-8")
    backup.STATUS = STATUS
    stage = "local inputs"
    try:
        tools, recovery, prior = (Path(value).resolve(strict=True) for value in sys.argv[1:4])
        raw = MIGRATION.read_bytes()
        if sha256(raw).hexdigest() != SHA256:
            raise ReadinessError("Migration 04 does not match the reviewed checksum.")
        source = raw.decode("utf-8").strip()
        if not source.startswith("-- Requires baseline") or source.count("\nBEGIN;") != 1 or not source.endswith("COMMIT;"):
            raise ReadinessError("Migration 04 transaction boundaries are unexpected.")
        ddl = source.split("\nBEGIN;", 1)[1].removesuffix("COMMIT;")
        scenario = (ROOT / "tests/database/test_production_discord_replay.sql").read_text(encoding="utf-8")
        scenario = scenario.split("\nBEGIN;", 1)[1].strip().removesuffix("ROLLBACK;")
        _, verify_03 = checked_sql()
        manifest = json.loads(prior.read_text(encoding="utf-8"))
        original = [tuple(row) for row in manifest["expected_catalog"]]
        counts = {(schema, table): count for schema, table, count in manifest["expected_counts"]}
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise ReadinessError("A visible interactive terminal is required.")
        report("Migration 04 preflight only. Production DDL is disabled in this script.")
        password = hidden("PRODUCTION POSTGRESQL PASSWORD (hidden): ")
        if not password:
            raise ReadinessError("Password input empty; authentication not attempted.")
        pair = parse_owner(hidden("DISCORD USER ID (hidden): ").strip(),
                           hidden("SUPABASE AUTH USER UID (hidden): ").strip())
        if not pair:
            raise ReadinessError("Both verified owner identifiers are required.")
        discord_id, owner = pair
        ca = find_ca()
        check_tls(ca)
        require_workers_stopped()
        fingerprints = {}
        triggers = []
        before_04 = []

        def snapshot_check(connection: psycopg.Connection) -> None:
            connection.execute("SET LOCAL TIME ZONE 'UTC'")
            prerequisites(connection, expect_read_only=True)
            conflicts = connection.execute("""
                SELECT to_regclass('spending_private.production_discord_replay') IS NOT NULL
                    OR to_regprocedure('spending_private.promote_production_discord_expense(text,text,text,timestamptz,numeric,uuid,uuid,text)') IS NOT NULL
                    OR to_regrole('spending_discord_bot_prod') IS NOT NULL
                    OR EXISTS (SELECT FROM pg_prepared_xacts WHERE database=current_database())
                    OR EXISTS (SELECT FROM pg_locks WHERE locktype='relation'
                      AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
                      AND pid IS DISTINCT FROM pg_backend_pid()
                      AND relation IN ('public.users'::regclass,'public.categories'::regclass,'public.transactions'::regclass))
            """).fetchone()[0]
            if conflicts:
                raise ReadinessError("Conflicting Production objects, locks, or a prepared transaction were found.")
            catalog, current_counts = backup.inventory(connection)
            if current_counts != counts:
                raise ReadinessError("Application row counts drifted from the onboarding-inclusive verified baseline.")
            fingerprints.update(data_fingerprint(connection))
            triggers.extend(existing_triggers(connection))
            verify_migrated(connection, verify_03, original, triggers, fingerprints, owner, discord_id, live=True)
            before_04.extend(catalog)
            report("Live Migration 03, owner isolation, and Migration 04 conflict checks: PASS.")

        def local_check(connection: psycopg.Connection) -> None:
            connection.execute("SET TIME ZONE 'UTC'")
            if data_fingerprint(connection) != fingerprints or existing_triggers(connection) != triggers:
                raise ReadinessError("Fresh restored data or triggers differ from Production.")
            connection.rollback()
            connection.autocommit = True
            connection.execute("SET TIME ZONE 'UTC'")
            connection.execute("BEGIN")
            try:
                connection.execute(ddl)
                check_04(connection)
                if data_fingerprint(connection) != fingerprints or existing_triggers(connection) != triggers:
                    raise ReadinessError("Isolated Migration 04 changed existing data or triggers.")
                check_isolation(connection, owner)
                connection.execute("SAVEPOINT replay_fixture")
                connection.execute("ALTER TABLE auth.users ADD COLUMN email text")
                connection.execute(scenario)
                connection.execute("ROLLBACK TO SAVEPOINT replay_fixture")
            finally:
                connection.execute("ROLLBACK")
            if backup.inventory(connection) != (before_04, counts) or data_fingerprint(connection) != fingerprints:
                raise ReadinessError("Isolated Migration 04 rollback did not recover the Migration 03 baseline.")
            report("Isolated Migration 04 privileges, replay, conflicting payload, owner rejection and rollback: PASS.")

        stage = "read-only Production backup and isolated validation"
        archive = backup.verify(tools, recovery, password, ca, snapshot_check=snapshot_check, restore_check=local_check)
        for artifact in (archive, archive.with_suffix(".sha256"), archive.with_suffix(".dependencies.json")):
            subprocess.run(["icacls.exe", str(artifact), "/reset"], check=True, capture_output=True, timeout=15)
        with archive.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != archive.with_suffix(".sha256").read_text().strip():
                raise ReadinessError("Fresh Production backup checksum did not match.")
        report("MIGRATION 04 PREFLIGHT: PASS. No Production DDL executed.")
    except ReadinessError as error:
        report(f"MIGRATION 04 PREFLIGHT: FAIL in {stage}. {error}")
    except psycopg.Error as error:
        category = "authentication rejected" if "password authentication failed" in str(error).casefold() else error.sqlstate or "connection"
        report(f"MIGRATION 04 PREFLIGHT: FAIL in {stage} (PostgreSQL {category}).")
    except (RuntimeError, OSError, ValueError, KeyError, GetPassWarning, EOFError, KeyboardInterrupt, subprocess.SubprocessError) as error:
        report(f"MIGRATION 04 PREFLIGHT: FAIL in {stage} ({type(error).__name__}).")


if __name__ == "__main__":
    main()
