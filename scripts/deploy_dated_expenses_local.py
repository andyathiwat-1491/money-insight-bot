"""Apply the dated-expense migration using the operator's local credential prompt."""

from pathlib import Path
import subprocess
from time import monotonic, sleep

from psycopg import OperationalError

from check_supabase_migration_readiness_local import hidden
from provision_receipt_runtime_local import USER, connect
from services.production import BOOKED_DATE_MIGRATION_MARKER, SIGNATURE


ROOT = Path(__file__).resolve().parents[1]
STATUS = ROOT / ".local-archive" / "dated-expense-migration.log"
BOT_LOG = ROOT / ".local-archive" / "production-discord-receipt-main-autostart.log"


def report(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as stream:
        stream.write(message + "\n")


def deploy() -> bool:
    migration = ROOT / "database/supabase/migrations/07_enable_dated_discord_expenses.sql"
    for attempt in range(1, 4):
        password = hidden(f"Supabase Production database password ({attempt}/3, Enter to cancel): ")
        if not password:
            return False
        try:
            connection = connect(USER, password)
        except OperationalError as error:
            if error.sqlstate not in {"28P01", "28000"} and "password authentication failed" not in str(error).lower():
                raise
            report(f"Supabase rejected the password. Attempts remaining: {3 - attempt}.")
            continue
        with connection:
            connection.autocommit = True
            connection.execute(migration.read_text(encoding="utf-8"), prepare=False)
            enabled, = connection.execute(
                "SELECT strpos(pg_get_functiondef(to_regprocedure(%s)), %s) > 0",
                (SIGNATURE, BOOKED_DATE_MIGRATION_MARKER),
            ).fetchone()
            if not enabled:
                raise RuntimeError("The installed function did not contain the expected date guard.")
        return True
    return False


def restart_bot() -> None:
    offset = BOT_LOG.stat().st_size
    code = r"""
$ErrorActionPreference = 'Stop'
$name = 'Money Insight MAIN Receipt Bot'
if ((Get-ScheduledTask -TaskName $name).State -eq 'Running') { Stop-ScheduledTask -TaskName $name }
$deadline = (Get-Date).AddSeconds(15)
while ((Get-ScheduledTask -TaskName $name).State -eq 'Running') {
    if ((Get-Date) -gt $deadline) { throw 'Previous MAIN task is still running.' }
    Start-Sleep -Milliseconds 500
}
Get-CimInstance Win32_Process | Where-Object {
    $_.Name -like 'python*.exe' -and $_.CommandLine -match 'production_discord_readonly_demo\.py|main_discord_local\.py'
} | ForEach-Object { Stop-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }
Start-ScheduledTask -TaskName $name
"""
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", code],
                   capture_output=True, check=True, timeout=25)
    deadline = monotonic() + 45
    while monotonic() < deadline:
        with BOT_LOG.open("rb") as stream:
            stream.seek(offset)
            appended = stream.read().decode("utf-16-le")
        if "PASS: MAIN expense booking dates can be older than one day." in appended and "READY:" in appended:
            return
        sleep(2)
    raise RuntimeError("MAIN has not confirmed dated expenses after restart.")


def main() -> int:
    STATUS.write_text("", encoding="utf-8")
    stage = "Supabase migration"
    try:
        report("WAITING: Enter the Production database operator password to enable historical expense dates.")
        if not deploy():
            report("STOPPED: No database migration was applied.")
            return 1
        report("PASS: Supabase verified the new expense date guard.")
        stage = "restart and verify MAIN bot"
        restart_bot()
        report("PASS: The MAIN bot is ready to record older expense dates.")
        return 0
    except Exception as error:
        code = getattr(error, "sqlstate", None)
        suffix = f" SQLSTATE {code}" if isinstance(code, str) and len(code) == 5 and code.isalnum() else ""
        report(f"FAIL: {stage} [{type(error).__name__}{suffix}].")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
