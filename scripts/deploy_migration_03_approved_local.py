"""Run the approved migration 03 only, after a fresh backup and verified rollback."""

from getpass import GetPassWarning
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import psycopg
from psycopg import sql

import verify_supabase_production_backup as backup
from check_supabase_migration_readiness_local import ReadinessError, hidden, parse_owner
from onboard_production_owner_local import check_isolation, inspect_owner, prerequisites
from test_supabase_production_connection import HOST, PORT, ROOT, USER, check_tls, find_ca


STATUS = ROOT / ".local-archive" / "production-migration-03-approved.log"
MIGRATION = ROOT / "database/supabase/migrations/03_discord_slash_expense.sql"
MIGRATION_HASH = "0b729b1e80fee1f16aa71494d547d6a5dde2a1870a48708d1099055abe7bb0d0"
CHECK = ROOT / "tests/database/check_discord_slash_deployment.sql"
TABLES = ("users", "categories", "transactions", "daily_summaries", "spending_insights", "report_rebuild_state")


def report(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as stream:
        stream.write(message + "\n")


def checked_sql() -> tuple[str, str]:
    data = MIGRATION.read_bytes()
    if sha256(data).hexdigest() != MIGRATION_HASH:
        raise ReadinessError("Migration 03 digest differs from the approved file.")
    source = data.decode("utf-8").strip()
    if not source.startswith("BEGIN;") or not source.endswith("COMMIT;"):
        raise ReadinessError("Migration 03 does not have the expected transaction boundary.")
    assertions = re.search(r"(?ms)^DO \$verify\$.*?^\$verify\$;", CHECK.read_text(encoding="utf-8"))
    if not assertions:
        raise ReadinessError("Reviewed verification assertions not found.")
    # The operator transaction supplies the original boundaries so assertions can run before commit.
    return source.removeprefix("BEGIN;").removesuffix("COMMIT;"), assertions.group()


def data_fingerprint(connection: psycopg.Connection) -> dict[str, str]:
    hashes = {}
    for table in TABLES:
        digest = sha256()
        query = sql.SQL("""
            SELECT value FROM (
                SELECT (to_jsonb(item) - 'discord_application_id' - 'discord_interaction_id')::text AS value
                FROM {} AS item
            ) AS data ORDER BY value COLLATE "C"
        """).format(sql.Identifier("public", table))
        for value, in connection.execute(query):
            digest.update(value.encode("utf-8") + b"\n")
        hashes[table] = digest.hexdigest()
    return hashes


def require_workers_stopped() -> None:
    command = r"""
    $ErrorActionPreference='Stop'
    $workers=@(Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
      Where-Object {$_.CommandLine -match '(?i)-m\s+(discord_bot\.bot|services\.mvp_cli\s+recover)'})
    if($workers.Count){exit 1}
    """
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, timeout=15)
    if result.returncode:
        raise ReadinessError("Local worker absence could not be verified.")


def existing_triggers(connection: psycopg.Connection) -> list:
    return connection.execute("""
        SELECT c.relname,t.tgname,t.tgenabled,pg_get_triggerdef(t.oid)
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        WHERE c.relnamespace='public'::regnamespace AND c.relname=ANY(%s) AND NOT t.tgisinternal
        ORDER BY 1,2
    """, (list(TABLES),)).fetchall()


def check_baseline(connection: psycopg.Connection) -> None:
    result = connection.execute("""
        SELECT NOT EXISTS (SELECT FROM pg_roles WHERE rolname IN
                       ('spending_discord_expense_owner','spending_discord_expense_writer','spending_discord_bot_prod')),
               to_regclass('public.transactions_discord_slash_event_idx') IS NULL,
               to_regclass('spending_private.production_discord_replay') IS NULL,
               NOT EXISTS (SELECT FROM public.transactions WHERE source IS NULL
                   OR source NOT IN ('receipt','manual_text') OR discord_message_id IS NULL OR mongo_source_id IS NULL),
               NOT EXISTS (SELECT FROM pg_prepared_xacts WHERE database=current_database())
    """).fetchone()
    if not result or not all(result):
        raise ReadinessError("Live baseline contains conflicting objects, records, or a prepared transaction.")


