"""Run the manual n8n monthly PDF workflow with a one-use local report endpoint."""

import argparse
from collections.abc import Callable
from contextlib import closing
from datetime import date, datetime, timedelta
from getpass import GetPassWarning, getpass
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from secrets import token_urlsafe
import sqlite3
import subprocess
from threading import Thread
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
import warnings
import webbrowser

from send_main_monthly_pdf_local import build_pdf, sign_in, VAULT
from provision_postgres_runtime_approved_local import load_protected
from validate_test_report_setup import protect_token
from services.manual_discord import reserve, send_webhook, verify_report_webhook, webhook_path
from services.manual_monthly_pdf import report_month
from services.mvp import ROOT, StoreError, config
from services.production import ProductionReader
from services.spending import BANGKOK


TRIAL = ROOT / ".local-archive/n8n-trial"
STATUS = TRIAL / "delivery.log"
WORKFLOW = ROOT / "n8n_workflows/main_monthly_pdf_trial.json"
SCHEDULE_WORKFLOW = ROOT / "n8n_workflows/main_monthly_pdf_automatic.json"
SCHEDULE_ID = "MainPdfAuto2026"
SCHEDULE_SECRET = VAULT / "ReceiptRuntime/MAIN_MONTHLY_REPORT_AUTH.dpapi"
SCHEDULE_LEDGER = VAULT / "ReceiptRuntime/monthly-n8n-delivery.sqlite3"


def previous_closed_month(today: date) -> date:
    return (today.replace(day=1) - timedelta(days=1)).replace(day=1)


def enroll(reader: ProductionReader, owner: str, actor: int) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        for attempt in range(1, 4):
            email = getpass(f"MAIN Dashboard email ({attempt}/3, Enter to cancel): ").strip()
            password = getpass("MAIN Dashboard password (Enter to cancel): ") if email else ""
            if not email or not password:
                raise StoreError("MAIN enrollment canceled.")
            try:
                reader.session_token = reader.login(email, password)
                break
            except HTTPError as error:
                if error.code not in (400, 401):
                    raise
                log(f"Supabase rejected the sign-in. Attempts remaining: {3 - attempt}.")
        else:
            raise StoreError("Could not sign in to MAIN.")
    token, signed_in_owner = reader.authenticated_owner(0)
    if signed_in_owner != owner:
        raise StoreError("Only the MAIN account can be enrolled.")
    profiles = reader.rows("users", token, {"select": "id,discord_user_id", "id": f"eq.{owner}"})
    if len(profiles) != 1 or str(profiles[0]["discord_user_id"]) != str(actor):
        raise StoreError("MAIN Discord binding could not be verified.")
    with SCHEDULE_SECRET.open("x", encoding="ascii") as output:
        output.write(protect_token(json.dumps({"email": email, "password": password})))


def sign_in_from_vault(reader: ProductionReader) -> None:
    credentials = json.loads(load_protected(SCHEDULE_SECRET))
    reader.session_token = reader.login(credentials["email"], credentials["password"])


