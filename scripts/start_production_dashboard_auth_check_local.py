"""Prompt securely and launch a loopback Streamlit session for real Auth testing."""

from getpass import GetPassWarning
import json
import os
import subprocess
import sys
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
from uuid import uuid4
import webbrowser

import psycopg

from check_supabase_migration_readiness_local import hidden
from test_supabase_production_connection import HOST, PORT, ROOT, USER, find_ca

sys.path.insert(0, str(ROOT))
from services.production import API_URL, PROJECT_REF, ProductionReader

STATUS = ROOT / ".local-archive" / "production-auth-live.log"
LOCAL_URL = "http://127.0.0.1:8521"


def report(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as output:
        output.write(message + "\n")


def owner_metadata(password: str, email: str) -> None:
    with psycopg.connect(host=HOST, hostaddr="", port=PORT, dbname="postgres", user=USER,
                         password=password, sslmode="verify-full", sslrootcert=str(find_ca()),
                         gssencmode="disable", connect_timeout=10, autocommit=True) as connection:
        connection.execute("BEGIN READ ONLY")
        try:
            result = connection.execute("""
                SELECT a.id, a.email_confirmed_at IS NOT NULL,
                       u.id IS NOT NULL AND u.discord_user_id IS NOT NULL,
                       EXISTS (SELECT FROM auth.identities i WHERE i.user_id=a.id AND i.provider='email'),
                       COALESCE(a.encrypted_password,'')<>'',
                       COALESCE(a.encrypted_password,'') ~ '^[$]2[aby][$][0-9]{2}[$][./A-Za-z0-9]{53}$',
                       EXISTS (SELECT FROM public.categories c WHERE c.user_id=a.id AND lower(c.name)='food')
                FROM auth.users a LEFT JOIN public.users u ON u.id=a.id
                WHERE lower(a.email)=lower(%s)
            """, (email,)).fetchall()
            report(f"Entered email resolves to exactly one Production Auth account: {len(result) == 1}.")
            if len(result) == 1:
                labels = ("Auth email confirmed", "Existing Discord owner binding matches",
                          "Email identity exists", "Stored Auth password verifier present",
                          "Stored Auth password verifier has bcrypt format", "Owner has Food category")
                owner, *flags = result[0]
                for label, value in zip(labels, flags, strict=True):
                    report(f"{label}: {value}.")
                if flags[1] and flags[-1]:
                    connection.execute("SET LOCAL ROLE authenticated")
                    for identity, expected in ((owner, 1), (uuid4(), 0)):
                        connection.execute(
                            "SELECT set_config('request.jwt.claim.sub',%s,true),set_config('request.jwt.claims',%s,true)",
                            (str(identity), json.dumps({"sub": str(identity), "role": "authenticated"})),
                        )
                        visible = connection.execute("""
                            SELECT (SELECT count(*) FROM public.users WHERE id=%s),
                                   (SELECT count(*) FROM public.categories WHERE user_id=%s AND lower(name)='food')
                        """, (owner, owner)).fetchone()
                        if visible != (expected, expected):
                            report("Real database RLS alternate-subject check: FAIL.")
                            break
                    else:
                        report("Real database RLS: owner visible, alternate authenticated subject denied.")
        finally:
            connection.execute("ROLLBACK")


def main() -> None:
    read_only_release = "--read-only-release" in sys.argv[1:]
    if not read_only_release:
        STATUS.write_text("", encoding="utf-8")
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise RuntimeError("Visible interactive terminal required.")
    public = hidden("PRODUCTION SUPABASE PUBLISHABLE KEY (hidden): ").strip()
    settings = {"SPENDING_MODE": "production", "SUPABASE_PROD_PROJECT_REF": PROJECT_REF,
                "SUPABASE_PROD_URL": API_URL, "SUPABASE_PROD_PUBLISHABLE_KEY": public,
                "SPENDING_PROD_WRITES_ENABLED": "disabled", "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        reader = ProductionReader(settings)
        reader.request("/auth/v1/settings")
    except HTTPError as error:
        report(f"Production project key validation failed: HTTP {error.code}.")
        return
    except (URLError, ValueError, RuntimeError):
        report("Production project key validation or TLS failed.")
        return
    except Exception:
        report("Production publishable key format or project configuration is invalid.")
        return
    report("Publishable key accepted by the pinned Production Auth endpoint.")
    if read_only_release:
        settings["SPENDING_DASHBOARD_READ_ONLY_RELEASE"] = "1"
    operator = "" if read_only_release else hidden(
        "PRODUCTION POSTGRESQL OPERATOR PASSWORD (hidden; Enter to skip account metadata): "
    )
    if operator:
        email = hidden("PRODUCTION AUTH OWNER EMAIL (hidden): ").strip()
        if email:
            try:
                owner_metadata(operator, email)
            except psycopg.Error as error:
                report(f"Read-only owner metadata failed (PostgreSQL {error.sqlstate or 'connection'}).")
        del email
    del operator
    environment = {key: value for key, value in os.environ.items() if "PASSWORD" not in key.upper()
                   and not key.upper().startswith("PG") and not key.startswith("SUPABASE_PROD_")}
    report(f"Production Streamlit sign-in window: {LOCAL_URL}")
    process = subprocess.Popen(
        [sys.executable, "-B", "-m", "streamlit", "run", "scripts/dashboard_auth_live_local.py",
         "--server.address", "127.0.0.1", "--server.port", "8521", "--server.headless", "true"],
        cwd=ROOT, env={**environment, **settings},
    )
    try:
        for _ in range(50):
            if process.poll() is not None:
                raise RuntimeError("Streamlit exited before becoming ready.")
            try:
                with urlopen(LOCAL_URL + "/_stcore/health", timeout=1) as response:
                    if response.status == 200:
                        break
            except (URLError, OSError):
                sleep(.2)
        else:
            raise RuntimeError("Streamlit health check did not pass.")
        webbrowser.open(LOCAL_URL)
        process.wait()
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=15)


if __name__ == "__main__":
    try:
        main()
    except (OSError, GetPassWarning, EOFError, KeyboardInterrupt, RuntimeError):
        report("Live verification stopped before completion.")
