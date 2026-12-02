"""Verify a proposed Production smoke-test owner without writing database rows."""

import os
import re
import sys
from getpass import GetPassWarning
from typing import Callable
from urllib.error import HTTPError, URLError
from uuid import UUID

import psycopg

from onboard_production_owner_local import inspect_owner, prerequisites
from check_supabase_migration_readiness_local import ReadinessError, hidden
from test_supabase_production_connection import HOST, PORT, ROOT, USER, find_ca

sys.path.insert(0, str(ROOT))
from services.mvp import config
from services.production import API_URL, PROJECT_REF, ProductionReader

STATUS = ROOT / ".local-archive" / "smoke-test-owner-preview.log"


def report(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as log:
        log.write(message + "\n")


def ask(attempts: dict[str, int], field: str, valid: Callable[[str], bool],
        hint: str, *, strip: bool = True) -> str:
    while attempts.get(field, 0) < 3:
        attempts[field] = attempts.get(field, 0) + 1
        value = hidden(f"{field} (hidden, attempt {attempts[field]}/3): ")
        if strip:
            value = value.strip()
        if valid(value):
            return value
        print(hint, flush=True)
    raise ReadinessError(f"{field}: three attempts used.")


def uuid_format(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def auth_session(reader: ProductionReader, label: str, attempts: dict[str, int]) -> tuple[str, UUID]:
    def ask_email() -> str:
        return ask(attempts, f"{label} SUPABASE AUTH EMAIL",
                   lambda v: v.count("@") == 1 and all(v.split("@")) and not any(c.isspace() for c in v),
                   "Enter the email address for this account.")

    email = ask_email()
    while True:
        password = ask(attempts, f"{label} SUPABASE AUTH PASSWORD", bool,
                       "Enter the Auth password.", strip=False)
        try:
            reader.session_token = reader.login(email, password)
            token, owner = reader.authenticated_owner(0)
            return token, UUID(owner)
        except HTTPError as error:
            data = error.read(8192)
            if error.code != 400 or b'"invalid_credentials"' not in data:
                raise ReadinessError(f"{label} Auth service returned HTTP {error.code}; check account status.") from None
            if attempts[f"{label} SUPABASE AUTH PASSWORD"] == 3:
                raise ReadinessError(f"{label} SUPABASE AUTH PASSWORD: three attempts used; Auth rejected the credential pair.") from None
            print(f"{label} Auth rejected the email/password pair. Check which input needs correction.", flush=True)
            if input("Press E to correct email, or Enter to retry password: ").strip().lower() == "e":
                email = ask_email()
        finally:
            reader.session_token = ""


def auth_owner(reader: ProductionReader, label: str, attempts: dict[str, int]) -> UUID:
    return auth_session(reader, label, attempts)[1]


def ask_discord(attempts: dict[str, int]) -> str:
    return ask(attempts, "TEST DISCORD USER ID",
               lambda v: v.isascii() and v.isdecimal() and len(v) <= 20
               and not v.startswith("0") and int(v) < 2**64,
               "Use Copy User ID in Discord and enter digits only.")


def ask_uuid(attempts: dict[str, int]) -> UUID:
    return UUID(ask(attempts, "TEST SUPABASE AUTH UUID", uuid_format,
                    "Copy the TEST User UID from Production Authentication Users."))


def inspect_pair(connection: psycopg.Connection, main_owner: UUID, owner: UUID,
                 discord_id: str) -> str | None:
    connection.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
    try:
        connection.execute("SET LOCAL statement_timeout='12s'")
        prerequisites(connection, expect_read_only=True)
        main_link = connection.execute(
            "SELECT discord_user_id FROM public.users WHERE id=%s", (main_owner,)
        ).fetchone()
        if not main_link or not main_link[0]:
            return "main"
        if main_link[0] == discord_id:
            return "discord"
        claimed, = connection.execute(
            "SELECT EXISTS (SELECT FROM public.users WHERE discord_user_id=%s AND id<>%s)",
            (discord_id, owner),
        ).fetchone()
        if claimed:
            return "discord"
        if inspect_owner(connection, owner, discord_id, lock=False) != ("create profile and link", 0):
            raise ReadinessError("The verified TEST account already has a profile or Food category. Review the database state.")
        return None
    finally:
        connection.execute("ROLLBACK")


def main() -> int:
    STATUS.write_text("", encoding="utf-8")
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise ReadinessError("Use the visible PowerShell window.")
        attempts: dict[str, int] = {}
        discord_id, owner = ask_discord(attempts), ask_uuid(attempts)
        report("TEST identifier format: PASS.")
        settings = config()
        key = settings.get("SUPABASE_PROD_PUBLISHABLE_KEY", "").strip()
        if not re.fullmatch(r"sb_publishable_[A-Za-z0-9_-]+", key):
            key = ask(attempts, "PRODUCTION SUPABASE PUBLISHABLE KEY",
                      lambda v: bool(re.fullmatch(r"sb_publishable_[A-Za-z0-9_-]+", v)),
                      "Use the Production publishable key.")
        reader = ProductionReader({"SUPABASE_PROD_PROJECT_REF": PROJECT_REF,
                                   "SUPABASE_PROD_URL": API_URL,
                                   "SUPABASE_PROD_PUBLISHABLE_KEY": key})
        verified_test = auth_owner(reader, "TEST", attempts)
        while verified_test != owner:
            print("TEST UUID differs from the signed-in TEST account. Check the UUID and signed-in email.", flush=True)
            if input("Press E if the TEST account was wrong, or Enter to correct the UUID: ").strip().lower() == "e":
                verified_test = auth_owner(reader, "TEST", attempts)
            else:
                owner = ask_uuid(attempts)
        main_owner = auth_owner(reader, "MAIN", attempts)
        while main_owner == owner:
            print("MAIN credentials resolved to the TEST account. Enter credentials for the existing MAIN owner.", flush=True)
            main_owner = auth_owner(reader, "MAIN", attempts)
        report("Independent Auth sessions and TEST UUID match: PASS.")
        ca = find_ca()
        for key in tuple(os.environ):
            if key.upper().startswith("PG"):
                del os.environ[key]
        while True:
            password = ask(attempts, "PRODUCTION POSTGRESQL OPERATOR PASSWORD", bool,
                           "Enter the operator password.", strip=False)
            try:
                connection = psycopg.connect(host=HOST, hostaddr="", port=PORT, dbname="postgres", user=USER,
                                             password=password, sslmode="verify-full", sslrootcert=str(ca),
                                             gssencmode="disable", connect_timeout=10, autocommit=True)
            except psycopg.OperationalError as error:
                if error.sqlstate != "28P01" and "password authentication failed" not in str(error).casefold():
                    raise
                print("PostgreSQL rejected the operator password.", flush=True)
            else:
                break
            finally:
                del password
        with connection:
            while True:
                issue = inspect_pair(connection, main_owner, owner, discord_id)
                if issue is None:
                    break
                if issue == "discord":
                    print("TEST Discord ID is already bound. Enter the separate TEST Discord ID.", flush=True)
                    discord_id = ask_discord(attempts)
                else:
                    print("The signed-in MAIN account has no existing Discord binding.", flush=True)
                    if input("Press E to correct the MAIN account, or Enter to stop and review the mapping: ").strip().lower() != "e":
                        raise ReadinessError("Existing MAIN binding could not be verified.")
                    while True:
                        main_owner = auth_owner(reader, "MAIN", attempts)
                        if main_owner != owner:
                            break
                        print("MAIN credentials resolved to TEST. Enter the existing MAIN account.", flush=True)
        report("Confirmed TEST email, no conflicting identities, existing MAIN binding preserved: PASS.")
        report("Proposed change: one TEST profile with Discord binding, one Food category.")
        report("TEST OWNER PREFLIGHT: PASS. Await explicit approval. No database rows changed.")
        return 0
    except ReadinessError as error:
        report(f"TEST OWNER PREFLIGHT: FAIL. {error}")
    except (GetPassWarning, EOFError, KeyboardInterrupt, URLError, psycopg.Error, OSError, ValueError) as error:
        report(f"TEST OWNER PREFLIGHT: FAIL. Diagnostic category: {type(error).__name__}.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
