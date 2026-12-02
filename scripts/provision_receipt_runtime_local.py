"""Configure receipt-only Atlas and PostgreSQL credentials with Windows DPAPI."""

import argparse
import os
from pathlib import Path
from secrets import token_urlsafe
from urllib.parse import quote

import psycopg
from psycopg import sql

from check_supabase_migration_readiness_local import hidden
from provision_postgres_runtime_approved_local import load_protected, protect
from test_supabase_production_connection import HOST, PORT, USER, find_ca
from services.mvp import StoreError
from services.production import PROJECT_REF
from services.production_queue import DATABASE, atlas_client, validate_atlas_uri
from services.production_receipt import RECEIPT_COLLECTION


LOGIN = "spending_receipt_runtime"
WRITER = "spending_receipt_writer"
SIGNATURE = "spending_private.promote_production_receipt(text,uuid,uuid,timestamptz,numeric,text,text,text,text,text)"


class ReceiptProvisionError(RuntimeError):
    """Messages contain fixed status text and allowlisted permission names only."""


def connect(user: str, password: str) -> psycopg.Connection:
    return psycopg.connect(
        host=HOST, port=PORT, dbname="postgres", user=user, password=password,
        sslmode="verify-full", sslrootcert=str(find_ca()), gssencmode="disable", connect_timeout=8,
    )


def configure_atlas(vault: Path, host: str) -> str:
    target = vault / "MONGODB_PROD_RECEIPT_URI.dpapi"
    pending = target.with_suffix(".pending.dpapi")
    if target.is_file():
        uri = load_protected(target)
    elif pending.is_file():
        uri = load_protected(pending)
    else:
        password = os.environ.pop("MONEY_INSIGHT_ATLAS_RECEIPT_ENTRY", None)
        if password is None:
            password = hidden("Atlas password for money_insight_receipt_runtime: ")
        if not password.strip():
            raise ReceiptProvisionError("Atlas password input is empty. No Atlas connection was attempted.")
        uri = f"mongodb+srv://money_insight_receipt_runtime:{quote(password, safe='')}@{host}/?authSource=admin"
    try:
        validate_atlas_uri(uri, host)
    except StoreError:
        raise ReceiptProvisionError("Atlas connection format did not match the pinned Production configuration.") from None
    with atlas_client(uri) as client:
        privileges = client.admin.command("connectionStatus", showPrivileges=True)["authInfo"]["authenticatedUserPrivileges"]
        resource = {"db": DATABASE, "collection": RECEIPT_COLLECTION}
        if not target.is_file() and not pending.is_file():
            with pending.open("xb") as output:
                output.write(protect(uri))
        expected = {"find", "insert", "update"}
        actual = {action for entry in privileges if entry["resource"] == resource for action in entry["actions"]}
        missing = ", ".join(sorted(expected - actual)) or "none"
        extra = len(actual - expected)
        other = sum(entry["resource"] != resource for entry in privileges)
        if missing != "none" or extra or other:
            raise ReceiptProvisionError(
                f"Atlas receipt role: missing actions on receipt collection: {missing}; "
                f"extra actions on receipt collection: {extra}; out-of-scope grants: {other}."
            )
        client[DATABASE][RECEIPT_COLLECTION].find_one({}, {"_id": 1})
    if not target.is_file():
        pending.rename(target)
    print("PASS: Atlas receipt-only access verified and protected.", flush=True)
    return uri


def verify_postgres(password: str) -> None:
    with connect(f"{LOGIN}.{PROJECT_REF}", password) as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        connection.execute("SET LOCAL ROLE spending_receipt_writer")
        grants = connection.execute("""
            SELECT current_user = %s,
                   has_function_privilege(current_user, to_regprocedure(%s), 'EXECUTE'),
                   NOT has_any_column_privilege(current_user, 'public.transactions', 'SELECT,INSERT,UPDATE'),
                   NOT has_table_privilege(current_user, 'public.transactions', 'DELETE,TRUNCATE'),
                   NOT has_schema_privilege(current_user, 'spending_private', 'CREATE'),
                   NOT pg_has_role(current_user, 'spending_receipt_owner', 'SET')
        """, (WRITER, SIGNATURE)).fetchone()
        if grants != (True, True, True, True, True, True):
            raise RuntimeError("PostgreSQL runtime permissions are outside the receipt scope.")


