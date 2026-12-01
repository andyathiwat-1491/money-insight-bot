"""Run the actual Streamlit dashboard with sanitized local verification."""

import importlib
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError

import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dashboard import app
from services.production import ProductionReader

STATUS = ROOT / ".local-archive" / "production-auth-live.log"
SMOKE_IDENTITY = ROOT / ".local-archive" / "release-dashboard-owner.sha256"
SAFE_CODES = {
    "invalid_credentials", "email_not_confirmed", "user_banned", "user_not_found",
    "email_provider_disabled", "validation_failed", "bad_json", "bad_jwt", "captcha_failed",
    "over_request_rate_limit", "provider_disabled", "unexpected_failure", "invalid_api_key",
}


def report(message: str) -> None:
    with STATUS.open("a", encoding="utf-8") as output:
        output.write(message + "\n")


def error_code(error: HTTPError) -> str:
    try:
        data = json.loads(error.read(8192))
    except (ValueError, OSError):
        return "unavailable"
    if not isinstance(data, dict):
        return "unavailable"
    for key in ("error_code", "code"):
        code = data.get(key)
        if isinstance(code, str) and code in SAFE_CODES:
            return code
    return "unavailable"


class AuditedReader(ProductionReader):
    def request(self, path: str, token: str = "", body: dict | None = None) -> dict | list:
        try:
            return super().request(path, token, body)
        except HTTPError as error:
            stage = ("Auth password sign-in" if path.startswith("/auth/v1/token") else
                     "Auth session" if path.startswith("/auth/") else "PostgREST")
            report(f"{stage}: HTTP {error.code}; Auth code: {error_code(error)}.")
            raise
        except (URLError, TimeoutError):
            report("Supabase TLS or network request failed.")
            raise

def main() -> None:
    if os.environ.get("SPENDING_MODE") != "production":
        st.error("The live verification requires Production mode.")
        return
    settings = app.config()
    read_only_release = os.environ.get("SPENDING_DASHBOARD_READ_ONLY_RELEASE") == "1"
    if read_only_release and not settings.get("SUPABASE_PROD_PUBLISHABLE_KEY"):
        if st.get_option("server.address") != "127.0.0.1":
            st.error("Release verification requires a loopback-only server.")
            return
        if not st.session_state.get("release_publishable_key"):
            with st.form("release-config", clear_on_submit=True):
                key = st.text_input("Production Supabase publishable key", type="password")
                submitted = st.form_submit_button("Connect to Production")
            if submitted:
                try:
                    ProductionReader({**settings, "SUPABASE_PROD_PUBLISHABLE_KEY": key.strip()})
                except Exception:
                    st.error("The Production dashboard configuration is invalid.")
                else:
                    st.session_state["release_publishable_key"] = key.strip()
                    st.rerun()
            return
        settings["SUPABASE_PROD_PUBLISHABLE_KEY"] = st.session_state["release_publishable_key"]
    app.main(settings=settings, reader_type=AuditedReader)
    token = st.session_state.get("production_access_token")
    if token and SMOKE_IDENTITY.is_file():
        if "release_dashboard_owner_match" not in st.session_state:
            try:
                verifier = ProductionReader(settings)
                verifier.session_token = token
                _, owner = verifier.authenticated_owner(0)
                matches = sha256(owner.encode("ascii")).hexdigest() == SMOKE_IDENTITY.read_text(encoding="ascii").strip()
                if read_only_release and not matches:
                    rows = verifier.request(
                        f"/rest/v1/transactions?select=id&user_id=neq.{owner}&limit=1", token,
                    )
                    hidden = rows == []
                    st.session_state["release_test_rows_hidden"] = hidden
                    report(f"Other-owner transactions hidden from current Auth session: {'PASS' if hidden else 'FAIL'}.")
                st.session_state["release_dashboard_owner_match"] = matches
                report(f"Current dashboard session matches the smoke TEST owner: {'PASS' if matches else 'NO'}.")
            except Exception:
                report("Current dashboard session identity check could not complete.")
        if st.session_state.get("release_dashboard_owner_match"):
            st.caption("Release verification: signed in as the smoke TEST owner.")
        elif st.session_state.get("release_dashboard_owner_match") is False:
            st.caption("Release verification: the signed-in account differs from the smoke TEST owner.")
            if (hidden := st.session_state.get("release_test_rows_hidden")) is not None:
                st.caption(f"Release verification: other-owner transactions hidden: {'PASS' if hidden else 'FAIL'}.")
    elif not token:
        st.session_state.pop("release_dashboard_owner_match", None)
        st.session_state.pop("auth_diagnostic_completed", None)
        st.session_state.pop("release_test_rows_hidden", None)
    if not token and not read_only_release:
        import production_auth_recovery_local as recovery

        try:
            if getattr(recovery.QuietRecoveryServer, "recovery_version", 0) != 4:
                recovery = importlib.reload(recovery)
            recovery.start_on_dashboard(ProductionReader(app.config()))
            st.link_button("Reset Auth password", recovery.REDIRECT)
        except OSError:
            st.caption("Password recovery helper could not start on the local port.")
    if not token or st.session_state.get("auth_diagnostic_completed"):
        return
    report("Actual Streamlit owner sign-in: PASS.")
    reader = ProductionReader(settings)
    reader.session_token = token
    try:
        token, owner = reader.authenticated_owner(0)
        categories = reader.rows("categories", token, {"select": "id,user_id,name"})
        profiles = reader.rows("users", token, {"select": "id"})
        visible = [row for row in categories if row["name"].casefold() == "food"]
        isolated = bool(categories) and all(row["user_id"] == owner for row in categories) and [row["id"] for row in profiles] == [owner]
        report(f"Food category visible through PostgREST: {'PASS' if visible else 'FAIL'}.")
        report(f"Actual owner session sees only its own profile and categories: {'PASS' if isolated else 'FAIL'}.")
        eligible = reader.list_expenses(0)
        report("Eligible expenses exist." if eligible else "No eligible expenses for this account.")
    except Exception:
        report("Post-login dashboard validation failed; no data recorded.")
    st.session_state["auth_diagnostic_completed"] = True
    report("DASHBOARD AUTH CHECK COMPLETE.")


if __name__ == "__main__":
    main()
