import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from services.monthly_discord import claim_monthly_discord
from services.mvp import DemoStore
from services.summary_server import summary_handler


class MonthlyDiscordTests(unittest.TestCase):
    def test_concurrent_claims_have_one_winner_per_owner_and_month(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic.sqlite3"
            with ThreadPoolExecutor(max_workers=8) as pool:
                claims = list(pool.map(lambda _: claim_monthly_discord(path, 101, "2026-12"), range(16)))
            self.assertEqual(claims.count((True, "reserved")), 1)
            self.assertEqual(claims.count((False, "reserved")), 15)
            self.assertEqual(claim_monthly_discord(path, 102, "2026-12"), (True, "reserved"))
            self.assertEqual(claim_monthly_discord(path, 101, "2027-01"), (True, "reserved"))
            self.assertFalse(path.exists())

    def test_authenticated_claim_acknowledgement_and_bangkok_rollover(self) -> None:
        claim = "/summary/monthly-discord-delivery"
        ack = f"{claim}/ack"
        token = "synthetic-monthly-discord-test-token"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic.sqlite3"
            DemoStore(path)
            original = path.read_bytes()
            store = DemoStore(path, read_only=True)
            with ThreadingHTTPServer(("127.0.0.1", 0), summary_handler(store, 101, token)) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                client = HTTPConnection("127.0.0.1", server.server_port, timeout=5)

                def request(endpoint: str, body: dict | None = None, *,
                            authorized: bool = True, method: str = "POST") -> tuple[int, dict]:
                    headers = {"Authorization": f"Bearer {token}"} if authorized else {}
                    if body is not None:
                        headers["Content-Type"] = "application/json"
                    client.request(method, endpoint, json.dumps(body) if body is not None else None, headers)
                    response = client.getresponse()
                    self.assertEqual(response.getheader("Cache-Control"), "no-store")
                    return response.status, json.loads(response.read())

                try:
                    with patch("services.summary_server.datetime") as clock:
                        clock.now.return_value = datetime(2026, 12, 31, 16, 59, 59, tzinfo=timezone.utc)
                        receipt = {"month": "2026-12", "message_id": "123456789012345678"}
                        self.assertEqual(request(claim, authorized=False)[0], 401)
                        self.assertEqual(request(ack, receipt, authorized=False)[0], 401)
                        self.assertFalse(path.with_suffix(".deliveries.sqlite3").exists())
                        self.assertEqual(request(claim), (200, {
                            "claimed": True, "month": "2026-11", "status": "reserved",
                        }))
                        clock.now.return_value = datetime(2026, 12, 31, 17, tzinfo=timezone.utc)
                        self.assertEqual(request(ack, receipt)[0], 409)
                        self.assertEqual(request(claim), (200, {
                            "claimed": True, "month": "2026-12", "status": "reserved",
                        }))
                        # Simulate a lost webhook response and an invalid receipt without releasing the claim.
                        self.assertEqual(request(ack, {"month": "2026-12"})[0], 400)
                        self.assertEqual(request(ack, {**receipt, "message_id": 123})[0], 400)
                        self.assertEqual(request(claim), (200, {
                            "claimed": False, "month": "2026-12", "status": "reserved",
                        }))
                        self.assertEqual(request("/summary/monthly.pdf?month=2026-11", method="GET")[0], 409)
                        self.assertEqual(request("/summary/monthly.pdf?month=bad", method="GET")[0], 400)
                        self.assertEqual(request(ack, receipt), (200, {
                            "month": "2026-12", "status": "acknowledged",
                        }))
                        self.assertEqual(request(ack, receipt)[0], 200)
                        self.assertEqual(request(ack, {**receipt, "message_id": "987654321"})[0], 409)
                        self.assertEqual(request(claim), (200, {
                            "claimed": False, "month": "2026-12", "status": "acknowledged",
                        }))
                finally:
                    client.close()
                    server.shutdown()
                    thread.join()
            self.assertEqual(path.read_bytes(), original)
            with closing(sqlite3.connect(path.with_suffix(".deliveries.sqlite3"))) as connection:
                self.assertEqual(connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall(), [("monthly_discord_claims",)])
