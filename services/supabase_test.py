"""Restricted single-owner integration for the explicitly configured TEST project."""

import re
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import build_opener
from uuid import UUID

from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError

from services.mvp import Expense, StoreError, owner_id
from services.supabase_read import NoRedirect, SupabaseReader

LOGIN = "spending_discord_bot_test"
WRITER = "spending_discord_expense_writer"
FUNCTION = "spending_private.promote_discord_slash_expense"
PREFLIGHT_SETTINGS = (
    "SUPABASE_TEST_PROJECT_REF",
    "SUPABASE_TEST_URL",
    "SUPABASE_TEST_PUBLISHABLE_KEY",
    "SUPABASE_TEST_OWNER_EMAIL",
    "SUPABASE_TEST_OWNER_PASSWORD",
    "SPENDING_OWNER_DISCORD_ID",
    "MONGODB_TEST_URI",
    "SUPABASE_TEST_DB_HOST",
    "SUPABASE_TEST_DB_CA",
    "SUPABASE_TEST_WRITER_PASSWORD",
)
FUNCTION_OID = """
    SELECT procedure.oid FROM pg_proc AS procedure
    JOIN pg_namespace AS namespace ON namespace.oid = procedure.pronamespace
    WHERE namespace.nspname = 'spending_private'
      AND procedure.proname = 'promote_discord_slash_expense'
      AND oidvectortypes(procedure.proargtypes) =
          'text, text, text, timestamp with time zone, numeric, uuid'
"""


def require_preflight_settings(settings: dict[str, str]) -> None:
    missing = [
        name for name in PREFLIGHT_SETTINGS
        if not settings.get(name, "").strip() or settings[name].strip().startswith("<")
    ]
    if missing:
        raise StoreError("Missing TEST settings: " + ", ".join(missing))


