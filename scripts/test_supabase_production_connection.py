"""Check the pinned Production PostgreSQL connection without saving credentials."""

from getpass import GetPassWarning, getpass
from hashlib import sha256
from pathlib import Path
import os
import socket
import ssl
import struct
import sys
import warnings

import psycopg


ROOT = Path(__file__).resolve().parents[1]
HOST = "aws-1-ap-northeast-1.pooler.supabase.com"
PORT = 5432
USER = "postgres.txghbdxapecqmddlwkhn"
CA_SHA256 = "700723581420dd1ac98fd7e9ac529f0ef210eadcaf87fc868a3ad7d114c2f3b7"


def find_ca() -> Path:
    locations = (ROOT / "certificate", ROOT, Path.home() / "Downloads")
    for directory in locations:
        for candidate in sorted(directory.glob("prod-ca-2021*.crt")):
            if sha256(candidate.read_bytes()).hexdigest() == CA_SHA256:
                return candidate.resolve()
    raise FileNotFoundError("No file matches the previously verified Supabase CA.")


def check_tls(ca: Path) -> None:
    context = ssl.create_default_context(cafile=str(ca))
    if context.cert_store_stats()["x509_ca"] < 1:
        raise ssl.SSLError("The pinned file does not contain a CA.")
    with socket.create_connection((HOST, PORT), timeout=8) as sock:
        sock.sendall(struct.pack("!II", 8, 80877103))
        if sock.recv(1) != b"S":
            raise ssl.SSLError("PostgreSQL did not negotiate TLS.")
        with context.wrap_socket(sock, server_hostname=HOST):
            pass


def diagnose(ca: Path, password: str) -> None:
    with psycopg.connect(
        host=HOST, hostaddr="", port=PORT, dbname="postgres", user=USER, password=password,
        sslmode="verify-full", sslrootcert=str(ca), gssencmode="disable",
        connect_timeout=8, autocommit=True,
    ) as connection:
        print("PostgreSQL Authentication: PASS", flush=True)
        connection.execute("BEGIN READ ONLY")
        try:
            mode, = connection.execute("SHOW transaction_read_only").fetchone()
            if mode != "on":
                raise RuntimeError("Read-only mode was not established.")
            value, = connection.execute("SELECT 1").fetchone()
            if value != 1:
                raise RuntimeError("Unexpected SELECT 1 result.")
            print(f"Connection Test: {value}\nRead-Only Mode: {mode}", flush=True)
            version, expected_user, public_usage, private_schema, transaction_read = connection.execute("""
                SELECT current_setting('server_version_num'),
                       current_user = split_part(%s, '.', 1),
                       has_schema_privilege(current_user, 'public', 'USAGE'),
                       to_regnamespace('spending_private') IS NOT NULL,
                       has_table_privilege(current_user, to_regclass('public.transactions'), 'SELECT')
                """, (USER,)).fetchone()
            print(f"Server version number: {version}; Expected database role: {expected_user}; "
                  f"Public schema usage: {public_usage}; Private schema exists: {private_schema}; "
                  f"Transactions SELECT privilege: {transaction_read}", flush=True)
        finally:
            connection.execute("ROLLBACK")


def main() -> int:
    try:
        ca = find_ca()
        print("CA Certificate: PASS", flush=True)
        check_tls(ca)
        print("Supabase TLS: PASS", flush=True)
        if "--tls-only" in sys.argv[1:]:
            return 0
        if not sys.stdin.isatty():
            raise RuntimeError("An interactive Windows terminal is required.")
        for key in tuple(os.environ):
            if key.startswith("PG"):
                del os.environ[key]
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            password = getpass("Existing Supabase database password (hidden): ")
        if not password:
            raise RuntimeError("No password entered.")
        diagnose(ca, password)
    except FileNotFoundError:
        print("SUPABASE CONNECTION: FAIL (pinned CA file not found)", flush=True)
    except ssl.SSLError:
        print("SUPABASE CONNECTION: FAIL (TLS or certificate validation)", flush=True)
    except psycopg.Error as error:
        state = error.sqlstate or ""
        message = str(error).casefold()
        if state.startswith("28") or "password authentication failed" in message:
            reason = "authentication rejected"
        elif "tenant" in message and "not found" in message:
            reason = "pooler tenant or role not found"
        elif "certificate" in message or "ssl" in message:
            reason = "TLS or certificate validation"
        else:
            reason = "database connection or read-only diagnostic error"
        print(f"SUPABASE CONNECTION: FAIL ({reason})", flush=True)
    except (GetPassWarning, EOFError, KeyboardInterrupt):
        print("SUPABASE CONNECTION: FAIL (hidden prompt interrupted or unavailable)", flush=True)
    except OSError:
        print("SUPABASE CONNECTION: FAIL (network or local file access)", flush=True)
    except RuntimeError as error:
        print(f"SUPABASE CONNECTION: FAIL ({error})", flush=True)
    else:
        print("SUPABASE CONNECTION: PASS", flush=True)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
