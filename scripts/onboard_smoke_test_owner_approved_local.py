"""Apply the approved TEST-only owner onboarding via a visible local terminal."""

import json
import os
import re
import sys
from uuid import UUID

import psycopg

from verify_smoke_test_owner_local import (
    API_URL, HOST, PORT, PROJECT_REF, ROOT, USER, ProductionReader, ReadinessError,
    ask, ask_discord, ask_uuid, auth_session, config, find_ca, inspect_pair,
)
from onboard_production_owner_local import inspect_owner, prerequisites

STATUS = ROOT / ".local-archive" / "smoke-test-owner-onboarding.log"


def report(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as log:
        log.write(message + "\n")


def main_snapshot(connection: psycopg.Connection, main_owner: UUID) -> tuple:
    return connection.execute("""
        SELECT
          (SELECT md5(to_jsonb(u)::text) FROM public.users u WHERE id = %(owner)s),
          (SELECT md5(COALESCE(jsonb_agg(to_jsonb(c) ORDER BY c.id)::text, '[]'))
           FROM public.categories c WHERE user_id = %(owner)s),
          (SELECT md5(COALESCE(jsonb_agg(to_jsonb(t) ORDER BY t.id)::text, '[]'))
           FROM public.transactions t WHERE user_id = %(owner)s)
    """, {"owner": main_owner}).fetchone()


def transactional_isolation(connection: psycopg.Connection, main_owner: UUID, test_owner: UUID) -> None:
    connection.execute("SET LOCAL ROLE authenticated")
    try:
        for current, other in ((main_owner, test_owner), (test_owner, main_owner)):
            connection.execute(
                "SELECT set_config('request.jwt.claim.sub', %s, true), set_config('request.jwt.claims', %s, true)",
                (str(current), json.dumps({"sub": str(current), "role": "authenticated"})),
            )
            visible = connection.execute("""
                SELECT EXISTS (SELECT FROM public.users WHERE id=%s),
                       EXISTS (SELECT FROM public.categories WHERE user_id=%s AND name='Food'),
                       EXISTS (SELECT FROM public.users WHERE id=%s),
                       EXISTS (SELECT FROM public.categories WHERE user_id=%s),
                       EXISTS (SELECT FROM public.transactions WHERE user_id=%s)
            """, (current, current, other, other, other)).fetchone()
            if visible != (True, True, False, False, False):
                raise ReadinessError("Transactional RLS check failed.")
    finally:
        connection.execute("RESET ROLE")


def verify_session(reader: ProductionReader, token: str, current: UUID, other: UUID) -> None:
    if UUID(reader.request("/auth/v1/user", token)["id"]) != current:
        raise ReadinessError("Auth session identity changed.")
    if len(reader.rows("users", token, {"select": "id", "id": f"eq.{current}"})) != 1:
        raise ReadinessError("Own profile was not visible.")
    if not reader.rows("categories", token, {"select": "id", "user_id": f"eq.{current}", "name": "eq.Food"}):
        raise ReadinessError("Own Food category was not visible.")
    for table, column in (("users", "id"), ("categories", "user_id"), ("transactions", "user_id")):
        if reader.rows(table, token, {"select": "id", column: f"eq.{other}"}):
            raise ReadinessError("Cross-owner records were unexpectedly visible.")


def main() -> int:
    committed = False
    committing = False
    STATUS.write_text("", encoding="utf-8")
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise ReadinessError("Use the visible PowerShell window.")
        attempts: dict[str, int] = {}
        discord_id, test_owner = ask_discord(attempts), ask_uuid(attempts)
        key = config().get("SUPABASE_PROD_PUBLISHABLE_KEY", "").strip()
        valid_key = lambda value: bool(re.fullmatch(r"sb_publishable_[A-Za-z0-9_-]+", value))
        if not valid_key(key):
            key = ask(attempts, "PRODUCTION SUPABASE PUBLISHABLE KEY", valid_key, "Use the Production publishable key.")
        reader = ProductionReader({"SUPABASE_PROD_PROJECT_REF": PROJECT_REF,
                                   "SUPABASE_PROD_URL": API_URL, "SUPABASE_PROD_PUBLISHABLE_KEY": key})
        test_token, actual_test = auth_session(reader, "TEST", attempts)
        main_token, main_owner = auth_session(reader, "MAIN", attempts)
        if actual_test != test_owner or main_owner == test_owner:
            raise ReadinessError("Distinct MAIN and TEST identities or TEST UUID match failed.")
        report("Independent Auth sessions: PASS.")
        password = ask(attempts, "PRODUCTION POSTGRESQL OPERATOR PASSWORD", bool,
                       "Enter the operator password.", strip=False)
        for key_name in tuple(os.environ):
            if key_name.upper().startswith("PG"):
                del os.environ[key_name]
        with psycopg.connect(host=HOST, hostaddr="", port=PORT, dbname="postgres", user=USER,
                             password=password, sslmode="verify-full", sslrootcert=str(find_ca()),
                             gssencmode="disable", connect_timeout=10, autocommit=True) as connection:
            del password
            if inspect_pair(connection, main_owner, test_owner, discord_id) is not None:
                raise ReadinessError("Read-only verification of the MAIN or TEST mapping failed.")
            verify_session(reader, main_token, main_owner, test_owner)
            connection.execute("BEGIN ISOLATION LEVEL SERIALIZABLE")
            try:
                connection.execute("SET LOCAL lock_timeout='5s'")
                connection.execute("SET LOCAL statement_timeout='20s'")
                prerequisites(connection, expect_read_only=False)
                main_link = connection.execute(
                    "SELECT discord_user_id FROM public.users WHERE id=%s FOR SHARE", (main_owner,)
                ).fetchone()
                if not main_link or not main_link[0] or main_link[0] == discord_id:
                    raise ReadinessError("Existing MAIN binding could not be verified.")
                before = main_snapshot(connection, main_owner)
                if inspect_owner(connection, test_owner, discord_id, lock=True) != ("create profile and link", 0):
                    raise ReadinessError("TEST profile or category state differs from the approved plan.")
                profile = connection.execute(
                    "INSERT INTO public.users(id,discord_user_id) VALUES (%s,%s)", (test_owner, discord_id)
                )
                category = connection.execute(
                    "INSERT INTO public.categories(user_id,name) VALUES (%s,'Food')", (test_owner,)
                )
                if (profile.rowcount, category.rowcount) != (1, 1):
                    raise ReadinessError("Expected exactly one new profile and category.")
                if inspect_owner(connection, test_owner, discord_id, lock=False) != ("keep verified link", 1):
                    raise ReadinessError("Inserted profile, binding or category failed verification.")
                transactional_isolation(connection, main_owner, test_owner)
                if main_snapshot(connection, main_owner) != before:
                    raise ReadinessError("MAIN data changed during the onboarding transaction.")
                committing = True
                connection.execute("COMMIT")
                committed = True
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            report("TEST profile, Discord binding and Food category: COMMITTED.")
            connection.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            try:
                prerequisites(connection, expect_read_only=True)
                if (main_snapshot(connection, main_owner) != before
                        or inspect_owner(connection, test_owner, discord_id, lock=False) != ("keep verified link", 1)):
                    raise ReadinessError("Post-commit read-only verification failed.")
            finally:
                connection.execute("ROLLBACK")
        verify_session(reader, main_token, main_owner, test_owner)
        verify_session(reader, test_token, test_owner, main_owner)
        report("Fresh read-only checks and bidirectional RLS with two real Auth sessions: PASS.")
        report("TEST OWNER ONBOARDING: PASS.")
        return 0
    except (Exception, KeyboardInterrupt) as error:
        phase = "committed, verify separately" if committed else "commit outcome requires read-only check" if committing else "no commit attempted"
        detail = str(error) if isinstance(error, ReadinessError) else type(error).__name__
        report(f"TEST OWNER ONBOARDING: FAIL. {phase}. {detail}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
