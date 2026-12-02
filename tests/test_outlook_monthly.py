import os
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from services.monthly_email import monthly_email
from services.outlook_monthly import claim_outlook_draft, outlook_delivery, save_preview


def recipient_fixture(number: int, domain: str = 'hotmail.com') -> str:
    return f'outlook-test-{number:02d}@{domain}'


class OutlookMonthlyTests(unittest.TestCase):
    def test_offline_preview_uses_utf8_and_validates_the_optional_hotmail_address(self) -> None:
        report = monthly_email([], datetime(2024, 2, 29, 17, tzinfo=timezone.utc))
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            preview = save_preview(report, directory, recipient_fixture(1, 'hotmail.com'))
            self.assertEqual(preview.name, "monthly-2024-02.html")
            self.assertIn("อื่นๆ", preview.read_text(encoding="utf-8"))
            self.assertIn("29 Feb", preview.read_text(encoding="utf-8"))
            self.assertEqual(list(directory.iterdir()), [preview])
            for address in (recipient_fixture(2, 'example.edu'), f"{recipient_fixture(10)},{recipient_fixture(11)}"):
                with self.assertRaises(ValueError):
                    save_preview(report, directory, address)

    def test_outlook_ledger_serializes_claims_and_keeps_unknown_outcomes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "synthetic.sqlite3"
            with ThreadPoolExecutor(max_workers=4) as executor:
                claims = list(executor.map(lambda _: outlook_delivery(db, 101, "2024-02", "claim"), range(8)))
            self.assertEqual(sum(claims), 1)
            self.assertTrue(outlook_delivery(db, 101, "2024-02", "unknown"))
            self.assertFalse(outlook_delivery(db, 101, "2024-02", "claim"))
            self.assertFalse(outlook_delivery(db, 101, "2024-02", "submitted"))
            self.assertTrue(outlook_delivery(db, 102, "2024-02", "claim"))
            self.assertTrue(outlook_delivery(db, 101, "2024-03", "claim"))
            self.assertTrue(outlook_delivery(db, 101, "2024-03", "submitted"))
            self.assertFalse(db.exists())
            self.assertFalse(db.with_suffix(".deliveries.sqlite3").exists())

    def test_outlook_draft_claims_are_atomic_and_separate_from_existing_data(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "synthetic.sqlite3"
            original = b"original expense file"
            db.write_bytes(original)
            with ThreadPoolExecutor(max_workers=4) as executor:
                claims = list(executor.map(lambda _: claim_outlook_draft(db, 101, "2024-02"), range(8)))
            self.assertEqual(sum(claims), 1)
            self.assertFalse(claim_outlook_draft(db, 101, "2024-02"))
            self.assertTrue(claim_outlook_draft(db, 102, "2024-02"))
            self.assertTrue(claim_outlook_draft(db, 101, "2024-03"))
            self.assertEqual(db.read_bytes(), original)
            self.assertFalse(db.with_suffix(".outlook-deliveries.sqlite3").exists())

    @unittest.skipUnless(os.name == "nt", "Outlook PowerShell tests are Windows-only")
    def test_mock_outlook_automation(self) -> None:
        policy = subprocess.check_output(
            ["powershell.exe", "-NoProfile", "-Command", "Get-ExecutionPolicy"], text=True
        ).strip()
        if policy in {"Restricted", "AllSigned"}:
            self.skipTest(f"Execution policy {policy} requires an approved script environment.")
        path = Path(__file__).with_name("test_outlook_mock.ps1")
        subprocess.run(["powershell.exe", "-NoProfile", "-File", str(path)], check=True, timeout=30)