def configure_postgres(vault: Path) -> None:
    target = vault / "SUPABASE_PROD_RECEIPT_DB_PASSWORD.dpapi"
    pending = target.with_suffix(".pending.dpapi")
    if target.is_file():
        verify_postgres(load_protected(target))
        return
    if not pending.exists():
        with pending.open("xb") as output:
            output.write(protect(token_urlsafe(42)))
    password = load_protected(pending)
    try:
        verify_postgres(password)
    except psycopg.OperationalError:
        operator = os.environ.pop("MONEY_INSIGHT_RECEIPT_PG_OPERATOR", None)
        if operator is None:
            operator = hidden("Supabase Production PostgreSQL operator password: ")
        if not operator.strip():
            raise ReceiptProvisionError("Supabase operator password input is empty.")
        try:
            operator_connection = connect(USER, operator)
        except psycopg.OperationalError as error:
            # libpq may omit SQLSTATE for authentication errors during startup.
            if error.sqlstate in {"28P01", "28000"} or "password authentication failed" in str(error).lower():
                raise ReceiptOperatorPasswordRejected from None
            raise
        with operator_connection as connection:
            exists, installed = connection.execute(
                "SELECT to_regrole(%s) IS NOT NULL,"
                "       has_function_privilege(%s, to_regprocedure(%s), 'EXECUTE')",
                (LOGIN, WRITER, SIGNATURE),
            ).fetchone()
            if exists or not installed:
                raise RuntimeError("Receipt migration missing or a different runtime login already exists.")
            connection.execute("""
                CREATE ROLE spending_receipt_runtime NOLOGIN NOINHERIT
                NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
            """)
            connection.execute("GRANT CONNECT ON DATABASE postgres TO spending_receipt_runtime")
            connection.execute("""
                GRANT spending_receipt_writer TO spending_receipt_runtime
                WITH ADMIN FALSE, INHERIT FALSE, SET TRUE
            """)
            verifier = connection.pgconn.encrypt_password(
                password.encode("ascii"), LOGIN.encode("ascii"), b"scram-sha-256",
            )
            connection.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(LOGIN), sql.Literal(verifier.decode("ascii")),
            ))
        verify_postgres(password)
    pending.rename(target)


class ReceiptOperatorPasswordRejected(Exception):
    pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres-only", action="store_true")
    args = parser.parse_args()
    base = Path(os.environ["LOCALAPPDATA"]) / "MoneyInsightRecovery"
    vault = base / "ReceiptRuntime"
    stage = "Atlas receipt runtime"
    try:
        vault.mkdir(exist_ok=True)
        if not args.postgres_only:
            host = (base / "AtlasRuntime" / "MONGODB_PROD_HOST").read_text(encoding="ascii").strip()
            configure_atlas(vault, host)
        stage = "Supabase receipt runtime"
        configure_postgres(vault)
    except ReceiptOperatorPasswordRejected:
        print("Supabase rejected the PostgreSQL operator credentials. No receipt was submitted.")
        return 31
    except psycopg.Error as error:
        print(f"{stage} failed (PostgreSQL {error.sqlstate or 'connection'}). No receipt was submitted.")
        return 1
    except ReceiptProvisionError as error:
        print(error)
        print("No receipt was submitted.")
        return 1
    except Exception as error:
        print(f"{stage} failed ({type(error).__name__}). No receipt was submitted.")
        return 1
    if args.postgres_only:
        print("PASS: Supabase receipt runtime configured. Atlas scope was not checked by this run.")
    else:
        print("PASS: Receipt runtime vault configured. No receipt was submitted.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