class SupabaseTestStore(SupabaseReader):
    def __init__(self, settings: dict[str, str]) -> None:
        self.settings = settings
        self.actor = owner_id(settings)
        self.reference = settings.get("SUPABASE_TEST_PROJECT_REF", "")
        self.url = f"https://{self.reference}.supabase.co"
        if (
            not re.fullmatch(r"[a-z0-9]{20}", self.reference)
            or self.url != settings.get("SUPABASE_TEST_URL")
        ):
            raise StoreError("Configure the independently verified Supabase TEST reference and URL.")
        self.api_key = settings.get("SUPABASE_TEST_PUBLISHABLE_KEY", "")
        if not self.api_key.startswith("sb_publishable_"):
            raise StoreError("Configure a TEST publishable key.")
        self.email = settings.get("SUPABASE_TEST_OWNER_EMAIL", "")
        self.password = settings.get("SUPABASE_TEST_OWNER_PASSWORD", "")
        if not self.email or not self.password:
            raise StoreError("Configure the synthetic TEST Auth user.")
        self.http = build_opener(NoRedirect())

    def authenticated_owner(self, actor: int) -> tuple[str, str]:
        if actor != self.actor:
            raise StoreError("This TEST instance is limited to its configured synthetic owner.")
        session = self.request("/auth/v1/token?grant_type=password", body={
            "email": self.email, "password": self.password,
        })
        token = session["access_token"]
        owner = str(UUID(session["user"]["id"]))
        query = urlencode({"select": "id,discord_user_id", "id": f"eq.{owner}"})
        if self.request(f"/rest/v1/users?{query}", token) != [{"id": owner, "discord_user_id": str(actor)}]:
            raise StoreError("The TEST Auth user is missing its matching Discord profile.")
        return token, owner

    def postgres(self):
        import psycopg

        host = self.settings.get("SUPABASE_TEST_DB_HOST", "")
        if host == f"db.{self.reference}.supabase.co":
            username = LOGIN
        elif re.fullmatch(r"aws-[0-9]+-[a-z0-9-]+\.pooler\.supabase\.com", host):
            username = f"{LOGIN}.{self.reference}"
        else:
            raise StoreError("Configure the TEST direct or session-pooler hostname.")
        certificate = self.settings.get("SUPABASE_TEST_DB_CA", "")
        password = self.settings.get("SUPABASE_TEST_WRITER_PASSWORD", "")
        if not password or not certificate or not Path(certificate).is_file():
            raise StoreError("Configure the restricted TEST password and CA certificate.")
        return psycopg.connect(
            host=host, hostaddr="", port=5432, dbname="postgres", user=username,
            password=password, sslmode="verify-full", sslrootcert=certificate,
            connect_timeout=6, options="-c statement_timeout=6000",
        )

    def mongo(self) -> MongoClient:
        uri = self.settings.get("MONGODB_TEST_URI", "")
        if not uri.startswith(("mongodb://", "mongodb+srv://")):
            raise StoreError("Configure the restricted MongoDB TEST URI.")
        return MongoClient(
            uri, tls=True, tlsAllowInvalidCertificates=False,
            tlsAllowInvalidHostnames=False, timeoutMS=6000, serverSelectionTimeoutMS=6000,
        )

    def check_writer(self, connection) -> None:
        row = connection.execute(FUNCTION_OID).fetchone()
        if row is None:
            raise StoreError("The reviewed TEST writer function is missing.")
        function_oid, = row
        privilege_check = """
            SELECT current_user, session_user,
                   has_function_privilege(current_user, %s::oid, 'EXECUTE'),
                   rolsuper OR rolbypassrls,
                   pg_has_role(current_user, 'spending_discord_expense_owner', 'MEMBER'),
                   EXISTS (
                       SELECT FROM unnest(ARRAY['users','categories','transactions',
                                               'daily_summaries','spending_insights']) AS tables(name)
                       WHERE has_any_column_privilege(current_user, 'public.' || name, 'SELECT,INSERT,UPDATE,REFERENCES')
                          OR has_table_privilege(current_user, 'public.' || name, 'DELETE,TRUNCATE,TRIGGER')
                   )
            FROM pg_roles WHERE rolname = current_user
        """
        if connection.execute(privilege_check, (function_oid,)).fetchone() != (
            LOGIN, LOGIN, False, False, False, False
        ):
            raise StoreError("The TEST login does not have the expected restricted permissions.")
        connection.execute("SET LOCAL ROLE spending_discord_expense_writer")
        if connection.execute(privilege_check, (function_oid,)).fetchone() != (
            WRITER, LOGIN, True, False, False, False
        ):
            raise StoreError("The TEST writer does not have the expected restricted permissions.")

    def raw_collection(self, client: MongoClient):
        collection = client["spending_behavior"]["raw_discord_messages"]
        if not any(
            list(index["key"].items()) == [("discord_message_id", 1)]
            and index.get("unique")
            and not index.get("sparse")
            and "partialFilterExpression" not in index
            for index in collection.list_indexes()
        ):
            raise StoreError("MongoDB TEST is missing the unique raw event index.")
        return collection

    def preflight(self) -> None:
        require_preflight_settings(self.settings)
        self.list_expenses(self.actor)
        with self.mongo() as client:
            client.admin.command("ping")
            self.raw_collection(client)
        with self.postgres() as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            self.check_writer(connection)

    def save(self, expense: Expense) -> None:
        if self.settings.get("SPENDING_TEST_WRITES") != "verified":
            raise StoreError("TEST writes are disabled pending verification.")
        if str(expense.application) != self.settings.get("DISCORD_TEST_APPLICATION_ID"):
            raise StoreError("This Discord application is outside the TEST write scope.")
        token, owner = self.authenticated_owner(expense.actor)
        categories = self.categories(token, owner)
        matches = [key for key, name in categories.items() if name.casefold() == expense.category.casefold()]
        if len(matches) != 1:
            raise StoreError("Enter an existing category from your TEST account.")
        raw = {
            "user_id": owner, "discord_message_id": str(expense.interaction),
            "created_at": expense.occurred_at, "text": expense.payload, "attachments": [],
        }
        with self.postgres() as connection:
            self.check_writer(connection)
            with self.mongo() as client:
                collection = self.raw_collection(client)
                try:
                    collection.insert_one(raw)
                except DuplicateKeyError:
                    existing = collection.find_one({
                        "user_id": owner, "discord_message_id": raw["discord_message_id"],
                    }, {"text": 1})
                    if not existing or existing.get("text") != expense.payload:
                        raise StoreError("This interaction conflicts with an existing expense.") from None
            connection.execute(
                f"SELECT {FUNCTION}(%s, %s, %s, %s, %s, %s)",
                (str(expense.actor), str(expense.application), str(expense.interaction),
                 expense.occurred_at, expense.amount, UUID(matches[0])),
            ).fetchone()

