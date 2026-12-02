"""Provision the approved single runtime role and verify it without submitting expenses."""

from getpass import GetPassWarning
import os
from pathlib import Path
import secrets
import subprocess
import sys
from time import sleep

import psycopg
from psycopg import sql

from check_supabase_migration_readiness_local import ReadinessError, hidden
from deploy_migration_03_approved_local import require_workers_stopped
from preflight_migration_04_local import check_04
from test_supabase_production_connection import HOST, PORT, ROOT, USER, find_ca

sys.path.insert(0, str(ROOT))
from services.production import LOGIN, PROJECT_REF, WRITER, ProductionStore, writer_function_oids


STATUS = ROOT / ".local-archive" / "postgres-runtime-provision.log"
DENIED_ROLES = ("postgres", "spending_discord_expense_owner", "service_role")


def report(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as stream:
        stream.write(message + "\n")


def protect(password: str) -> bytes:
    command = (
        "$ErrorActionPreference='Stop'; [Console]::InputEncoding=[Text.Encoding]::UTF8; "
        "$s=[Console]::In.ReadToEnd(); "
        "ConvertTo-SecureString -String $s -AsPlainText -Force | ConvertFrom-SecureString"
    )
    encrypted = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        input=password.encode(), capture_output=True, check=True, timeout=15,
    ).stdout.strip()
    if len(encrypted) < 40 or any(byte not in b"0123456789abcdefABCDEF" for byte in encrypted):
        raise ReadinessError("DPAPI credential protection did not return valid output.")
    return encrypted


def effective_rights(connection: psycopg.Connection, role: str, wrapper: bool) -> None:
    wrapper_oid, original_oid = writer_function_oids(connection)
    result = connection.execute("""
        SELECT has_database_privilege(%s,current_database(),'CONNECT'),
               NOT has_database_privilege(%s,current_database(),'CREATE'),
               NOT has_schema_privilege(%s,'public','CREATE') AND NOT has_schema_privilege(%s,'spending_private','CREATE'),
               has_function_privilege(%s,%s::oid,'EXECUTE'),
               NOT has_function_privilege(%s,%s::oid,'EXECUTE'),
               NOT EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                   WHERE n.nspname IN ('public','spending_private') AND c.relkind IN ('r','p','v','m','f')
                   AND (has_any_column_privilege(%s,c.oid,'SELECT,INSERT,UPDATE,REFERENCES')
                        OR has_table_privilege(%s,c.oid,'DELETE,TRUNCATE,TRIGGER,MAINTAIN'))),
               NOT EXISTS (SELECT FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                   WHERE n.nspname IN ('public','spending_private') AND p.prokind IN ('f','p')
                   AND p.oid<>%s::oid AND has_function_privilege(%s,p.oid,'EXECUTE')
                   AND NOT (n.nspname='public' AND p.proname='rls_auto_enable' AND p.pronargs=0
                     AND p.prorettype='event_trigger'::regtype
                     AND EXISTS (SELECT FROM pg_event_trigger e WHERE e.evtfoid=p.oid))),
               NOT EXISTS (SELECT FROM pg_roles r WHERE r.rolname=ANY(%s) AND pg_has_role(%s,r.oid,'SET'))
    """, (role, role, role, role, role, wrapper_oid, role, original_oid, role, role, wrapper_oid, role,
          list(DENIED_ROLES), role)).fetchone()
    if result != (True, True, True, wrapper, True, True, True, True):
        raise ReadinessError("Effective database privileges exceed the reviewed scope or the wrapper grant is missing.")


def role_metadata(connection: psycopg.Connection) -> None:
    attributes = connection.execute("""
        SELECT rolcanlogin AND NOT (rolinherit OR rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
        FROM pg_roles WHERE rolname=%s
    """, (LOGIN,)).fetchone()
    memberships = connection.execute("""
        SELECT granted.rolname, m.set_option, m.inherit_option, m.admin_option
        FROM pg_auth_members m JOIN pg_roles granted ON granted.oid=m.roleid
        WHERE m.member=to_regrole(%s)
    """, (LOGIN,)).fetchall()
    if attributes != (True,) or memberships != [(WRITER, True, False, False)]:
        raise ReadinessError("Runtime attributes or role membership differ from approved values.")