def verify_migrated(connection: psycopg.Connection, assertions: str, initial: list, triggers: list,
                    fingerprints: dict[str, str], owner, discord_id: str, *, live: bool) -> None:
    connection.execute(assertions)
    after, _ = backup.inventory(connection)
    old_source = ("constraint", "public", "transactions.transactions_source_check")
    if not (set(row for row in initial if row[:3] != old_source) <= set(after)):
        raise ReadinessError("Unexpected change to existing catalog objects.")
    exact = connection.execute("""
        SELECT (SELECT count(*)=2 FROM pg_constraint WHERE conrelid='public.transactions'::regclass
                AND convalidated AND conname IN ('transactions_source_check','transactions_source_provenance_check')),
               (SELECT count(*)=2 FROM pg_attribute WHERE attrelid='public.transactions'::regclass
                AND attname IN ('discord_message_id','mongo_source_id') AND NOT attnotnull AND NOT attisdropped),
               NOT EXISTS (SELECT FROM public.transactions
                   WHERE discord_application_id IS NOT NULL OR discord_interaction_id IS NOT NULL),
               to_regclass('spending_private.production_discord_replay') IS NULL
    """).fetchone()
    if not exact or not all(exact) or triggers != existing_triggers(connection) or fingerprints != data_fingerprint(connection):
        raise ReadinessError("Migration postconditions, triggers, or preservation of existing rows failed.")
    if live and inspect_owner(connection, owner, discord_id, lock=False) != ("keep verified link", 1):
        raise ReadinessError("Owner or category binding changed.")
    check_isolation(connection, owner)


