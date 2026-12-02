"""Preview or apply the narrowly scoped Production owner onboarding transaction."""

import argparse
from getpass import GetPassWarning
import json
import os
import sys
from uuid import UUID, uuid4

import psycopg

from check_supabase_migration_readiness_local import ReadinessError, hidden, parse_owner
from test_supabase_production_connection import HOST, PORT, ROOT, USER, find_ca


STATUS = ROOT / ".local-archive" / "production-owner-preview.log"
INITIAL_CATEGORY = "Food"


def report(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as result:
        result.write(message + "\n")


def prerequisites(connection: psycopg.Connection, *, expect_read_only: bool) -> None:
    flags = connection.execute(r"""
        SELECT current_setting('server_version_num')::int = 170012,
               current_setting('transaction_read_only') = 'on',
               (SELECT count(*)=6 FROM pg_class WHERE relnamespace='public'::regnamespace
                AND relrowsecurity AND relname IN ('users','categories','transactions',
                    'daily_summaries','spending_insights','report_rebuild_state')),
               EXISTS (SELECT FROM pg_constraint WHERE conrelid='public.users'::regclass
                   AND confrelid='auth.users'::regclass AND convalidated
                   AND pg_get_constraintdef(oid) LIKE 'FOREIGN KEY (id)%'),
               EXISTS (SELECT FROM pg_constraint WHERE conrelid='public.categories'::regclass
                   AND confrelid='public.users'::regclass AND convalidated
                   AND pg_get_constraintdef(oid) LIKE 'FOREIGN KEY (user_id)%'),
               EXISTS (SELECT FROM pg_constraint WHERE conrelid='public.users'::regclass
                   AND contype='u' AND pg_get_constraintdef(oid)='UNIQUE (discord_user_id)'),
               EXISTS (SELECT FROM pg_index WHERE indexrelid=to_regclass('public.categories_owner_name_idx')
                   AND indisunique AND indisvalid AND indpred IS NULL
                   AND pg_get_indexdef(indexrelid) LIKE '%(user_id, lower(name))'),
               (SELECT bool_and(has_table_privilege(current_user,'public.users', privilege))
                FROM unnest(ARRAY['SELECT','INSERT','UPDATE']) AS privilege),
               (SELECT bool_and(has_table_privilege(current_user,'public.categories', privilege))
                FROM unnest(ARRAY['SELECT','INSERT']) AS privilege),
               pg_has_role(current_user,'authenticated','SET'),
               (SELECT count(*)=2 FROM pg_policies WHERE schemaname='public'
                  AND (tablename,policyname) IN (('users','users_select_own'),
                                                   ('categories','categories_select_own'))
                  AND cmd='SELECT' AND roles=ARRAY['authenticated']::name[]
                  AND regexp_replace(qual,'\s+','','g') =
                      CASE WHEN tablename='users' THEN '(id=(SELECTauth.uid()ASuid))'
                           ELSE '(user_id=(SELECTauth.uid()ASuid))' END),
               NOT EXISTS (SELECT FROM pg_trigger WHERE tgrelid IN
                  ('public.users'::regclass,'public.categories'::regclass)
                  AND NOT tgisinternal AND tgenabled <> 'D')
    """).fetchone()
    if flags is None or flags[1] != expect_read_only:
        raise ReadinessError("Expected transaction mode was not established.")
    labels = (
        "PostgreSQL 17.12", "Application RLS", "Profile Auth foreign key", "Category owner foreign key",
        "Unique Discord binding", "Unique category name per owner", "Operator profile privileges",
        "Operator category privileges", "Operator can assume authenticated role", "Owner read policies",
        "No custom triggers on the two destination tables",
    )
    for label, passed in zip(labels, (flags[0], *flags[2:]), strict=True):
        if not passed:
            raise ReadinessError(f"Prerequisite failed: {label}.")


def inspect_owner(connection: psycopg.Connection, owner: UUID, discord_id: str, *, lock: bool) -> tuple[str, int]:
    auth_query = "SELECT email_confirmed_at IS NOT NULL FROM auth.users WHERE id=%s"
    if lock:
        auth_query += " FOR SHARE"
    auth = connection.execute(auth_query, (owner,)).fetchone()
    if auth != (True,):
        raise ReadinessError("The selected Production Auth account is missing or unconfirmed.")
    claimed, = connection.execute(
        "SELECT EXISTS (SELECT FROM public.users WHERE discord_user_id=%s AND id<>%s)",
        (discord_id, owner),
    ).fetchone()
    if claimed:
        raise ReadinessError("The Discord ID belongs to another profile.")
    profile = connection.execute("SELECT discord_user_id FROM public.users WHERE id=%s", (owner,)).fetchone()
    if profile and profile[0] is not None and profile[0] != discord_id:
        raise ReadinessError("The selected profile already has a different Discord binding.")
    matches, = connection.execute(
        "SELECT count(*) FROM public.categories WHERE user_id=%s AND lower(name)=lower(%s)",
        (owner, INITIAL_CATEGORY),
    ).fetchone()
    if matches not in (0, 1):
        raise ReadinessError("The selected owner has conflicting initial categories.")
    return ("create profile and link" if not profile else "link empty profile" if profile[0] is None
            else "keep verified link", matches)


def check_isolation(connection: psycopg.Connection, owner: UUID) -> None:
    connection.execute("SET LOCAL ROLE authenticated")
    for identity, expected in ((owner, 1), (uuid4(), 0)):
        connection.execute(
            "SELECT set_config('request.jwt.claim.sub', %s, true), set_config('request.jwt.claims', %s, true)",
            (str(identity), json.dumps({"sub": str(identity), "role": "authenticated"})),
        )
        values = connection.execute("""
            SELECT (SELECT count(*) FROM public.users WHERE id=%s),
                   (SELECT count(*) FROM public.categories WHERE user_id=%s AND lower(name)=lower(%s))
        """, (owner, owner, INITIAL_CATEGORY)).fetchone()
        if values != (expected, expected):
            raise ReadinessError("Owner isolation or expected owner visibility failed.")
    connection.execute("RESET ROLE")


def execute(connection: psycopg.Connection, owner: UUID, discord_id: str, *, apply: bool) -> None:
    connection.execute("BEGIN ISOLATION LEVEL SERIALIZABLE" + ("" if apply else " READ ONLY"))
    try:
        connection.execute("SET LOCAL lock_timeout='5s'")
        connection.execute("SET LOCAL statement_timeout='20s'")
        prerequisites(connection, expect_read_only=not apply)
        profile, categories = inspect_owner(connection, owner, discord_id, lock=apply)
        report(f"Verified confirmed Auth account and no conflicting Discord binding. Profile: {profile}.")
        report(f"Initial categories to insert: {1 - categories} ({INITIAL_CATEGORY}).")
        if apply:
            if (profile, categories) != ("create profile and link", 0):
                raise ReadinessError("Current state differs from the approved preview. No rows were changed.")
            profile_insert = connection.execute("""
                INSERT INTO public.users(id, discord_user_id) VALUES (%s,%s)
            """, (owner, discord_id))
            category_insert = connection.execute("""
                INSERT INTO public.categories(user_id,name) VALUES (%s,%s)
            """, (owner, INITIAL_CATEGORY))
            if (profile_insert.rowcount, category_insert.rowcount) != (1, 1):
                raise ReadinessError("Expected exactly one new profile and one new category.")
            if inspect_owner(connection, owner, discord_id, lock=False) != ("keep verified link", 1):
                raise ReadinessError("Profile or category postcondition failed.")
            check_isolation(connection, owner)
            connection.execute("COMMIT")
        else:
            connection.execute("ROLLBACK")
    except BaseException:
        connection.execute("ROLLBACK")
        raise
    if apply:
        connection.execute("BEGIN READ ONLY")
        try:
            if inspect_owner(connection, owner, discord_id, lock=False) != ("keep verified link", 1):
                raise ReadinessError("Committed state could not be verified.")
            check_isolation(connection, owner)
        finally:
            connection.execute("ROLLBACK")
        report("OWNER ONBOARDING: COMMITTED AND VERIFIED.")
    else:
        report("OWNER ONBOARDING PREVIEW COMPLETE. No Production changes made.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply-after-approval", action="store_true")
    args = parser.parse_args()
    STATUS.write_text("", encoding="utf-8")
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise ReadinessError("Use the visible local PowerShell window.")
        report("Waiting for hidden Production password and owner identifiers.")
        password = hidden("PRODUCTION POSTGRESQL PASSWORD (hidden): ")
        if not password:
            raise ReadinessError("No password entered; authentication not attempted.")
        mapping = parse_owner(hidden("DISCORD USER ID (hidden): ").strip(),
                              hidden("SUPABASE AUTH USER UID (hidden): ").strip())
        if not mapping:
            raise ReadinessError("Both private identifiers are required.")
        discord_id, owner = mapping
        for key in tuple(os.environ):
            if key.upper().startswith("PG"):
                del os.environ[key]
        with psycopg.connect(host=HOST, hostaddr="", port=PORT, dbname="postgres", user=USER,
                             password=password, sslmode="verify-full", sslrootcert=str(find_ca()),
                             gssencmode="disable", connect_timeout=10, autocommit=True) as connection:
            del password
            report("Production TLS and authentication: PASS.")
            execute(connection, owner, discord_id, apply=args.apply_after_approval)
    except ReadinessError as error:
        report(f"OWNER ONBOARDING STOPPED: {error}")
    except psycopg.Error as error:
        message = str(error).casefold()
        category = "authentication rejected" if "password authentication failed" in message else error.sqlstate or "connection"
        report(f"OWNER ONBOARDING STOPPED: PostgreSQL {category}.")
    except (GetPassWarning, OSError, EOFError, KeyboardInterrupt) as error:
        report(f"OWNER ONBOARDING STOPPED: {type(error).__name__}.")


if __name__ == "__main__":
    main()