def log(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as stream:
        stream.write(message + "\n")


def main() -> int:
    today = datetime.now(BANGKOK).date()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--month", type=report_month)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Check n8n and loopback communication only.")
    mode.add_argument("--editor", action="store_true", help="Open the n8n editor for manual PDF requests.")
    mode.add_argument("--enroll-schedule", action="store_true")
    mode.add_argument("--automatic", action="store_true")
    args = parser.parse_args()
    TRIAL.mkdir(parents=True, exist_ok=True)
    stage = "check local n8n"
    try:
        node = next(TRIAL.glob("node-v22.*-win-x64/node.exe"))
        n8n = TRIAL / "node_modules/n8n/bin/n8n"
        if not n8n.is_file():
            raise FileNotFoundError("The local n8n installation is missing.")

        if not args.check:
            stage = "verify MAIN and private report channel"
            binding = json.loads(load_protected(VAULT / "ReceiptRuntime/MAIN_RECEIPT_BINDING.dpapi"))
            fields = ("SUPABASE_PROD_PROJECT_REF", "SUPABASE_PROD_URL", "SUPABASE_PROD_PUBLISHABLE_KEY")
            settings = {field: load_protected(VAULT / f"TestReport/{field}.dpapi") for field in fields}
            channel_id = (ROOT / ".local-archive/monthly-report-channel-id.txt").read_text(encoding="ascii").strip()
            destination = webhook_path(config()["SPENDING_MANUAL_DISCORD_WEBHOOK"])
            guild_id = str(binding["guild"])
            if not args.automatic:
                verify_report_webhook(destination, guild_id, channel_id)
            reader = ProductionReader(settings)
            stage = "authenticate MAIN"
            if args.enroll_schedule:
                log("WAITING: Sign in to MAIN to enable automatic monthly PDFs.")
                enroll(reader, binding["owner"], binding["actor"])
                log("PASS: MAIN credentials are protected for the current Windows user.")
                return 0
            if args.automatic and not SCHEDULE_SECRET.is_file():
                raise StoreError("MAIN schedule credentials have not been enrolled.")
            if not args.editor and not args.automatic:
                log(f"WAITING: Sign in to MAIN to test delivery for {args.month or previous_closed_month(today):%Y-%m}.")
                if not sign_in(reader):
                    log("STOPPED: No Discord message was sent.")
                    return 1

        stage = "execute n8n workflow"
        token = token_urlsafe(32)
        attempted = False
        delivered = False
        handled: set[str] = set()

        class ReportEndpoint(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

            def reply(self, status: int, value: dict[str, str]) -> None:
                body = json.dumps(value).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                nonlocal attempted, delivered
                authorization = self.headers.get("Authorization", "").encode()
                scheduled = self.path == "/main-monthly-report/scheduled" and args.automatic
                if ((not scheduled and self.path != "/main-monthly-report")
                        or not compare_digest(authorization, f"Bearer {token}".encode())):
                    self.reply(401, {"status": "unauthorized"})
                    return
                if not (args.check or args.automatic or reader.session_token):
                    self.reply(503, {"status": "sign_in_to_main_in_local_window"})
                    return
                try:
                    now = datetime.now(BANGKOK)
                    request_day = now.date()
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 <= length <= 1024:
                        raise ValueError
                    data = json.loads(self.rfile.read(length)) if length else {}
                    month = previous_closed_month(request_day)
                    request_id = f"scheduled:{month:%Y-%m}"
                    if not scheduled:
                        request_id = data.get("request_id", "")
                        month = report_month(data["month"]) if data.get("month") else (args.month or month)
                    if not scheduled and (not isinstance(request_id, str) or not request_id.isdecimal() or month > request_day):
                        raise ValueError
                except (ValueError, TypeError, AttributeError, argparse.ArgumentTypeError):
                    self.reply(400, {"status": "invalid_month_or_request"})
                    return
                if scheduled and (now.day != 1 or now.hour < 9):
                    self.reply(200, {"status": "outside_schedule"})
                    return
                if request_id in handled or (attempted and not (args.editor or args.automatic)):
                    self.reply(409, {"status": "already_attempted"})
                    return
                handled.add(request_id)
                attempted = True
                if args.check:
                    self.reply(200, {"status": "loopback_verified"})
                    return
                try:
                    if args.automatic:
                        sign_in_from_vault(reader)
                    filename, pdf = build_pdf(reader, binding["owner"], binding["actor"], month, today=request_day)
                    verify_report_webhook(destination, guild_id, channel_id)
                    if scheduled:
                        status = reserve(SCHEDULE_LEDGER, binding["actor"], request_id, request_id)
                        if status != "reserved":
                            self.reply(200, {"status": status})
                            return
                    send_webhook(destination, filename, pdf, expected_channel_id=channel_id)
                    if scheduled:
                        with closing(sqlite3.connect(SCHEDULE_LEDGER, timeout=5)) as ledger, ledger:
                            ledger.execute("UPDATE requests SET status = 'sent' WHERE actor = ? AND request_id = ?",
                                           (str(binding["actor"]), request_id))
                    delivered = True
                    log(f"PASS: Discord confirmed {filename} in #monthly-spending-report.")
                except Exception as error:
                    log(f"FAIL: Local PDF generation or delivery [{type(error).__name__}].")
                    self.reply(502, {"status": "delivery_unconfirmed"})
                    return
                self.reply(200, {"status": "delivered", "filename": filename})

        with HTTPServer(("127.0.0.1", 0), ReportEndpoint) as endpoint:
            system_keys = ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP",
                           "USERPROFILE", "LOCALAPPDATA", "APPDATA", "USERNAME", "COMPUTERNAME", "PROGRAMDATA")
            environment = {key: os.environ[key] for key in system_keys if key in os.environ}
            environment["PATH"] = os.pathsep.join((str(node.parent), environment.get("PATH", "")))
            environment.update({
                "N8N_USER_FOLDER": str(TRIAL / "state"), "N8N_DIAGNOSTICS_ENABLED": "false",
                "N8N_VERSION_NOTIFICATIONS_ENABLED": "false", "N8N_BLOCK_ENV_ACCESS_IN_NODE": "false",
                "N8N_ENFORCE_SETTINGS_FILE_PERMISSIONS": "false", "N8N_TEMPLATES_ENABLED": "false",
                "NODES_INCLUDE": '["n8n-nodes-base.manualTrigger","n8n-nodes-base.set","n8n-nodes-base.httpRequest","n8n-nodes-base.scheduleTrigger"]',
                "GENERIC_TIMEZONE": "Asia/Bangkok",
                "MONEY_INSIGHT_N8N_TRIAL_URL": f"http://127.0.0.1:{endpoint.server_port}/main-monthly-report",
                "MONEY_INSIGHT_N8N_TRIAL_TOKEN": token,
            })
            command = [str(node), str(n8n)]
            if args.automatic:
                publish_schedule(command, environment)
            else:
                subprocess.run([*command, "import:workflow", f"--input={WORKFLOW}"],
                               env=environment, check=True, timeout=240, capture_output=True)
            worker = Thread(target=endpoint.serve_forever, daemon=True)
            worker.start()
            try:
                if args.editor or args.automatic:
                    stage = "open the n8n editor"
                    return run_editor(command, environment, None if args.automatic else lambda: sign_in(reader))
                result = subprocess.run([*command, "execute", "--id=MainPdfTrial2026"],
                                        env=environment, timeout=240, capture_output=True)
            finally:
                endpoint.shutdown()
                worker.join()
        if result.returncode or not (attempted if args.check else delivered):
            log(f"FAIL: n8n execution did not complete (exit code {result.returncode}, endpoint reached: {attempted}).")
            if args.check:
                diagnostic = (result.stderr + result.stdout).decode(errors="replace").replace(token, "[redacted]")
                print(diagnostic[-3500:], flush=True)
            return 1
        log("PASS: n8n completed the authenticated loopback check." if args.check
            else "PASS: n8n completed the manual workflow and Discord confirmed delivery.")
        return 0
    except Exception as error:
        log(f"FAIL: {stage} [{type(error).__name__}].")
        return 1