def must_deny(connection: psycopg.Connection, statement: sql.Composable) -> None:
    connection.execute("SAVEPOINT denial_test")
    try:
        connection.execute(statement)
    except psycopg.errors.InsufficientPrivilege:
        connection.execute("ROLLBACK TO SAVEPOINT denial_test")
    else:
        connection.execute("ROLLBACK TO SAVEPOINT denial_test")
        raise ReadinessError("A direct table read or unauthorized role switch was unexpectedly permitted.")
    finally:
        connection.execute("RELEASE SAVEPOINT denial_test")


def connect(user: str, password: str, ca: Path):
    return psycopg.connect(host=HOST, hostaddr="", port=PORT, dbname="postgres", user=user,
                           password=password, sslmode="verify-full", sslrootcert=str(ca),
                           gssencmode="disable", connect_timeout=10, autocommit=True)


def load_protected(path: Path) -> str:
    command = (
        "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
        "$s=[Console]::In.ReadToEnd().Trim() | ConvertTo-SecureString; "
        "$p=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($s); "
        "try {[Console]::Out.Write([Runtime.InteropServices.Marshal]::PtrToStringBSTR($p))} "
        "finally {[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($p)}"
    )
    value = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                           input=path.read_bytes(), capture_output=True, check=True, timeout=15).stdout.decode("ascii")
    if not value:
        raise ReadinessError("DPAPI returned no runtime credential.")
    return value


def verify_login(credential: Path, ca: Path) -> None:
    password = load_protected(credential)
    for attempt in range(3):
        try:
            runtime = connect(f"{LOGIN}.{PROJECT_REF}", password, ca)
            break
        except psycopg.OperationalError as error:
            if attempt == 2 or "password authentication failed" not in str(error).casefold():
                raise
            sleep(8)
    del password
    report("Session Pooler TLS and runtime authentication: PASS.")
    with runtime:
        runtime.execute("BEGIN READ ONLY")
        try:
            role_metadata(runtime)
            for role, wrapper in ((LOGIN, False), (WRITER, True)):
                if wrapper:
                    runtime.execute("SET LOCAL ROLE spending_discord_expense_writer")
                if runtime.execute("SELECT current_user,session_user,current_setting('transaction_read_only')").fetchone() != (
                    role, LOGIN, "on"
                ):
                    raise ReadinessError("Actual runtime identity or read-only state failed verification.")
                effective_rights(runtime, role, wrapper)
                for table in ("users", "categories", "transactions"):
                    must_deny(runtime, sql.SQL("SELECT * FROM {} WHERE false").format(sql.Identifier("public", table)))
                for forbidden in DENIED_ROLES:
                    must_deny(runtime, sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(forbidden)))
            runtime.execute("RESET ROLE")
            ProductionStore.check_writer(runtime)
        finally:
            runtime.execute("ROLLBACK")
    report("POSTGRESQL RUNTIME WRITER: PASS. TLS login, role switch, wrapper and access denials verified.")