def main() -> None:
    STATUS.write_text("", encoding="utf-8")
    backup.STATUS = STATUS
    committed = False
    stage = "input"
    try:
        tools, recovery, prior = map(lambda value: Path(value).resolve(strict=True), sys.argv[1:4])
        prior_data = json.loads(prior.read_text(encoding="utf-8"))
        initial = [tuple(row) for row in prior_data["expected_catalog"]]
        expected_counts = {(s, t): n for s, t, n in prior_data["expected_counts"]}
        expected_counts["public", "users"] += 1
        expected_counts["public", "categories"] += 1
        ddl, assertions = checked_sql()
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise ReadinessError("Visible interactive terminal required.")
        report("Approved scope: Migration 03 only. Enter the existing operator credentials and verified owner pair.")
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
        ca = find_ca()
        check_tls(ca)
        fingerprints = {}
        triggers = []

        def snapshot_check(source: psycopg.Connection) -> None:
            source.execute("SET LOCAL TIME ZONE 'UTC'")
            prerequisites(source, expect_read_only=True)
            check_baseline(source)
            if backup.inventory(source) != (initial, expected_counts):
                raise ReadinessError("Production catalog or counts drifted from the approved onboarding baseline.")
            if inspect_owner(source, owner, discord_id, lock=False) != ("keep verified link", 1):
                raise ReadinessError("Confirmed owner binding or Food category is missing.")
            fingerprints.update(data_fingerprint(source))
            triggers.extend(existing_triggers(source))
            report("Production baseline and exact owner binding checked in backup snapshot.")

        def local_check(local: psycopg.Connection) -> None:
            local.execute("SET TIME ZONE 'UTC'")
            if data_fingerprint(local) != fingerprints or existing_triggers(local) != triggers:
                raise ReadinessError("Fresh restore data or triggers differ from Production.")
            local.rollback()
            local.autocommit = True
            local.execute("SET TIME ZONE 'UTC'")
            local.execute("BEGIN")
            try:
                local.execute(ddl)
                verify_migrated(local, assertions, initial, triggers, fingerprints, owner, discord_id, live=False)
            finally:
                local.execute("ROLLBACK")
            if backup.inventory(local) != (initial, expected_counts) or data_fingerprint(local) != fingerprints:
                raise ReadinessError("Isolated migration rollback did not restore the baseline.")
            report("Fresh restored backup includes onboarding; Migration 03 assertions and rollback: PASS.")

        stage = "backup and isolated rollback"
        require_workers_stopped()
        archive = backup.verify(tools, recovery, password, ca, snapshot_check=snapshot_check, restore_check=local_check)
        for artifact in (archive, archive.with_suffix(".sha256"), archive.with_suffix(".dependencies.json")):
            subprocess.run(["icacls.exe", str(artifact), "/reset"], check=True, capture_output=True, timeout=15)
        with archive.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != archive.with_suffix(".sha256").read_text().strip():
                raise ReadinessError("Fresh backup checksum changed.")
        report("Fresh private backup and integrity: PASS.")

        stage = "Production transaction"
        require_workers_stopped()
        with psycopg.connect(host=HOST, hostaddr="", port=PORT, dbname="postgres", user=USER, password=password,
                             sslmode="verify-full", sslrootcert=str(ca), gssencmode="disable",
                             connect_timeout=10, autocommit=True) as connection:
            del password
            connection.execute("BEGIN")
            try:
                connection.execute("SET LOCAL lock_timeout='5s'")
                connection.execute("SET LOCAL statement_timeout='45s'")
                connection.execute("SET LOCAL TIME ZONE 'UTC'")
                locks, = connection.execute("""
                    SELECT EXISTS (SELECT FROM pg_locks WHERE locktype='relation'
                        AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
                        AND pid IS DISTINCT FROM pg_backend_pid()
                        AND relation IN ('public.users'::regclass,'public.categories'::regclass,'public.transactions'::regclass))
                """).fetchone()
                if locks:
                    raise ReadinessError("Another session holds locks on the affected tables.")
                connection.execute("LOCK TABLE public.transactions IN ACCESS EXCLUSIVE MODE NOWAIT")
                connection.execute(sql.SQL("LOCK TABLE {} IN SHARE MODE NOWAIT").format(
                    sql.SQL(", ").join(sql.Identifier("public", table) for table in TABLES if table != "transactions")))
                prerequisites(connection, expect_read_only=False)
                check_baseline(connection)
                if (backup.inventory(connection) != (initial, expected_counts)
                        or data_fingerprint(connection) != fingerprints or existing_triggers(connection) != triggers
                        or inspect_owner(connection, owner, discord_id, lock=True) != ("keep verified link", 1)):
                    raise ReadinessError("Production changed after the verified backup.")
                report("Production lock, data, and owner checks: PASS. Applying only Migration 03.")
                connection.execute(ddl)
                verify_migrated(connection, assertions, initial, triggers, fingerprints, owner, discord_id, live=True)
                stage = "Production commit acknowledgment"
                connection.execute("COMMIT")
                committed = True
                report("Migration 03 commit confirmed.")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            stage = "post-commit read-only verification"
            connection.execute("BEGIN READ ONLY")
            try:
                connection.execute("SET LOCAL TIME ZONE 'UTC'")
                verify_migrated(connection, assertions, initial, triggers, fingerprints, owner, discord_id, live=True)
            finally:
                connection.execute("ROLLBACK")
        report("MIGRATION 03: PASS. Commit and post-deployment checks verified. Migration 04 was not run.")
    except psycopg.Error as error:
        category = "authentication rejected" if "password authentication failed" in str(error).casefold() else error.sqlstate or "connection"
        report(f"MIGRATION 03: FAIL in {stage} (PostgreSQL {category}; commit confirmed: {committed}).")
    except ReadinessError as error:
        report(f"MIGRATION 03: FAIL in {stage}. {error} Commit confirmed: {committed}.")
    except (RuntimeError, OSError, ValueError, GetPassWarning, EOFError, KeyboardInterrupt, subprocess.SubprocessError) as error:
        report(f"MIGRATION 03: FAIL in {stage} ({type(error).__name__}; commit confirmed: {committed}).")


if __name__ == "__main__":
    main()