def publish_schedule(command: list[str], environment: dict[str, str]) -> None:
    database = TRIAL / "state/.n8n/database.sqlite"
    with closing(sqlite3.connect(database, timeout=8)) as connection:
        published = connection.execute('SELECT "activeVersionId" FROM workflow_entity WHERE id = ?', (SCHEDULE_ID,)).fetchone()
    if not published or not published[0]:
        for arguments in (["import:workflow", f"--input={SCHEDULE_WORKFLOW}"],
                          ["publish:workflow", f"--id={SCHEDULE_ID}"]):
            subprocess.run([*command, *arguments], env=environment, check=True, timeout=240, capture_output=True)
        with closing(sqlite3.connect(database, timeout=8)) as connection:
            published = connection.execute('SELECT "activeVersionId" FROM workflow_entity WHERE id = ?', (SCHEDULE_ID,)).fetchone()
        if not published or not published[0]:
            raise RuntimeError("n8n did not publish the scheduled workflow.")


def run_editor(command: list[str], environment: dict[str, str], authorize: Callable[[], bool] | None) -> int:
    url = "http://127.0.0.1:5678"
    environment.update({"N8N_LISTEN_ADDRESS": "127.0.0.1", "N8N_HOST": "127.0.0.1",
                        "N8N_PORT": "5678", "N8N_SECURE_COOKIE": "false"})
    with (TRIAL / "editor.log").open("ab") as output:
        editor = subprocess.Popen([*command, "start"], env=environment, stdout=output,
                                  stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            deadline = monotonic() + 90
            while editor.poll() is None and monotonic() < deadline:
                try:
                    with urlopen(url + "/healthz", timeout=2) as response:
                        if response.status == 200:
                            if authorize is None:
                                log("READY: n8n monthly schedule and manual report editor are online.")
                                return editor.wait()
                            webbrowser.open(url)
                            log("READY: n8n editor is open. Sign in to MAIN here before sending PDFs.")
                            if authorize():
                                log("READY: Open the MAIN monthly PDF workflow and click Execute workflow.")
                            else:
                                log("MAIN sign-in did not complete. The editor remains available for viewing.")
                            return editor.wait()
                except (URLError, TimeoutError):
                    sleep(1)
            raise RuntimeError("The n8n editor did not start.")
        finally:
            if editor.poll() is None:
                editor.terminate()
                editor.wait(timeout=10)


if __name__ == "__main__":
    raise SystemExit(main())