def main() -> None:
    STATUS.write_text("", encoding="utf-8")
    committed = False
    commit_attempted = False
    pending = None
    pending_created = False
    stage = "local inputs"
    try:
        vault = Path(sys.argv[1]).resolve(strict=True)
        if vault != (Path(os.environ["LOCALAPPDATA"]) / "MoneyInsightRecovery" / "PostgresRuntime").resolve(strict=True):
            raise ReadinessError("Use the approved private Windows secret directory.")
        target = vault / "SUPABASE_PROD_DB_PASSWORD.dpapi"
        pending = vault / "SUPABASE_PROD_DB_PASSWORD.pending.dpapi"
        if "--verify-existing" in sys.argv[2:]:
            stage = "existing login read-only verification"
            for key in tuple(os.environ):
                if key.upper().startswith("PG"):
                    del os.environ[key]
            verify_login(target, find_ca())
            return
        if target.exists() or pending.exists():
            raise ReadinessError("A runtime credential artifact already exists. Stop and reconcile it.")
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise ReadinessError("Visible interactive terminal required.")
        report("Approved scope: one PostgreSQL runtime login. No transaction ingestion.")
        operator = hidden("PRODUCTION POSTGRESQL OPERATOR PASSWORD (hidden): ")
        if not operator:
            raise ReadinessError("Password input empty; authentication not attempted.")
        for key in tuple(os.environ):
            if key.upper().startswith("PG"):
                del os.environ[key]
        require_workers_stopped()
        ca = find_ca()
        new_password = secrets.token_urlsafe(48)
        protected = protect(new_password)
        with pending.open("xb") as stream:
            pending_created = True
            stream.write(protected)
        stage = "operator role transaction"
        with connect(USER, operator, ca) as connection:
            del operator
            connection.execute("BEGIN")
            try:
                connection.execute("SET LOCAL lock_timeout='5s'")
                connection.execute("SET LOCAL statement_timeout='20s'")
                ready, = connection.execute("""
                    SELECT current_setting('server_version_num')::int=170012 AND to_regrole(%s) IS NULL
                      AND (SELECT rolcreaterole OR rolsuper FROM pg_roles WHERE rolname=current_user)
                      AND EXISTS (SELECT FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.roleid
                        JOIN pg_roles u ON u.oid=m.member WHERE r.rolname=%s AND u.rolname=current_user AND m.admin_option)
                      AND (SELECT count(*)=6 FROM pg_class WHERE relnamespace='public'::regnamespace
                          AND relrowsecurity AND relname IN ('users','categories','transactions',
                              'daily_summaries','spending_insights','report_rebuild_state'))
                """, (LOGIN, WRITER)).fetchone()
                if not ready:
                    raise ReadinessError("Production role prerequisites or RLS changed.")
                check_04(connection)
                effective_rights(connection, WRITER, wrapper=True)
                connection.execute("""
                    CREATE ROLE spending_discord_bot_prod NOLOGIN NOINHERIT
                        NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
                """)
                connection.execute("GRANT CONNECT ON DATABASE postgres TO spending_discord_bot_prod")
                connection.execute("""
                    GRANT spending_discord_expense_writer TO spending_discord_bot_prod
                    WITH ADMIN FALSE, INHERIT FALSE, SET TRUE
                """)
                verifier = connection.pgconn.encrypt_password(new_password.encode("ascii"), LOGIN.encode("ascii"), b"scram-sha-256")
                if not verifier.startswith(b"SCRAM-SHA-256$"):
                    raise ReadinessError("Local SCRAM verifier generation failed.")
                connection.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(LOGIN), sql.Literal(verifier.decode("ascii"))))
                del verifier
                role_metadata(connection)
                effective_rights(connection, LOGIN, wrapper=False)
                effective_rights(connection, WRITER, wrapper=True)
                commit_attempted = True
                connection.execute("COMMIT")
                committed = True
            except BaseException:
                connection.execute("ROLLBACK")
                raise
        pending.rename(target)
        report("Runtime role creation committed; Windows DPAPI credential stored.")
        stage = "actual runtime authentication and read-only verification"
        del new_password
        verify_login(target, ca)
    except ReadinessError as error:
        report(f"POSTGRESQL RUNTIME WRITER: FAIL in {stage}. {error} Commit confirmed: {committed}.")
    except psycopg.Error as error:
        kind = "authentication rejected" if "password authentication failed" in str(error).casefold() else error.sqlstate or "connection"
        report(f"POSTGRESQL RUNTIME WRITER: FAIL in {stage} (PostgreSQL {kind}; commit confirmed: {committed}).")
    except (OSError, RuntimeError, ValueError, GetPassWarning, EOFError, KeyboardInterrupt, subprocess.SubprocessError) as error:
        report(f"POSTGRESQL RUNTIME WRITER: FAIL in {stage} ({type(error).__name__}; commit confirmed: {committed}).")
    finally:
        if pending_created and not commit_attempted and not target.exists():
            pending.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
