"""Read-only Production role audit and dashboard verification with real Auth."""

from getpass import GetPassWarning
import os
import sys
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import psycopg
from streamlit.testing.v1 import AppTest

from check_supabase_migration_readiness_local import ReadinessError, hidden
from deploy_migration_03_approved_local import require_workers_stopped
from preflight_migration_04_local import check_04
from test_supabase_production_connection import HOST, PORT, ROOT, USER, find_ca

sys.path.insert(0, str(ROOT))
from services.production import API_URL, LOGIN, PROJECT_REF, SIGNATURE, WRITER, ProductionReader


WRITER_ONLY = "--writer-only" in sys.argv[1:]
DASHBOARD_ONLY = "--dashboard-only" in sys.argv[1:]
STATUS = ROOT / ".local-archive" / (
    "postgres-writer-recheck.log" if WRITER_ONLY else "production-dashboard-recheck.log" if DASHBOARD_ONLY
    else "postgres-writer-preflight.log"
)


def report(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as stream:
        stream.write(message + "\n")


def writer_audit() -> None:
    secret = hidden("PRODUCTION POSTGRESQL OPERATOR PASSWORD (hidden; Enter to skip): ")
    if not secret:
        report("Runtime writer preflight: NOT RUN (operator password not entered).")
        return
    for key in tuple(os.environ):
        if key.upper().startswith("PG"):
            del os.environ[key]
    require_workers_stopped()
    with psycopg.connect(host=HOST, hostaddr="", port=PORT, dbname="postgres", user=USER,
                         password=secret, sslmode="verify-full", sslrootcert=str(find_ca()),
                         gssencmode="disable", connect_timeout=10, autocommit=True) as connection:
        del secret
        connection.execute("BEGIN READ ONLY")
        try:
            connection.execute("SET LOCAL statement_timeout='15s'")
            check_04(connection)
            values = connection.execute("""
                SELECT current_setting('server_version_num')::int=170012,
                       (SELECT rolcreaterole OR rolsuper FROM pg_roles WHERE rolname=current_user),
                       to_regrole(%s) IS NULL,
                       (SELECT count(*)=2 FROM pg_roles
                           WHERE rolname IN (%s,'spending_discord_expense_owner')
                           AND NOT (rolcanlogin OR rolinherit OR rolsuper OR rolcreatedb OR rolcreaterole
                                    OR rolreplication OR rolbypassrls)),
                       NOT EXISTS (SELECT FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member
                           WHERE r.rolname IN (%s,'spending_discord_expense_owner')),
                       EXISTS (SELECT FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.roleid
                           JOIN pg_roles u ON u.oid=m.member
                           WHERE r.rolname=%s AND u.rolname=current_user AND m.admin_option),
                       has_schema_privilege(%s,'spending_private','USAGE')
                           AND NOT has_schema_privilege(%s,'spending_private','CREATE'),
                       NOT has_schema_privilege(%s,'public','CREATE'),
                       NOT has_database_privilege(%s,current_database(),'CREATE'),
                       NOT EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                           WHERE n.nspname IN ('public','spending_private') AND c.relkind IN ('r','p','v','m','f')
                             AND (has_any_column_privilege(%s,c.oid,'SELECT,INSERT,UPDATE,REFERENCES')
                               OR has_table_privilege(%s,c.oid,'DELETE,TRUNCATE,TRIGGER,MAINTAIN'))),
                       NOT EXISTS (SELECT FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                           WHERE n.nspname IN ('public','spending_private') AND p.prokind IN ('f','p')
                             AND p.oid<>to_regprocedure(%s) AND has_function_privilege(%s,p.oid,'EXECUTE')
                             AND NOT (p.oid=to_regprocedure('public.rls_auto_enable()')
                               AND p.prorettype='event_trigger'::regtype
                               AND EXISTS (SELECT FROM pg_event_trigger e WHERE e.evtfoid=p.oid))),
                       (SELECT count(*)=6 FROM pg_class WHERE relnamespace='public'::regnamespace
                           AND relrowsecurity AND relname IN ('users','categories','transactions',
                             'daily_summaries','spending_insights','report_rebuild_state'))
            """, (LOGIN, WRITER, WRITER, WRITER, WRITER, WRITER, WRITER, WRITER, WRITER, WRITER, SIGNATURE, WRITER)).fetchone()
            labels = (
                "PostgreSQL 17.12", "Operator can create roles", "Runtime login name available",
                "Writer and definer are restricted NOLOGIN roles", "Writer and definer have no inherited memberships",
                "Operator can grant writer membership", "Writer private schema USAGE only",
                "Writer has no public schema CREATE", "Writer has no database CREATE",
                "Writer has no direct application table privileges",
                "Writer executes only the intended application wrapper", "RLS enabled on all six application tables",
            )
            for name, passed in zip(labels, values, strict=True):
                report(f"{name}: {'PASS' if passed else 'FAIL'}")
            report(f"Runtime writer preflight: {'GO' if all(values) else 'NO-GO'}. No role changes made.")
        finally:
            connection.execute("ROLLBACK")


def dashboard_audit() -> None:
    key = hidden("SUPABASE PRODUCTION PUBLISHABLE KEY (hidden; Enter to skip): ").strip()
    if not key:
        report("Real Dashboard authentication: NOT RUN (publishable key not entered).")
        return
    if not key.startswith("sb_publishable_"):
        raise ReadinessError("Use the Production publishable key, never a privileged key.")
    email = hidden("SUPABASE AUTH OWNER EMAIL (hidden): ").strip()
    secret = hidden("SUPABASE AUTH OWNER PASSWORD (hidden): ")
    if not email or not secret:
        raise ReadinessError("Both owner Auth inputs are required.")
    settings = {"SPENDING_MODE": "production", "SUPABASE_PROD_PROJECT_REF": PROJECT_REF,
                "SUPABASE_PROD_URL": API_URL, "SUPABASE_PROD_PUBLISHABLE_KEY": key}
    errors = []
    request = ProductionReader.request

    def record_error(reader, path, *args, **kwargs):
        step = "Auth sign-in" if path.startswith("/auth/v1/token") else "Auth session" if path.startswith("/auth/") else "PostgREST"
        try:
            return request(reader, path, *args, **kwargs)
        except HTTPError as error:
            errors.append(f"{step} returned HTTP {error.code}")
            raise
        except (URLError, TimeoutError):
            errors.append(f"{step} network or TLS connection failed")
            raise

    with (patch("dashboard.app.config", return_value=settings),
          patch("dashboard.app.configured_sqlite_store") as local,
          patch.object(ProductionReader, "request", record_error)):
        app = AppTest.from_string("from dashboard.app import main\nmain()", default_timeout=30).run()
        if app.exception or len(app.text_input) != 2:
            raise ReadinessError("The actual Streamlit sign-in form did not render.")
        app.text_input[0].set_value(email)
        app.text_input[1].set_value(secret)
        del email, secret
        app.button[0].click().run()
        if errors:
            raise ReadinessError(errors[-1] + ". Check the Production publishable key and owner Auth login.")
        if app.exception or app.error or "production_access_token" not in app.session_state or local.called:
            raise ReadinessError("Streamlit owner sign-in or cloud read failed.")
        reader = ProductionReader(settings)
        reader.session_token = app.session_state["production_access_token"]
        token, owner = reader.authenticated_owner(0)
        categories = reader.rows("categories", token, {"select": "id,user_id,name"})
        profiles = reader.rows("users", token, {"select": "id"})
        if (not categories or not any(row["name"].casefold() == "food" for row in categories)
                or any(row["user_id"] != owner for row in categories)
                or [row["id"] for row in profiles] != [owner]):
            raise ReadinessError("The authenticated PostgREST profile or category scope did not match.")
        rows = reader.list_expenses(0)
        if not rows and (app.get("plotly_chart") or not any(
                "No recorded expenses" in entry.value for entry in app.info)):
            raise ReadinessError("Streamlit did not render the zero-expense empty state.")
        report("Real Dashboard authentication, owner-scoped profile and Food category: PASS.")
        report("Zero-expense empty state: PASS; no chart or local fallback." if not rows
               else "Zero-expense empty state: NOT OBSERVED (the real owner has eligible expenses).")
        report("Dashboard verification used real Auth/PostgREST with the Streamlit test harness and a publishable key only.")


if __name__ == "__main__":
    STATUS.write_text("", encoding="utf-8")
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        report("Visible interactive console required.")
    else:
        report("Read-only operator audit, then separate real owner Auth checks.")
        checks = [] if DASHBOARD_ONLY else [("Runtime writer preflight", writer_audit)]
        if not WRITER_ONLY:
            checks.append(("Real Dashboard authentication", dashboard_audit))
        for label, check in checks:
            try:
                check()
            except ReadinessError as error:
                report(f"{label}: FAIL. {error}")
            except psycopg.Error as error:
                kind = "authentication rejected" if "password authentication failed" in str(error).casefold() else error.sqlstate or "connection"
                report(f"{label}: FAIL (PostgreSQL {kind}).")
            except (GetPassWarning, OSError, EOFError, KeyboardInterrupt, ValueError, RuntimeError) as error:
                report(f"{label}: FAIL ({type(error).__name__}).")
        report("Preflight and Dashboard checks finished. No role changes or ingestion performed.")
