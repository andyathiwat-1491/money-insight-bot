"""Owner-operated loopback callback for Supabase password recovery with PKCE."""

from base64 import urlsafe_b64encode
from getpass import GetPassWarning
import gc
from hashlib import sha256
import hmac
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from time import monotonic
from threading import Lock, Thread
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from check_supabase_migration_readiness_local import hidden
from services.mvp import StoreError
from services.production import API_URL, PROJECT_REF, ProductionReader


HOST = "127.0.0.1:8522"
ORIGIN = f"http://{HOST}"
PATH = "/auth/recovery"
REDIRECT = ORIGIN + PATH
DASHBOARD = "http://127.0.0.1:8521"
COOKIE = "money_insight_recovery"
STATUS = ROOT / ".local-archive" / "production-recovery-local.log"
active_server = None
EMAIL_FORM = """
<form method="post" action="/auth/recovery/request"><label>Production account email
<input type="email" name="email" required autocomplete="email" maxlength="254"></label>
<button type="submit">Send recovery email</button></form>
"""
PASSWORD_FORM = """
<form method="post" action="/auth/recovery/update"><label>New Auth password
<input type="password" name="password" required minlength="12" maxlength="128" autocomplete="new-password"></label>
<label>Confirm new password
<input type="password" name="confirmation" required minlength="12" maxlength="128" autocomplete="new-password"></label>
<button type="submit">Set Auth password</button></form>
"""


