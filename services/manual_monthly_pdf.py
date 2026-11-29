"""Generate a local monthly PDF from an existing Presentation SQLite database."""

import argparse
import re
import sqlite3
from datetime import date
from pathlib import Path

from services.demo import configured_sqlite_store
from services.monthly_pdf import MonthlyPdfError, selected_month_pdf
from services.mvp import ROOT, StoreError, config, owner_id


def report_month(value: str) -> date:
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}", value):
        try:
            return date.fromisoformat(f"{value}-01")
        except ValueError:
            pass
    raise argparse.ArgumentTypeError("Use YYYY-MM with a valid year and month.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--month", required=True, type=report_month, metavar="YYYY-MM")
    parser.add_argument("--database", required=True, type=Path, help="SQLite file used by the dashboard.")
    args = parser.parse_args()

    settings = {**config(), "SPENDING_MODE": "demo", "SPENDING_DEMO_DB": str(args.database.absolute())}
    try:
        store = configured_sqlite_store(settings, read_only=True)
        filename, body = selected_month_pdf(
            store.list_expenses(owner_id(settings)), args.month.year, args.month.month
        )
        output = ROOT / "artifacts" / "manual-reports" / filename
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(body)
    except (MonthlyPdfError, StoreError) as error:
        parser.exit(1, f"{error}\n")
    except sqlite3.Error:
        parser.exit(1, "Could not read expenses from the selected SQLite database.\n")
    except OSError:
        parser.exit(1, "Could not write the local PDF report.\n")

    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
