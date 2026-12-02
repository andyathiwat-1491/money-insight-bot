"""Dump the application schemas and verify them on disposable PostgreSQL 17."""

import argparse
from collections.abc import Callable
from getpass import GetPassWarning, getpass
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import warnings

import psycopg
from psycopg import sql

from test_supabase_production_connection import HOST, PORT, ROOT, USER, check_tls, find_ca


SCHEMAS = ("public", "spending_private")
STATUS = ROOT / ".local-archive" / "supabase-backup-direct-console.log"
CATALOG = """
SELECT 'relation', n.nspname, c.relname,
       concat_ws('|', c.relkind, c.relrowsecurity, c.relforcerowsecurity,
                 pg_get_userbyid(c.relowner), c.relacl::text,
                 CASE WHEN c.relkind IN ('i','I') THEN pg_get_indexdef(c.oid) END)
FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
WHERE n.nspname = ANY(%s)
UNION ALL
SELECT 'constraint', n.nspname, c.relname || '.' || k.conname, pg_get_constraintdef(k.oid)
FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname = ANY(%s)
UNION ALL
SELECT 'function', n.nspname, p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')',
       concat_ws('|', pg_get_functiondef(p.oid), pg_get_userbyid(p.proowner), p.proacl::text)
FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
WHERE n.nspname = ANY(%s) AND p.prokind IN ('f','p')
UNION ALL
SELECT 'policy', schemaname, tablename || '.' || policyname, to_jsonb(p)::text
FROM pg_policies p WHERE schemaname = ANY(%s)
ORDER BY 1,2,3,4
"""


def report(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as stream:
        stream.write(message + "\n")


def inventory(connection: psycopg.Connection) -> tuple[list, dict]:
    rows = connection.execute(CATALOG, (list(SCHEMAS),) * 4).fetchall()
    counts = {}
    for kind, schema, name, detail in rows:
        if kind == "relation" and detail.split("|", 1)[0] in ("r", "p"):
            counts[schema, name], = connection.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(schema, name))
            ).fetchone()
    return rows, counts


def verify(
    tools: Path, recovery: Path, password: str, ca: Path,
    *, snapshot_check: Callable[[psycopg.Connection], None] | None = None,
    restore_check: Callable[[psycopg.Connection], None] | None = None,
) -> Path:
    base_env = {key: value for key, value in os.environ.items() if not key.upper().startswith("PG")}

    def run(program: str, *args: str, env: dict | None = None, **kwargs: object) -> subprocess.CompletedProcess:
        return subprocess.run([str(tools / f"{program}.exe"), *args], check=True,
                              env=base_env if env is None else env, timeout=240, **kwargs)

    for tool in ("pg_dump", "pg_restore", "postgres"):
        if b" 17." not in run(tool, "--version", capture_output=True).stdout:
            raise RuntimeError("PostgreSQL 17 tools are required.")
    with TemporaryDirectory(prefix="verify-pg17-", dir=recovery) as directory:
        work = Path(directory)
        archive = work / "application.dump"
        remote_env = {**base_env, "PGPASSWORD": password, "PGSSLMODE": "verify-full",
                      "PGSSLROOTCERT": str(ca), "PGGSSENCMODE": "disable", "PGCONNECT_TIMEOUT": "10",
                      "PGOPTIONS": "-c default_transaction_read_only=on"}
        with psycopg.connect(host=HOST, hostaddr="", port=PORT, dbname="postgres", user=USER,
                             password=password, sslmode="verify-full", sslrootcert=str(ca),
                             gssencmode="disable", connect_timeout=10, autocommit=True) as source:
            report("Production PostgreSQL authentication: PASS")
            source.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            source.execute("SET LOCAL statement_timeout = '30s'")
            version = source.info.server_version
            if version // 10000 != 17:
                raise RuntimeError("Production is not PostgreSQL 17.")
            reference, = source.execute("SELECT pg_export_snapshot()").fetchone()
            expected, counts = inventory(source)
            if snapshot_check is not None:
                snapshot_check(source)
            if ("public", "users") not in counts or ("public", "transactions") not in counts:
                raise RuntimeError("Expected Production application tables are missing.")
            role_rows = source.execute("""
                SELECT rolname, rolbypassrls, rolinherit FROM pg_roles
                WHERE rolname !~ '^pg_' AND rolname <> 'postgres'
            """).fetchall()
            referenced_users = source.execute("SELECT id FROM public.users").fetchall()
            auth_uid, = source.execute("SELECT pg_get_functiondef('auth.uid()'::regprocedure)").fetchone()
            auth_owner, = source.execute("""
                SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname='auth'
            """).fetchone()
            auth_usage = source.execute("""
                SELECT rolname FROM pg_roles
                WHERE rolname !~ '^pg_' AND has_schema_privilege(rolname, 'auth', 'USAGE')
            """).fetchall()
            report("Production authentication, schema read and snapshot: PASS")
            run("pg_dump", "-w", "-h", HOST, "-p", str(PORT), "-U", USER, "-d", "postgres",
                "--format=custom", "--strict-names", "--schema=public", "--schema=spending_private",
                f"--snapshot={reference}", f"--file={archive}", env=remote_env, capture_output=True)
            source.execute("ROLLBACK")
        del remote_env["PGPASSWORD"]
        with archive.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        destination = recovery / f"application-{secrets.token_hex(8)}.dump"
        archive.replace(destination)
        destination.with_suffix(".sha256").write_text(f"{digest}\n", encoding="ascii")
        # Auth dependency IDs stay private and are required to reproduce the app-only restore.
        destination.with_suffix(".dependencies.json").write_text(json.dumps({
            "roles": role_rows, "auth_user_ids": [str(row[0]) for row in referenced_users],
            "auth_uid_definition": auth_uid, "auth_schema_owner": auth_owner, "auth_schema_usage": auth_usage,
            "expected_catalog": expected, "expected_counts": [[*key, value] for key, value in counts.items()],
        }), encoding="utf-8")
        report("Production logical dump: PASS")

        restore_archive(tools, recovery, destination, check=restore_check)
        return destination



