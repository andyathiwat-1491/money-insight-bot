"""Rehearse SQL migrations and recovery on a fresh, synthetic PostgreSQL 17 cluster."""

import argparse
import os
from pathlib import Path
import secrets
import socket
import subprocess
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "database" / "supabase"
TESTS = ROOT / "tests" / "database"
BOOTSTRAP = """
CREATE ROLE anon NOLOGIN;
CREATE ROLE authenticated NOLOGIN;
CREATE ROLE authenticator NOLOGIN NOINHERIT;
CREATE ROLE service_role NOLOGIN BYPASSRLS;
CREATE ROLE rehearsal_deployer NOLOGIN CREATEROLE NOINHERIT;
ALTER DATABASE postgres OWNER TO rehearsal_deployer;
CREATE SCHEMA auth AUTHORIZATION rehearsal_deployer;
SET ROLE rehearsal_deployer;
CREATE TABLE auth.users (id uuid PRIMARY KEY, email text);
CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS $$
    SELECT coalesce(nullif(current_setting('request.jwt.claim.sub', true), ''),
                    nullif(current_setting('request.jwt.claims', true), '')::jsonb->>'sub')::uuid
$$;
GRANT USAGE ON SCHEMA auth TO anon, authenticated, service_role;
RESET ROLE;
"""


def rehearse(bin_dir: Path, work: Path) -> None:
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("PG")}
    suffix = ".exe" if os.name == "nt" else ""

    def run(program: str, *args: str, **options: object) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(bin_dir / (program + suffix)), *args],
            check=True, env=env, text=True, **options,
        )

    version = run("postgres", "--version", capture_output=True).stdout.strip()
    if not version.startswith("postgres (PostgreSQL) 17."):
        raise SystemExit("PostgreSQL 17 binaries are required.")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = str(listener.getsockname()[1])

    data = work / "data"
    password_file = work / "bootstrap-password"
    env["PGPASSWORD"] = secrets.token_urlsafe(32)
    password_file.write_text(env["PGPASSWORD"] + "\n", encoding="ascii")
    run("initdb", "-D", str(data), "-U", "postgres", "--encoding=UTF8",
        "--locale=C", "--auth=scram-sha-256", "--pwfile", str(password_file),
        capture_output=True)
    password_file.unlink()
    connection = ("-h", "127.0.0.1", "-p", port, "-U", "postgres")

    def sql(*args: str, database: str = "postgres") -> str:
        return run("psql", "-X", "-qAt", "-w", "-v", "ON_ERROR_STOP=1",
                   *connection, "-d", database, *args, capture_output=True).stdout.strip()

    started = False
    try:
        with (work / "pg-ctl.log").open("w", encoding="utf-8") as control_log:
            run("pg_ctl", "-D", str(data), "-l", str(work / "server.log"), "-w",
                "-o", f"-h 127.0.0.1 -p {port} -c unix_socket_directories=",
                "start", stdout=control_log, stderr=subprocess.STDOUT)
        started = True
        if not sql("-c", "SHOW server_version_num").startswith("170"):
            raise RuntimeError("Unexpected server version.")
        sql("-c", BOOTSTRAP)
        for migration in (
            SCHEMA / "01_schema.sql", SCHEMA / "02_row_level_security.sql",
            SCHEMA / "migrations" / "03_discord_slash_expense.sql",
            SCHEMA / "migrations" / "04_production_discord_replay.sql",
        ):
            sql("-c", "SET SESSION AUTHORIZATION rehearsal_deployer", "-f", str(migration))
            print(f"PASS: {migration.name}", flush=True)

        audit = TESTS / "check_production_privileges.sql"
        for name in ("test_rls.sql", "test_refund_integrity.sql",
                     "test_production_discord_replay.sql", audit.name):
            sql("-f", str(TESTS / name))
            print(f"PASS: {name}", flush=True)

        fixture = "INSERT INTO auth.users VALUES ('00000000-0000-4000-8000-000000000071', 'restore@example.invalid')"
        sql("-c", fixture)
        archive = work / "synthetic.dump"
        run("pg_dump", *connection, "-w", "-Fc", "-f", str(archive), "postgres")
        sql("-c", "CREATE DATABASE rehearsal_restore OWNER rehearsal_deployer TEMPLATE template0")
        run("pg_restore", *connection, "-w", "--exit-on-error", "--single-transaction",
            "-d", "rehearsal_restore", str(archive), capture_output=True)
        if sql("-c", "SELECT count(*) FROM auth.users", database="rehearsal_restore") != "1":
            raise RuntimeError("Restore did not retain exactly the synthetic backup fixture.")
        for path in (audit, TESTS / "test_production_discord_replay.sql"):
            sql("-f", str(path), database="rehearsal_restore")
        print(f"PASS: synthetic dump restored and rechecked on {version}")
    finally:
        if started or (data / "postmaster.pid").exists():
            run("pg_ctl", "-D", str(data), "-m", "fast", "-w", "stop", capture_output=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bin_dir", type=Path, help="Directory containing PostgreSQL 17 binaries")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="money-insight-pg17-") as directory:
        try:
            rehearse(args.bin_dir.resolve(strict=True), Path(directory))
        except subprocess.CalledProcessError as error:
            raise SystemExit(error.stderr or str(error)) from None


if __name__ == "__main__":
    main()
