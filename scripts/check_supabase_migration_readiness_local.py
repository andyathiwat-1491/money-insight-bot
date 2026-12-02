"""Read-only Production migration and private owner-mapping checks."""

from getpass import GetPassWarning, getpass
import json
import os
from pathlib import Path
import sys
from uuid import UUID
import warnings

import psycopg

from test_supabase_production_connection import HOST, PORT, ROOT, USER, find_ca
from verify_supabase_production_backup import inventory


STATUS = ROOT / ".local-archive" / "supabase-migration-readiness.log"


class ReadinessError(RuntimeError):
    """A fixed, safe error message that can be displayed to the operator."""


def report(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as stream:
        stream.write(message + "\n")


def hidden(prompt: str) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        return getpass(prompt)


def parse_owner(discord_id: str, auth_id: str) -> tuple[str, UUID] | None:
    if not discord_id or not auth_id:
        return None
    if (not discord_id.isascii() or not discord_id.isdecimal() or len(discord_id) > 20
            or not 0 < int(discord_id) < 2**64 or str(int(discord_id)) != discord_id):
        raise ReadinessError("Invalid Discord User ID. Use Copy User ID in Discord, then enter digits only.")
    try:
        return discord_id, UUID(auth_id)
    except ValueError:
        raise ReadinessError("Invalid Supabase Auth UUID. Copy the User UID from Production Authentication → Users.") from None


def main() -> None:
    STATUS.write_text("", encoding="utf-8")
    try:
        migration_03 = "--migration-03" in sys.argv[2:]
        backup = Path(sys.argv[1]).resolve(strict=True)
        archived = json.loads(backup.read_text(encoding="utf-8"))
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise ReadinessError("No interactive terminal. Launch this check in a visible PowerShell console.")
        report("WAITING FOR HIDDEN INPUT. Enter the existing database password first.")
        password = hidden("SUPABASE PRODUCTION DATABASE PASSWORD (hidden): ")
        if not password:
            raise ReadinessError("Password input was empty. PostgreSQL authentication was not attempted.")
        discord_id = "" if migration_03 else hidden("YOUR REAL DISCORD USER ID (hidden; Enter to skip binding check): ").strip()
        mapping_input = None
        if discord_id:
            for attempt in range(2):
                auth_id = hidden("SUPABASE AUTH USER UID (hidden; Enter to skip): ").strip()
                try:
                    mapping_input = parse_owner(discord_id, auth_id)
                except ReadinessError as error:
                    report(f"Owner input: FAIL. {error}")
                    if attempt == 0 and str(error).startswith("Invalid Supabase Auth UUID"):
                        continue
                break
        for key in tuple(os.environ):
            if key.upper().startswith("PG"):
                del os.environ[key]
        with psycopg.connect(host=HOST, hostaddr="", port=PORT, dbname="postgres", user=USER,
                             password=password, sslmode="verify-full", sslrootcert=str(find_ca()),
                             gssencmode="disable", connect_timeout=10, autocommit=True) as connection:
            del password
            connection.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            try:
                connection.execute("SET LOCAL statement_timeout='20s'")
                mode, = connection.execute("SHOW transaction_read_only").fetchone()
                if mode != "on":
                    raise ReadinessError("PostgreSQL did not enter read-only mode. No catalog queries were run.")
                report("TLS authentication: PASS. Transaction read-only: on.")
                actual, counts = inventory(connection)
                catalog_matches = actual == [tuple(row) for row in archived["expected_catalog"]]
                report(f"Application catalog matches verified backup: {catalog_matches}")
                previous = {(schema, table): count for schema, table, count in archived["expected_counts"]}
                if migration_03:
                    previous["public", "users"] += 1
                    previous["public", "categories"] += 1
                counts_match = counts == previous
                report(f"Application row counts match backup{' plus approved onboarding' if migration_03 else ''}: {counts_match}")
                results = connection.execute("""
                    SELECT current_setting('server_version_num')::int = 170012,
                           (SELECT rolcreaterole OR rolsuper FROM pg_roles WHERE rolname=current_user),
                           pg_has_role(current_user,(SELECT relowner FROM pg_class
                               WHERE oid='public.transactions'::regclass),'USAGE'),
                           has_schema_privilege(current_user,'spending_private','CREATE'),
                           (SELECT count(*)=4 FROM pg_roles WHERE rolname IN
                             ('anon','authenticated','authenticator','service_role')),
                           (SELECT count(*)=6 FROM pg_class WHERE relnamespace='public'::regnamespace
                             AND relrowsecurity AND relname IN ('users','categories','transactions',
                                 'daily_summaries','spending_insights','report_rebuild_state')),
                           NOT EXISTS (SELECT FROM pg_roles WHERE rolname IN ('spending_discord_expense_owner',
                             'spending_discord_expense_writer','spending_discord_bot_prod')),
                           NOT EXISTS (SELECT FROM pg_attribute WHERE attrelid='public.transactions'::regclass
                             AND NOT attisdropped AND attname IN ('discord_application_id','discord_interaction_id')),
                           to_regclass('public.transactions_discord_slash_event_idx') IS NULL,
                           to_regclass('spending_private.production_discord_replay') IS NULL,
                           NOT EXISTS (SELECT FROM public.transactions WHERE source NOT IN ('receipt','manual_text')
                             OR source IS NULL OR discord_message_id IS NULL OR mongo_source_id IS NULL),
                           EXISTS (SELECT FROM pg_constraint WHERE conrelid='public.transactions'::regclass
                             AND conname='transactions_source_check' AND convalidated),
                           NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='public' AND policyname LIKE 'discord_expense_owner_%'),
                           (SELECT count(*)=2 FROM pg_trigger WHERE tgrelid='public.transactions'::regclass
                             AND NOT tgisinternal AND tgenabled IN ('O','A')
                             AND tgname IN ('sync_verified_refund_total','mark_report_dates_dirty')),
                           EXISTS (SELECT FROM pg_constraint WHERE conrelid='public.users'::regclass
                             AND contype='u' AND pg_get_constraintdef(oid)='UNIQUE (discord_user_id)')
                """).fetchone()
                for label, result in zip((
                    "Server is 17.12", "Operator may create roles", "Operator has transaction ownership",
                    "Operator may create private objects", "Required API roles present", "RLS on six tables",
                    "Production role names unused", "Slash columns absent", "Slash unique index absent",
                    "Replay table absent", "No legacy provenance violations", "Baseline source constraint valid",
                    "Migration policy names unused", "Refund and report triggers enabled",
                    "Unique Discord owner constraint present",
                ), results, strict=True):
                    report(f"{label}: {result}")
                if migration_03:
                    additional = connection.execute("""
                        SELECT
                            to_regprocedure('spending_private.promote_discord_slash_expense(text,text,text,timestamptz,numeric,uuid)') IS NULL,
                            to_regprocedure('spending_private.promote_production_discord_expense(text,text,text,timestamptz,numeric,uuid,uuid,text)') IS NULL,
                            NOT EXISTS (SELECT FROM pg_locks
                                WHERE locktype='relation' AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
                                  AND pid IS DISTINCT FROM pg_backend_pid()
                                  AND relation IN ('public.users'::regclass, 'public.categories'::regclass,
                                                   'public.transactions'::regclass)),
                            NOT EXISTS (SELECT FROM pg_prepared_xacts WHERE database=current_database()),
                            (SELECT count(*)=2 FROM pg_attribute WHERE attrelid='public.transactions'::regclass
                                AND attname IN ('discord_message_id','mongo_source_id') AND attnotnull AND NOT attisdropped),
                            NOT EXISTS (SELECT FROM pg_default_acl d JOIN pg_roles r ON r.oid=d.defaclrole
                                WHERE r.rolname='spending_discord_expense_owner')
                    """).fetchone()
                    for label, result in zip((
                        "Migration 03 function absent", "Migration 04 function absent",
                        "No other locks on affected tables at inspection", "No prepared transactions",
                        "Legacy provenance columns still NOT NULL", "No definer default grant overrides",
                    ), additional, strict=True):
                        report(f"{label}: {result}")
                    report(f"MIGRATION 03 LIVE CATALOG GATES: {'PASS' if catalog_matches and counts_match and all(results) and all(additional) else 'FAIL'}.")
                elif mapping_input is None:
                    report("Exact owner binding: SKIPPED. Provide both valid private identifiers to complete it.")
                else:
                    discord_id, owner = mapping_input
                    mapping = connection.execute("""
                        SELECT EXISTS (SELECT FROM auth.users WHERE id=%s),
                               EXISTS (SELECT FROM auth.users WHERE id=%s AND email_confirmed_at IS NOT NULL),
                               EXISTS (SELECT FROM public.users WHERE id=%s),
                               EXISTS (SELECT FROM public.users WHERE id=%s AND discord_user_id=%s),
                               EXISTS (SELECT FROM public.users WHERE id=%s AND discord_user_id IS NOT NULL AND discord_user_id<>%s),
                               EXISTS (SELECT FROM public.users WHERE id<>%s AND discord_user_id=%s),
                               EXISTS (SELECT FROM public.categories WHERE user_id=%s)
                    """, (owner, owner, owner, owner, discord_id, owner, discord_id, owner, discord_id, owner)).fetchone()
                    for label, result in zip((
                        "Auth UUID exists", "Auth email confirmed", "Application profile exists",
                        "Exact Discord ID already linked", "Profile linked to a different Discord ID",
                        "Discord ID claimed by another profile", "Owner has an application category",
                    ), mapping, strict=True):
                        report(f"{label}: {result}")
            finally:
                connection.execute("ROLLBACK")
        report("LIVE READ-ONLY CHECK COMPLETED. No Production changes made.")
    except psycopg.Error as error:
        message = str(error).casefold()
        if (error.sqlstate or "").startswith("28") or "password authentication failed" in message:
            detail = "Authentication rejected. Verify the existing Production database password and role."
        elif error.sqlstate == "42501":
            detail = "Insufficient database privileges. Verify the approved read-only operator has catalog and table access."
        elif error.sqlstate in ("42P01", "42703", "3F000", "42883"):
            detail = f"Required schema object is missing or differs from the baseline (SQLSTATE {error.sqlstate})."
        elif error.sqlstate:
            detail = f"Database query failed (SQLSTATE {error.sqlstate}). Review the read-only checklist."
        elif "certificate" in message or "ssl" in message:
            detail = "TLS validation failed. Verify the pinned CA and Session Pooler hostname."
        else:
            detail = "Database connection failed before SQL ran. Verify network access and the pinned Session Pooler."
        report(f"LIVE CHECK FAILED: {detail}")
    except ReadinessError as error:
        report(f"LIVE CHECK FAILED: {error}")
    except (GetPassWarning, EOFError, KeyboardInterrupt):
        report("LIVE CHECK FAILED: Hidden input was interrupted or unavailable. Reopen the visible terminal.")
    except (OSError, ValueError, KeyError, IndexError) as error:
        report(f"LIVE CHECK FAILED: Local CA or recovery metadata could not be read ({type(error).__name__}).")


if __name__ == "__main__":
    main()