def restore_archive(
    tools: Path, recovery: Path, destination: Path,
    *, check: Callable[[psycopg.Connection], None] | None = None,
) -> None:
    base_env = {key: value for key, value in os.environ.items() if not key.upper().startswith("PG")}
    with destination.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != destination.with_suffix(".sha256").read_text().strip():
            raise RuntimeError("Private archive checksum did not match.")
    dependencies = json.loads(destination.with_suffix(".dependencies.json").read_text(encoding="utf-8"))
    role_rows = dependencies["roles"]
    referenced_users = [(identifier,) for identifier in dependencies["auth_user_ids"]]
    auth_owner = dependencies["auth_schema_owner"]
    auth_uid = dependencies["auth_uid_definition"]
    auth_usage = dependencies["auth_schema_usage"]
    expected = [tuple(row) for row in dependencies["expected_catalog"]]
    counts = {(schema, table): count for schema, table, count in dependencies["expected_counts"]}

    def run(program: str, *args: str, env: dict | None = None, **kwargs: object) -> subprocess.CompletedProcess:
        return subprocess.run([str(tools / f"{program}.exe"), *args], check=True,
                              env=base_env if env is None else env, timeout=240, **kwargs)

    with TemporaryDirectory(prefix="restore-pg17-", dir=recovery) as directory:
        work = Path(directory)
        toc = run("pg_restore", "--list", str(destination), capture_output=True).stdout
        includes_public_schema = bool(re.search(rb"(?m)^\d+; \d+ \d+ SCHEMA - public(?: |\r?$)", toc))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        data = work / "data"
        local_password = secrets.token_urlsafe(32)
        pwfile = work / "password"
        pwfile.write_text(local_password + "\n", encoding="ascii")
        run("initdb", "-D", str(data), "-U", "postgres", "--encoding=UTF8", "--locale=C",
            "--auth=scram-sha-256", "--pwfile", str(pwfile), capture_output=True)
        pwfile.unlink()
        try:
            with (work / "control.log").open("w", encoding="utf-8") as control:
                run("pg_ctl", "-D", str(data), "-l", str(work / "server.log"), "-w", "-o",
                    f"-h 127.0.0.1 -p {port} -c unix_socket_directories=", "start",
                    stdout=control, stderr=subprocess.STDOUT)
            local_env = {**base_env, "PGPASSWORD": local_password}
            with psycopg.connect(host="127.0.0.1", port=port, user="postgres", dbname="postgres",
                                 password=local_password) as local:
                if includes_public_schema:
                    # Remove only the empty default schema on the newly initialized restore target.
                    local.execute("DROP SCHEMA public RESTRICT")
                for role, bypass, inherit in role_rows:
                    local.execute(sql.SQL("CREATE ROLE {} NOLOGIN {} {}").format(
                        sql.Identifier(role), sql.SQL("BYPASSRLS" if bypass else "NOBYPASSRLS"),
                        sql.SQL("INHERIT" if inherit else "NOINHERIT"),
                    ))
                local.execute(sql.SQL("CREATE SCHEMA auth AUTHORIZATION {}").format(sql.Identifier(auth_owner)))
                local.execute("CREATE TABLE auth.users(id uuid PRIMARY KEY)")
                with local.cursor() as cursor:
                    cursor.executemany("INSERT INTO auth.users VALUES (%s)", referenced_users)
                local.execute(auth_uid)
                for role, in auth_usage:
                    local.execute(sql.SQL("GRANT USAGE ON SCHEMA auth TO {}").format(sql.Identifier(role)))
            run("pg_restore", "-w", "-h", "127.0.0.1", "-p", str(port), "-U", "postgres", "-d", "postgres",
                "--exit-on-error", "--single-transaction", str(destination), env=local_env, capture_output=True)
            with psycopg.connect(host="127.0.0.1", port=port, user="postgres", dbname="postgres",
                                 password=local_password) as local:
                actual, restored_counts = inventory(local)
                if actual != expected or restored_counts != counts:
                    raise RuntimeError("Restored catalog or row counts differ from the Production snapshot.")
                if check is not None:
                    check(local)
        finally:
            if (data / "postmaster.pid").exists():
                run("pg_ctl", "-D", str(data), "-m", "fast", "-w", "stop", capture_output=True)

        report("Isolated restore, catalog, ACLs and row counts: PASS")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tools", type=Path)
    parser.add_argument("recovery", type=Path)
    parser.add_argument("--restore-existing", action="store_true")
    args = parser.parse_args()
    STATUS.write_text("", encoding="utf-8")
    try:
        recovery = args.recovery.resolve(strict=True)
        approved_parent = (Path(os.environ["LOCALAPPDATA"]) / "MoneyInsightRecovery").resolve(strict=True)
        if recovery.parent != approved_parent or recovery.is_relative_to(ROOT):
            raise RuntimeError("Use a protected recovery directory under local app data.")
        if args.restore_existing:
            archives = list(recovery.glob("application-*.dump"))
            if len(archives) != 1:
                raise RuntimeError("Expected exactly one private archive for restore.")
            restore_archive(args.tools.resolve(strict=True), recovery, archives[0])
            report("PRODUCTION BACKUP: PASS")
            return 0
        ca = find_ca()
        check_tls(ca)
        report("Production CA and TLS: PASS")
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise RuntimeError("A local terminal is required for password entry.")
        report("TYPE THE EXISTING PRODUCTION DATABASE PASSWORD IN THIS WINDOW, THEN PRESS ENTER.")
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            password = getpass("PRODUCTION DATABASE PASSWORD (input hidden): ")
        if not password:
            raise RuntimeError("Password input was empty; PostgreSQL authentication was not attempted.")
        for key in tuple(os.environ):
            if key.upper().startswith("PG"):
                del os.environ[key]
        verify(args.tools.resolve(strict=True), recovery, password, ca)
    except subprocess.CalledProcessError as error:
        tool = Path(error.cmd[0]).name
        details = (error.stderr or b"").decode(errors="replace").casefold()
        categories = [label for pattern, label in (
            ("already exists", "object already exists"), ("does not exist", "required object missing"),
            ("permission denied", "insufficient permissions"), ("not available", "dependency unavailable"),
            ("violates", "constraint violation"), ("collation", "collation"),
            ("invalid", "invalid configuration"), ("must be", "required role or setting"),
        ) if pattern in details]
        report(f"PRODUCTION BACKUP: FAIL ({tool} returned {error.returncode}; "
               f"{', '.join(categories) or 'unclassified tool error'})")
    except psycopg.Error as error:
        message = str(error).casefold()
        if "password authentication failed" in message or (error.sqlstate or "").startswith("28"):
            reason = "PostgreSQL authentication rejected"
        elif "certificate" in message or "tls" in message:
            reason = "PostgreSQL TLS verification failed"
        elif "timeout" in message or "timed out" in message:
            reason = "PostgreSQL connection timed out"
        elif "tenant" in message and "not found" in message:
            reason = "Session Pooler tenant or role not found"
        else:
            reason = f"PostgreSQL error {error.sqlstate or 'connection'}"
        report(f"PRODUCTION BACKUP: FAIL ({reason})")
    except RuntimeError as error:
        report(f"PRODUCTION BACKUP: FAIL ({error})")
    except (OSError, ValueError, KeyboardInterrupt, EOFError, GetPassWarning, subprocess.TimeoutExpired) as error:
        report(f"PRODUCTION BACKUP: FAIL ({type(error).__name__})")
    else:
        report("PRODUCTION BACKUP: PASS")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
