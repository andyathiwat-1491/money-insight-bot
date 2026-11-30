"""Owner-scoped Supabase reads shared by the cloud runtime modes."""

import json
from datetime import datetime
from decimal import Decimal
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request

from services.spending import Transaction


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SupabaseReader:
    def authenticated_owner(self, actor: int) -> tuple[str, str]:
        raise NotImplementedError

    def request(
        self, path: str, token: str = "", body: dict | None = None
    ) -> dict | list:
        headers = {"apikey": self.api_key}
        data = None
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        with self.http.open(Request(self.url + path, headers=headers, data=data), timeout=6) as response:
            return json.load(response, parse_float=Decimal)

    def rows(self, table: str, token: str, filters: dict[str, str]) -> list[dict]:
        output = []
        while True:
            query = urlencode({**filters, "order": "id.asc", "limit": "100"})
            page = self.request(f"/rest/v1/{table}?{query}", token)
            if not page:
                return output
            output.extend(page)
            filters = {**filters, "id": f"gt.{page[-1]['id']}"}

    def categories(self, token: str, owner: str) -> dict[str, str]:
        rows = self.rows("categories", token, {"select": "id,name", "user_id": f"eq.{owner}"})
        return {row["id"]: row["name"] for row in rows}

    def list_expenses(self, actor: int) -> list[Transaction]:
        return self.expenses_and_categories(actor)[0]

    def expenses_and_categories(self, actor: int) -> tuple[list[Transaction], tuple[str, ...]]:
        token, owner = self.authenticated_owner(actor)
        categories = self.categories(token, owner)
        rows = self.rows("transactions", token, {
            "select": "id,occurred_at,amount,currency,category_id,counterparty",
            "user_id": f"eq.{owner}",
            "transaction_type": "eq.expense",
            "verification_status": "eq.verified",
            "processing_status": "eq.processed",
            "currency": "eq.THB",
        })
        transactions = [
            Transaction(datetime.fromisoformat(row["occurred_at"]),
                        categories.get(row["category_id"], "Uncategorized"),
                        row["counterparty"] or "", Decimal(str(row["amount"])), row["currency"])
            for row in rows
        ]
        names = set(categories.values()) | {transaction.category for transaction in transactions}
        return transactions, tuple(sorted(names, key=lambda name: (name.casefold(), name)))

