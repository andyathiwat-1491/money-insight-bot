"""Generate and send MAIN monthly PDFs to the verified private report channel."""

import argparse
from contextlib import closing
from datetime import date, datetime, time, timedelta
from getpass import GetPassWarning, getpass
from io import BytesIO
import json
import os
from pathlib import Path
from urllib.error import HTTPError
import warnings

from pypdf import PdfReader
from pypdfium2 import PdfDocument

from provision_postgres_runtime_approved_local import load_protected
from services.manual_discord import send_webhook, verify_report_webhook, webhook_path
from services.manual_monthly_pdf import report_month
from services.monthly_email import summarize_month
from services.monthly_pdf import render_monthly_pdf
from services.mvp import ROOT, StoreError, config
from services.production import ProductionReader
from services.spending import BANGKOK, month_bounds


VAULT = Path(os.environ["LOCALAPPDATA"]) / "MoneyInsightRecovery"
STATUS = ROOT / ".local-archive" / "main-monthly-pdf-delivery.log"


def report(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as stream:
        stream.write(message + "\n")


def build_pdf(reader: ProductionReader, owner: str, recipient: int, month: date, *, today: date) -> tuple[str, bytes]:
    token, verified_owner = reader.authenticated_owner(0)
    if verified_owner != owner:
        raise StoreError("Wrong account for this report.")
    profiles = reader.rows("users", token, {"select": "id,discord_user_id", "id": f"eq.{owner}"})
    if len(profiles) != 1 or str(profiles[0]["discord_user_id"]) != str(recipient):
        raise StoreError("Wrong Discord recipient for this report.")

    start, end = month_bounds(month.year, month.month)
    if start > today:
        raise StoreError("Report month has not started.")
    month_to_date = start <= today <= end
    if month_to_date:
        end = today
    window = (datetime.combine(start, time.min, BANGKOK), datetime.combine(end + timedelta(days=1), time.min, BANGKOK))
    transactions, _ = reader.spending_and_categories(0, window=window)
    summary = summarize_month(transactions, start, end)
    filename, body = render_monthly_pdf(start, end, summary, month_to_date=month_to_date)
    document = PdfReader(BytesIO(body), strict=True)
    heading = document.pages[0].extract_text()
    if (str(start) not in heading or str(end) not in heading or f"{summary.total:,.2f} THB" not in heading
            or ("Month-to-date" in heading) != month_to_date):
        raise StoreError("The PDF period or total did not match the record summary.")
    with PdfDocument(body) as rendered:
        for index in range(len(rendered)):
            with closing(rendered[index]) as page, closing(page.render(scale=1)) as bitmap:
                if len(bitmap.to_pil().getcolors(maxcolors=65536) or [0, 1]) < 2:
                    raise StoreError("The PDF contains an empty page.")
    return filename, body


def sign_in(reader: ProductionReader) -> bool:
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        for attempt in range(1, 4):
            email = getpass(f"MAIN Dashboard email ({attempt}/3, Enter to cancel): ").strip()
            password = getpass("MAIN Dashboard password (Enter to cancel): ") if email else ""
            if not email or not password:
                return False
            try:
                reader.session_token = reader.login(email, password)
                return True
            except HTTPError as error:
                if error.code not in (400, 401):
                    raise
                report(f"Supabase rejected the MAIN sign-in (HTTP {error.code}). Attempts remaining: {3 - attempt}.")
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--month", type=report_month, action="append", required=True)
    parser.add_argument("--verify-destination", action="store_true")
    args = parser.parse_args()
    STATUS.write_text("", encoding="utf-8")
    stage = "load MAIN binding"
    try:
        binding = json.loads(load_protected(VAULT / "ReceiptRuntime" / "MAIN_RECEIPT_BINDING.dpapi"))
        credential_dir = VAULT / "TestReport"
        fields = ("SUPABASE_PROD_PROJECT_REF", "SUPABASE_PROD_URL", "SUPABASE_PROD_PUBLISHABLE_KEY")
        settings = {field: load_protected(credential_dir / f"{field}.dpapi") for field in fields}
        stage = "verify private report destination"
        channel_id = (ROOT / ".local-archive" / "monthly-report-channel-id.txt").read_text(encoding="ascii").strip()
        destination = webhook_path(config()["SPENDING_MANUAL_DISCORD_WEBHOOK"])
        verify_report_webhook(destination, str(binding["guild"]), channel_id)
        if args.verify_destination:
            print("PASS: Existing webhook matches the private report channel.", flush=True)
            return 0
        stage = "authenticate MAIN"
        report("WAITING: Sign in with your MAIN Dashboard account to send PDFs to #monthly-spending-report.")
        reader = ProductionReader(settings)
        if not sign_in(reader):
            report("STOPPED: MAIN sign-in did not complete. No Discord message was sent.")
            return 1
        stage = "read MAIN expenses and verify PDF"
        today = datetime.now(BANGKOK).date()
        reports = [build_pdf(reader, binding["owner"], binding["actor"], month, today=today)
                   for month in dict.fromkeys(args.month)]
        for filename, body in reports:
            stage = f"submit {filename} to Discord and verify attachment"
            verify_report_webhook(destination, str(binding["guild"]), channel_id)
            send_webhook(destination, filename, body, expected_channel_id=channel_id)
            report(f"PASS: Discord confirmed {filename} in #monthly-spending-report.")
        return 0
    except Exception as error:
        status = f" HTTP {error.code}" if isinstance(error, HTTPError) else ""
        report(f"FAIL: {stage} [{type(error).__name__}{status}].")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