def report(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as output:
        output.write(message + "\n")


class Recovery:
    def __init__(self, reader: ProductionReader) -> None:
        self.reader = reader
        self.browser = ""
        self.verifier = ""
        self.email = ""
        self.token = ""
        self.deadline = 0.0
        self.completed = False
        self.cookie_key = secrets.token_bytes(32)

    def issue_browser(self) -> str:
        nonce = secrets.token_urlsafe(32)
        return nonce + "." + hmac.digest(self.cookie_key, nonce.encode("ascii"), "sha256").hex()

    def valid_browser(self, value: str) -> bool:
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}\.[0-9a-f]{64}", value):
            return False
        nonce, signature = value.split(".")
        return secrets.compare_digest(signature, hmac.digest(self.cookie_key, nonce.encode("ascii"), "sha256").hex())

    def api(self, method: str, path: str, data: dict, token: str = "") -> dict:
        headers = {"apikey": self.reader.api_key, "Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = Request(API_URL + path, method=method, data=json.dumps(data).encode(), headers=headers)
        with self.reader.http.open(req, timeout=8) as response:
            return json.load(response)

    def send(self, email: str) -> None:
        verifier = secrets.token_urlsafe(64)
        challenge = urlsafe_b64encode(sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        self.api("POST", "/auth/v1/recover?" + urlencode({"redirect_to": REDIRECT}),
                 {"email": email, "code_challenge": challenge, "code_challenge_method": "s256"})
        self.verifier, self.email = verifier, email.casefold()
        self.deadline = monotonic() + 900

    def exchange(self, code: str) -> None:
        verifier, self.verifier = self.verifier, ""
        response = self.api("POST", "/auth/v1/token?grant_type=pkce",
                            {"auth_code": code, "code_verifier": verifier})
        user = response["user"]
        token = response["access_token"]
        if user.get("email", "").casefold() != self.email:
            raise ValueError("Recovery identity mismatch.")
        owner = user["id"]
        profiles = self.reader.rows("users", token, {"select": "id,discord_user_id"})
        if len(profiles) != 1 or profiles[0]["id"] != owner or not profiles[0]["discord_user_id"]:
            raise ValueError("Recovery account is not the linked Production owner.")
        self.token = token
        self.deadline = monotonic() + 600

    def update(self, password: str) -> None:
        self.api("PUT", "/auth/v1/user", {"password": password}, self.token)
        self.token = ""
        self.completed = True


def handler_for(state: Recovery):
    lock = Lock()

    class Handler(BaseHTTPRequestHandler):
        timeout = 5
        def log_message(self, *_args) -> None:
            # Never log request URLs, authorization codes, headers, or fields.
            return

        def trusted(self) -> bool:
            return self.headers.get("Host") == HOST and self.client_address[0] == "127.0.0.1"

        def browser_cookie(self) -> str:
            jar = SimpleCookie()
            try:
                jar.load(self.headers.get("Cookie", ""))
            except (ValueError, TypeError):
                return ""
            value = jar[COOKIE].value if COOKIE in jar else ""
            return value if state.valid_browser(value) else ""

        def same_browser(self) -> bool:
            return bool(state.browser and secrets.compare_digest(self.browser_cookie(), state.browser))

        def reply(self, status: int, body: str = "", *, location: str = "", cookie: str = "") -> None:
            html = ("""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width"><title>Money Insight recovery</title>
<style>body{font:1rem system-ui;color:#181837;background:#f5f3ff;padding:2rem}main{margin:auto;max-width:34rem;
background:white;border-radius:1rem;padding:2rem}label{display:block;margin:1rem 0}
input{display:block;width:95%;padding:.6rem;margin-top:.3rem}button{background:#6037cb;color:white;
border:0;border-radius:.5rem;padding:.7rem 1rem}</style><main><h1>Money Insight password recovery</h1>"""
                    + body + "</main></html>").encode("utf-8")
            self.send_response(status)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
            if location:
                self.send_header("Location", location)
            if cookie:
                self.send_header("Set-Cookie", f"{COOKIE}={cookie}; Path={PATH}; HttpOnly; SameSite=Lax; Max-Age=1800")
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

        def do_GET(self) -> None:
            with lock:
                self.handle_get()

        def handle_get(self) -> None:
            current = urlsplit(self.path)
            if not self.trusted() or current.path != PATH:
                self.reply(404)
                return
            if current.query:
                try:
                    query = parse_qs(current.query, max_num_fields=8)
                except ValueError:
                    self.reply(400, "<p>Invalid recovery callback.</p>")
                    return
                code = query.get("code", [""])[0]
                if (not self.same_browser() or not state.verifier or monotonic() >= state.deadline
                        or not re.fullmatch(r"[A-Za-z0-9_-]{1,512}", code)):
                    self.reply(400, "<p>Open a fresh recovery link in the same browser profile that requested it.</p>")
                    return
                try:
                    state.exchange(code)
                except (OSError, ValueError, KeyError):
                    report("Recovery code exchange or owner match did not pass.")
                    self.reply(303, location=PATH)
                    return
                report("PKCE recovery session and linked owner verified.")
                self.reply(303, location=PATH)
            elif state.completed:
                self.reply(200, f'<p>Auth password updated. <a href="{DASHBOARD}">Sign in to Money Insight</a>.</p>')
            elif self.same_browser() and state.token and monotonic() < state.deadline:
                self.reply(200, PASSWORD_FORM)
            elif state.verifier and monotonic() < state.deadline:
                self.reply(200, "<p>Open the new recovery email in this same browser profile.</p>")
            else:
                if monotonic() >= state.deadline:
                    state.browser = ""
                    state.verifier = state.token = ""
                self.reply(200, EMAIL_FORM, cookie=self.browser_cookie() or state.issue_browser())

        def do_POST(self) -> None:
            with lock:
                self.handle_post()

        def handle_post(self) -> None:
            # Keep the same-origin POST Origin header while suppressing cross-origin referrers.
            browser = self.browser_cookie()
            if (not self.trusted() or self.headers.get("Origin") != ORIGIN
                    or self.headers.get_content_type() != "application/x-www-form-urlencoded"):
                self.reply(403, f'<p>Open <a href="{PATH}">the recovery page</a> directly and try again.</p>')
                return
            if not browser or (state.browser and not self.same_browser()):
                self.reply(403, f'<p>This form expired. <a href="{PATH}">Open a new recovery form</a>.</p>')
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4096:
                    raise ValueError
                fields = parse_qs(self.rfile.read(size).decode("utf-8"), max_num_fields=3)
                if self.path == PATH + "/request" and not state.completed and not state.verifier and not state.token:
                    email = fields.get("email", [""])[0].strip()
                    if not 1 <= len(email) <= 254 or "@" not in email:
                        raise ValueError
                    state.send(email)
                    state.browser = browser
                    report("Supabase accepted a fresh PKCE recovery email request.")
                elif self.path == PATH + "/update" and state.token and monotonic() < state.deadline:
                    password = fields.get("password", [""])[0]
                    if not 12 <= len(password) <= 128 or password != fields.get("confirmation", [""])[0]:
                        self.reply(400, "<p>Use matching passwords of 12 to 128 characters.</p>" + PASSWORD_FORM)
                        return
                    state.update(password)
                    report("Production Auth password update: PASS. No PostgreSQL credential changed.")
                else:
                    raise ValueError
            except HTTPError as error:
                report(f"Recovery API operation rejected: HTTP {error.code}.")
                extra = PASSWORD_FORM if state.token else EMAIL_FORM
                self.reply(400, "<p>Supabase rejected the request. Check the password policy or retry after the rate limit.</p>" + extra)
                return
            except (ValueError, KeyError, OSError):
                self.reply(400, "<p>Could not complete this request. Return to the recovery page.</p>")
                return
            self.reply(303, location=PATH)

    return Handler


class QuietRecoveryServer(ThreadingHTTPServer):
    recovery_version = 4
    def handle_error(self, *_args) -> None:
        report("A local recovery request failed; no request data logged.")


def start_on_dashboard(reader: ProductionReader) -> None:
    global active_server
    if active_server is None:
        # Close old listeners before binding. Windows can allow overlapping binds.
        for server in gc.get_objects():
            if (type(server).__module__ == __name__
                    and type(server).__name__ == "QuietRecoveryServer"
                    and getattr(server, "server_address", None) == ("127.0.0.1", 8522)
                    and server.socket.fileno() != -1):
                server.shutdown()
                server.server_close()
        active_server = QuietRecoveryServer(("127.0.0.1", 8522), handler_for(Recovery(reader)))
        Thread(target=active_server.serve_forever, daemon=True).start()
        report(f"Local recovery callback is ready: {REDIRECT}")


def main() -> None:
    STATUS.write_text("", encoding="utf-8")
    dashboard_process = None
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise StoreError("The recovery helper needs a visible local PowerShell terminal.")
        report("Waiting for the Production publishable key in the hidden PowerShell prompt.")
        key = hidden("PRODUCTION SUPABASE PUBLISHABLE KEY (hidden): ").strip()
        if not key.startswith("sb_publishable_"):
            raise StoreError("Enter the Production publishable key beginning with sb_publishable_.")
        reader = ProductionReader({"SUPABASE_PROD_PROJECT_REF": PROJECT_REF, "SUPABASE_PROD_URL": API_URL,
                                   "SUPABASE_PROD_PUBLISHABLE_KEY": key})
        reader.request("/auth/v1/settings")
        try:
            with urlopen(DASHBOARD + "/_stcore/health", timeout=2):
                pass
        except OSError:
            settings = {name: value for name, value in os.environ.items() if "PASSWORD" not in name.upper()
                        and not name.upper().startswith("PG") and not name.startswith("SUPABASE_PROD_")}
            settings.update(SPENDING_MODE="production", SUPABASE_PROD_PROJECT_REF=PROJECT_REF,
                            SUPABASE_PROD_URL=API_URL, SUPABASE_PROD_PUBLISHABLE_KEY=key,
                            SPENDING_PROD_WRITES_ENABLED="disabled")
            dashboard_process = subprocess.Popen(
                [sys.executable, "-B", "-m", "streamlit", "run", "scripts/dashboard_auth_live_local.py",
                 "--server.address", "127.0.0.1", "--server.port", "8521", "--server.headless", "true"],
                cwd=ROOT, env=settings,
            )
        with QuietRecoveryServer(("127.0.0.1", 8522), handler_for(Recovery(reader))) as server:
            report(f"Local recovery callback is ready: {REDIRECT}")
            Thread(target=webbrowser.open, args=(REDIRECT,), daemon=True).start()
            server.serve_forever()
    except StoreError as error:
        report(f"Recovery setup stopped: {error}")
    except HTTPError as error:
        report(f"Pinned Production Auth key validation failed: HTTP {error.code}.")
    except (OSError, ValueError, GetPassWarning, EOFError, KeyboardInterrupt):
        report("Local recovery stopped or could not start.")
    except Exception as error:
        report(f"Recovery setup failed ({type(error).__name__}); no recovery data exposed.")
    finally:
        if dashboard_process is not None and dashboard_process.poll() is None:
            dashboard_process.terminate()
            dashboard_process.wait(timeout=10)


if __name__ == "__main__":
    main()
