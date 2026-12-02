"""Operator-only live checks. Output contains status labels, never credentials or data."""

from getpass import GetPassWarning, getpass
import os
from pathlib import Path
import subprocess
import sys
from time import sleep
from urllib.parse import quote, urlsplit
import warnings

from dotenv import dotenv_values
import psycopg
from pymongo.errors import OperationFailure

from test_supabase_production_connection import HOST, PORT, ROOT, USER, find_ca

sys.path.insert(0, str(ROOT))
from database.mongodb.verify_production_queue import main as verify_atlas_cli
from services.mvp import StoreError
from services.production_queue import DATABASE, atlas_client, verify_runtime


STATUS = ROOT / ".local-archive" / "cloud-runtime-check.log"
RUNTIME = "money_insight_runtime"


def report(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as stream:
        stream.write(message + "\n")


def password(prompt: str) -> str:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise RuntimeError("Interactive terminal required.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        result = getpass(prompt)
    if not result:
        raise RuntimeError("Password input empty; authentication not attempted.")
    return result


def verify_atlas() -> None:
    settings = dotenv_values(ROOT / ".env", interpolate=False)
    operator = settings.get("MONGODB_PROD_OPERATOR_URI") or settings.get("MONGODB_URI") or ""
    host = urlsplit(operator).hostname or ""
    if host.split(".")[0] != "ai-spending-cluster":
        raise RuntimeError("Atlas hostname does not match the approved cluster.")
    report("Enter the Atlas runtime password first. Supabase will be requested only after Atlas passes.")
    secret = password("ATLAS RUNTIME PASSWORD (hidden): ")
    uri = f"mongodb+srv://{RUNTIME}:{quote(secret, safe='')}@{host}/?authSource=admin&retryWrites=true&w=majority"
    del secret
    for attempt in range(3):
        try:
            with atlas_client(uri) as client:
                client.admin.command("ping")
                verify_runtime(client[DATABASE])
            break
        except OperationFailure as error:
            if error.code not in (18, 8000) or attempt == 2:
                raise
            sleep(10)
    os.environ.update(MONGODB_PROD_URI=uri, MONGODB_PROD_HOST=host, SPENDING_PROD_WRITES_ENABLED="disabled")
    try:
        sys.argv = [sys.argv[0], "--runtime"]
        if verify_atlas_cli():
            raise RuntimeError("Atlas runtime CLI verification failed.")
    finally:
        del os.environ["MONGODB_PROD_URI"]
        del os.environ["MONGODB_PROD_HOST"]
    powershell = (
        "[Console]::InputEncoding=[Text.Encoding]::UTF8; "
        "$s=[Console]::In.ReadToEnd(); "
        "ConvertTo-SecureString -String $s -AsPlainText -Force | ConvertFrom-SecureString"
    )
    encrypted = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", powershell],
        input=uri.encode("utf-8"), capture_output=True, check=True, timeout=15,
    ).stdout.strip()
    if len(encrypted) < 40 or any(char not in b"0123456789abcdefABCDEF" for char in encrypted):
        raise RuntimeError("DPAPI did not return a protected credential.")
    vault = Path(os.environ["LOCALAPPDATA"]) / "MoneyInsightRecovery" / "AtlasRuntime"
    (vault / "MONGODB_PROD_URI.dpapi").write_bytes(encrypted)
    (vault / "MONGODB_PROD_HOST").write_text(host, encoding="ascii")
    report("Atlas TLS and runtime CLI: PASS; exact permissions, no delete or schema modification privilege.")
    report("Atlas runtime credential stored with Windows DPAPI for this Windows user.")


def verify_supabase() -> None:
    report("Enter the Production PostgreSQL password for read-only migration checks.")
    secret = password("SUPABASE PRODUCTION PASSWORD (hidden): ")
    for key in tuple(os.environ):
        if key.upper().startswith("PG"):
            del os.environ[key]
    with psycopg.connect(host=HOST, hostaddr="", port=PORT, dbname="postgres", user=USER,
                         password=secret, sslmode="verify-full", sslrootcert=str(find_ca()),
                         gssencmode="disable", connect_timeout=10, autocommit=True) as connection:
        del secret
        connection.execute("BEGIN READ ONLY")
        try:
            connection.execute("SET LOCAL statement_timeout = '12s'")
            mode, = connection.execute("SHOW transaction_read_only").fetchone()
            if mode != "on":
                raise RuntimeError("PostgreSQL read-only mode not verified.")
            row = connection.execute("""
                SELECT current_setting('server_version_num'),
                       (SELECT rolcreaterole OR rolsuper FROM pg_roles WHERE rolname=current_user),
                       has_schema_privilege(current_user, 'spending_private', 'CREATE'),
                       pg_has_role(current_user, (SELECT relowner FROM pg_class
                           WHERE oid='public.transactions'::regclass), 'USAGE'),
                       (SELECT count(*)=6 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                        WHERE n.nspname='public' AND c.relrowsecurity AND c.relname IN
                        ('users','categories','transactions','daily_summaries','spending_insights','report_rebuild_state')),
                       EXISTS (SELECT FROM pg_constraint WHERE conrelid='public.transactions'::regclass
                           AND conname='transactions_source_check' AND convalidated),
                       to_regrole('spending_discord_expense_owner') IS NOT NULL,
                       to_regrole('spending_discord_expense_writer') IS NOT NULL,
                       to_regrole('spending_discord_bot_prod') IS NOT NULL,
                       to_regprocedure('spending_private.promote_discord_slash_expense(text,text,text,timestamptz,numeric,uuid)') IS NOT NULL,
                       to_regprocedure('spending_private.promote_production_discord_expense(text,text,text,timestamptz,numeric,uuid,uuid,text)') IS NOT NULL,
                       to_regclass('spending_private.production_discord_replay') IS NOT NULL,
                       EXISTS (SELECT FROM public.users u JOIN auth.users a ON a.id=u.id
                           WHERE u.discord_user_id IS NOT NULL AND EXISTS (
                               SELECT FROM public.categories c WHERE c.user_id=u.id)),
                       EXISTS (SELECT FROM public.transactions WHERE source IS NULL
                           OR source NOT IN ('receipt','manual_text') OR discord_message_id IS NULL OR mongo_source_id IS NULL)
            """).fetchone()
            labels = (
                "server_version_num", "operator_has_role_creation", "operator_can_create_private",
                "operator_has_transactions_ownership", "rls_enabled_on_six_tables", "source_constraint_validated",
                "definer_role_exists", "writer_role_exists", "runtime_login_exists", "migration_03_function_exists",
                "migration_04_function_exists", "replay_table_exists", "some_auth_link_has_category",
                "legacy_provenance_conflict_exists",
            )
            for label, value in zip(labels, row, strict=True):
                report(f"Supabase {label}: {value}")
        finally:
            connection.execute("ROLLBACK")
    report("Supabase live read-only checks: PASS. Migration approval and exact configured owner binding still required.")


if __name__ == "__main__":
    STATUS.write_text("", encoding="utf-8")
    stage = "Atlas"
    try:
        verify_atlas()
        stage = "Supabase"
        verify_supabase()
    except OperationFailure as error:
        report(f"{stage} verification: FAIL (MongoDB server code {error.code}).")
    except psycopg.Error as error:
        message = str(error).casefold()
        kind = "authentication rejected" if "password authentication failed" in message else (error.sqlstate or "connection")
        report(f"{stage} verification: FAIL (PostgreSQL {kind}).")
    except (OSError, EOFError, KeyboardInterrupt, ValueError, GetPassWarning, subprocess.SubprocessError) as error:
        report(f"{stage} verification: FAIL ({type(error).__name__}).")
    except (RuntimeError, StoreError) as error:
        report(f"{stage} verification: FAIL ({error}).")
    else:
        report("Cloud checks finished. No migrations deployed and Production writes remain disabled.")
