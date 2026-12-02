"""Read-only Production baseline for the isolated one-expense smoke test."""

import json
import argparse
import os
import sys
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from onboard_smoke_test_owner_approved_local import (
    API_URL, HOST, PORT, PROJECT_REF, ROOT, USER, ProductionReader, ReadinessError,
    ask, auth_session, config, find_ca, inspect_owner, prerequisites, verify_session, psycopg,
)
from verify_smoke_test_owner_local import ask_discord, uuid_format
from provision_postgres_runtime_approved_local import load_protected
from services.production import COLLECTION, DATABASE, ProductionStore, snowflake
from services.production_queue import atlas_client, validate_atlas_uri, verify_runtime

STATUS = ROOT / ".local-archive" / "smoke-baseline.log"


def report(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as output:
        output.write(message + "\n")


def expected_session(reader: ProductionReader, label: str, expected: UUID,
                     attempts: dict[str, int]) -> str:
    while True:
        token, actual = auth_session(reader, label, attempts)
        if actual == expected:
            return token
        if attempts[f"{label} SUPABASE AUTH EMAIL"] >= 3 or attempts[f"{label} SUPABASE AUTH PASSWORD"] >= 3:
            raise ReadinessError(f"{label} Auth account does not match the expected UUID after three attempts.")
        report(f"{label} Auth returned a different account. Re-enter only the {label} email and password.")


def operator_connection(password: str, ca: Path) -> psycopg.Connection:
    return psycopg.connect(host=HOST, hostaddr="", port=PORT, dbname="postgres", user=USER,
                           password=password, sslmode="verify-full", sslrootcert=str(ca),
                           gssencmode="disable", autocommit=True, connect_timeout=10)


def resolve_test_uuid(password: str, ca: Path, actor: str, copied_uuid: str) -> UUID:
    with operator_connection(password, ca) as connection:
        connection.execute("BEGIN READ ONLY")
        try:
            connection.execute("SET LOCAL statement_timeout='12s'")
            pair = connection.execute("""
                SELECT u.id, a.email_confirmed_at IS NOT NULL
                FROM public.users u JOIN auth.users a ON a.id=u.id
                WHERE u.discord_user_id=%s
            """, (actor,)).fetchall()
            if len(pair) != 1 or not pair[0][1]:
                raise ReadinessError("TEST Discord ID does not identify exactly one confirmed Production owner.")
            owner = pair[0][0]
            if inspect_owner(connection, owner, actor, lock=False) != ("keep verified link", 1):
                raise ReadinessError("The TEST binding or Food category is inconsistent.")
            if copied_uuid and UUID(copied_uuid) != owner:
                exists, = connection.execute(
                    "SELECT EXISTS (SELECT FROM auth.users WHERE id=%s)", (UUID(copied_uuid),)
                ).fetchone()
                report("Previously entered TEST UUID belongs to a different Production Auth account."
                       if exists else "Previously entered TEST UUID does not exist in Production Auth.")
            elif copied_uuid:
                report("Previously entered TEST UUID matches the existing Discord binding.")
            return owner
        finally:
            connection.execute("ROLLBACK")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-approved", action="store_true")
    parser.add_argument("--verify-completed", action="store_true")
    parser.add_argument("--resolve-test-uuid", action="store_true",
                        help="Resolve TEST from its existing Discord binding in read-only mode.")
    args = parser.parse_args()
    if args.verify_completed and args.run_approved:
        parser.error("Completed-event verification is read-only.")
    if args.resolve_test_uuid and args.run_approved:
        parser.error("Use the standalone read-only identity diagnostic or the approved run.")
    global STATUS
    approved_baseline = None
    if args.run_approved or args.verify_completed:
        previous = STATUS.read_text(encoding="utf-8")
        approved_baseline = next((line.split(": ", 1)[1].rstrip(".") for line in previous.splitlines()
                                  if line.startswith("MAIN baseline fingerprint for count and THB total: ")), None)
        if "SMOKE BASELINE: PASS." not in previous or not approved_baseline:
            print("The approved baseline is unavailable. Writes remain disabled.", flush=True)
            return 1
        STATUS = STATUS.with_name("smoke-approved-run.log" if args.run_approved else "smoke-release-readonly.log")
    STATUS.write_text("", encoding="utf-8")
    stage = "local configuration"
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise ReadinessError("Use the visible PowerShell terminal.")
        settings = config()
        if settings.get("SPENDING_PROD_WRITES_ENABLED", "disabled") != "disabled":
            raise ReadinessError("Production write gate must be disabled.")
        application = str(snowflake(settings, "DISCORD_PROD_APPLICATION_ID"))
        attempts: dict[str, int] = {}
        stage = "independent Auth sessions"
        key = settings.get("SUPABASE_PROD_PUBLISHABLE_KEY", "").strip()
        if not key.startswith("sb_publishable_"):
            key = ask(attempts, "PRODUCTION SUPABASE PUBLISHABLE KEY",
                      lambda value: value.startswith("sb_publishable_"), "Use the Production publishable key.")
        reader_settings = {"SUPABASE_PROD_PROJECT_REF": PROJECT_REF,
                           "SUPABASE_PROD_URL": API_URL, "SUPABASE_PROD_PUBLISHABLE_KEY": key}
        test_reader = ProductionReader(reader_settings)
        main_reader = ProductionReader(reader_settings)
        ca = find_ca()
        for name in tuple(os.environ):
            if name.upper().startswith("PG"):
                del os.environ[name]
        password = None
        verified_actor = None
        if args.resolve_test_uuid or args.run_approved or args.verify_completed:
            stage = "resolve TEST UUID from existing owner binding"
            verified_actor = ask_discord(attempts)
            copied_uuid = ""
            if args.resolve_test_uuid:
                copied_uuid = ask(attempts, "PREVIOUS TEST UUID (Enter to skip)",
                                  lambda value: not value or uuid_format(value),
                                  "Enter a valid UUID or leave this field blank.")
            password = ask(attempts, "PRODUCTION POSTGRESQL OPERATOR PASSWORD", bool,
                           "Enter the operator password.", strip=False)
            test_owner = resolve_test_uuid(password, ca, verified_actor, copied_uuid)
            report("Canonical TEST UUID resolved from existing confirmed owner mapping: PASS.")
        else:
            test_owner = UUID(ask(attempts, "EXPECTED TEST SUPABASE AUTH UUID", uuid_format,
                                  "Copy the TEST User UID from Production Auth Users."))
        stage = "independent Auth sessions"
        test_token = expected_session(test_reader, "TEST", test_owner, attempts)
        report("TEST authenticated account matches the expected UUID: PASS.")
        main_owner = UUID(ask(attempts, "EXPECTED MAIN SUPABASE AUTH UUID",
                              lambda value: uuid_format(value) and UUID(value) != test_owner,
                              "Enter a valid MAIN User UID distinct from TEST."))
        main_token = expected_session(main_reader, "MAIN", main_owner, attempts)
        if test_token == main_token:
            raise ReadinessError("The independent Auth clients returned the same token.")
        report("Independent MAIN and TEST Auth sessions match expected UUIDs: PASS.")
        verify_session(test_reader, test_token, test_owner, main_owner)
        verify_session(main_reader, main_token, main_owner, test_owner)
        test_categories = test_reader.categories(test_token, str(test_owner))
        if list(test_categories.values()) != ["Food"]:
            raise ReadinessError("TEST must have exactly one Food category.")
        report("Existing TEST Food and bidirectional live RLS: PASS.")
        stage = "PostgreSQL baseline and replay ledger"
        vault = Path(os.environ["LOCALAPPDATA"]) / "MoneyInsightRecovery"
        atlas = vault / "AtlasRuntime"
        uri = load_protected(atlas / "MONGODB_PROD_URI.dpapi")
        host = (atlas / "MONGODB_PROD_HOST").read_text(encoding="ascii").strip()
        validate_atlas_uri(uri, host)
        completed_event = None
        if args.verify_completed:
            stage = "completed Atlas event"
            with atlas_client(uri) as client:
                verify_runtime(client[DATABASE])
                events = list(client[DATABASE][COLLECTION].find({"owner": str(test_owner)}).limit(2))
                if len(events) != 1:
                    raise ReadinessError("Expected one retained TEST Atlas event.")
                completed_event = events[0]
                if (completed_event["status"], completed_event["amount"], completed_event["note"],
                    completed_event["application"], completed_event["actor"], completed_event["category"],
                    completed_event["_id"]) != (
                    "committed", "1.00", "PRODUCTION SMOKE TEST", application, verified_actor,
                    next(iter(test_categories)), f"{application}:{completed_event['interaction']}"
                ) or not completed_event.get("transaction_id"):
                    raise ReadinessError("The retained TEST event does not match the approved smoke scope.")
            report("Exact original Atlas event: one, committed; no TEST pending event.")
            stage = "PostgreSQL completed replay ledger and transaction"
        if password is None:
            password = ask(attempts, "PRODUCTION POSTGRESQL OPERATOR PASSWORD", bool,
                           "Enter the operator password.", strip=False)
        with operator_connection(password, ca) as connection:
            connection.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            try:
                connection.execute("SET LOCAL statement_timeout='12s'")
                prerequisites(connection, expect_read_only=True)
                links = dict(connection.execute(
                    "SELECT id,discord_user_id FROM public.users WHERE id IN (%s,%s)",
                    (main_owner, test_owner),
                ).fetchall())
                actor = links.get(test_owner)
                if not actor or not links.get(main_owner) or actor == links[main_owner]:
                    raise ReadinessError("Existing Discord bindings are missing or overlap.")
                if verified_actor is not None and actor != verified_actor:
                    raise ReadinessError("The TEST binding changed between read-only checks.")
                if inspect_owner(connection, test_owner, actor, lock=False) != ("keep verified link", 1):
                    raise ReadinessError("The TEST binding or Food category is inconsistent.")
                metrics = []
                for owner in (main_owner, test_owner):
                    metrics.append(connection.execute("""
                        SELECT count(*), COALESCE(sum(amount),0)
                        FROM public.transactions WHERE user_id=%s AND transaction_type='expense'
                        AND verification_status='verified' AND processing_status='processed' AND currency='THB'
                    """, (owner,)).fetchone())
                unsettled, = connection.execute("""
                    SELECT count(*) FROM spending_private.production_discord_replay
                    WHERE application_id=%s AND transaction_id IS NULL
                """, (application,)).fetchone()
                expected_test = (1, 1) if completed_event else (0, 0)
                if unsettled or metrics[1] != expected_test:
                    raise ReadinessError("Unsettled replay entries or unexpected TEST expense totals found.")
                if completed_event:
                    row = connection.execute("""
                        SELECT t.id, t.user_id, t.category_id, t.amount, t.currency,
                               t.transaction_type, t.verification_status, t.processing_status
                        FROM spending_private.production_discord_replay r
                        JOIN public.transactions t ON t.id=r.transaction_id
                        WHERE r.application_id=%s AND r.interaction_id=%s
                          AND t.discord_application_id=r.application_id AND t.discord_interaction_id=r.interaction_id
                    """, (application, completed_event["interaction"])).fetchall()
                    if row != [(UUID(completed_event["transaction_id"]), test_owner,
                                UUID(completed_event["category"]), 1, "THB", "expense", "verified", "processed")]:
                        raise ReadinessError("The exact ledger/transaction join does not match the Atlas event.")
                ledger_before, = connection.execute("""
                    SELECT count(*) FROM spending_private.production_discord_replay WHERE application_id=%s
                """, (application,)).fetchone()
            finally:
                connection.execute("ROLLBACK")
        if completed_event:
            if sha256(str(metrics[0]).encode()).hexdigest() != approved_baseline:
                raise ReadinessError("MAIN totals differ from the captured baseline.")
            report("Original replay entry and TEST transaction: one each, linked; MAIN baseline unchanged.")
            report("RELEASE READ-ONLY CHECK: PASS. No replay or Production writes performed.")
            return 0
        stage = "Atlas queue and restricted writer"
        with atlas_client(uri) as client:
            verify_runtime(client[DATABASE])
            if client[DATABASE][COLLECTION].find_one({"owner": str(test_owner)}, {"_id": 1}):
                raise ReadinessError("Existing TEST queue events need reconciliation.")
        runtime_password = load_protected(vault / "PostgresRuntime" / "SUPABASE_PROD_DB_PASSWORD.dpapi")
        store = ProductionStore({
            **settings, "SUPABASE_PROD_PUBLISHABLE_KEY": key, "SUPABASE_PROD_PROJECT_REF": PROJECT_REF,
            "SUPABASE_PROD_URL": API_URL, "SUPABASE_PROD_DB_HOST": HOST,
            "SUPABASE_PROD_DB_PASSWORD": runtime_password, "SUPABASE_PROD_DB_CA": str(ca),
            "SUPABASE_PROD_OWNER_UUID": str(test_owner), "SUPABASE_PROD_CATEGORY_IDS": json.dumps({"Food": next(iter(test_categories))}),
            "DISCORD_PROD_OWNER_ID": actor, "MONGODB_PROD_URI": uri, "MONGODB_PROD_HOST": host,
            "SPENDING_PROD_SMOKE_ONLY": "1",
        })
        if store.writes or not store.smoke_only:
            raise ReadinessError("The TEST-only smoke gate was not established in the disabled state.")
        store.preflight()
        report("Runtime credentials, empty TEST queue and no unsettled application ledger entries: PASS.")
        report(f"MAIN baseline fingerprint for count and THB total: {sha256(str(metrics[0]).encode()).hexdigest()}.")
        report("TEST baseline: 0 expenses, THB 0.00.")
        if args.run_approved:
            stage = "approved one-event execution"
            if sha256(str(metrics[0]).encode()).hexdigest() != approved_baseline:
                raise ReadinessError("MAIN baseline changed since approval.")
            from run_approved_smoke_local import run

            run(store, settings, test_reader, main_reader, test_token, main_token, main_owner, password, ca,
                metrics[0], ledger_before, report)
            return 0
        report("SMOKE BASELINE: PASS. Production writes disabled.")
        return 0
    except (Exception, KeyboardInterrupt) as error:
        detail = str(error) if isinstance(error, ReadinessError) else type(error).__name__
        label = "RELEASE READ-ONLY CHECK" if args.verify_completed else "SMOKE BASELINE"
        report(f"{label}: FAIL. {stage}. {detail}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
