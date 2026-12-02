"""Single-owner Production ingress and recoverable cloud promotion."""

import json
import re
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from threading import Lock
from urllib.request import build_opener
from uuid import UUID

from services.spending import Transaction

from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError

from services.expense import parse_expense_amount, validate_expense_description
from services.mvp import Expense, StoreError
from services.production_queue import DATABASE, COLLECTION, atlas_client, validate_atlas_uri, verify_runtime
from services.supabase_read import NoRedirect, SupabaseReader

PROJECT_REF = "txghbdxapecqmddlwkhn"
API_URL = f"https://{PROJECT_REF}.supabase.co"
POOLER_HOST = "aws-1-ap-northeast-1.pooler.supabase.com"
LOGIN = "spending_discord_bot_prod"
WRITER = "spending_discord_expense_writer"
PROMOTE = "spending_private.promote_production_discord_expense"
SIGNATURE = f"{PROMOTE}(text,text,text,timestamptz,numeric,uuid,uuid,text)"
BOOKED_DATE_MIGRATION_MARKER = "Expired Discord interaction for booked expense."
DISCORD_EPOCH_MS = 1420070400000


def writer_function_oids(connection) -> tuple[int, int]:
    """Resolve reviewed routines even when the login lacks schema USAGE."""
    arguments = "text, text, text, timestamp with time zone, numeric, uuid"
    wrapper, original = connection.execute("""
        SELECT max(p.oid::bigint) FILTER (WHERE p.proname='promote_production_discord_expense'
                                               AND oidvectortypes(p.proargtypes)=%s),
               max(p.oid::bigint) FILTER (WHERE p.proname='promote_discord_slash_expense'
                                               AND oidvectortypes(p.proargtypes)=%s)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='spending_private'
    """, (arguments + ", uuid, text", arguments)).fetchone()
    if wrapper is None or original is None:
        raise StoreError("Production SQL promotion routines were not found.")
    return wrapper, original


def setting(settings: dict[str, str], name: str) -> str:
    value = settings.get(name, "").strip()
    if not value or value.startswith("<"):
        raise StoreError(f"Configure {name}.")
    return value


def snowflake(settings: dict[str, str], name: str) -> int:
    value = setting(settings, name)
    if not re.fullmatch(r"[1-9][0-9]{0,19}", value) or int(value) >= 2**64:
        raise StoreError(f"Invalid {name}.")
    return int(value)


class ProductionReader(SupabaseReader):
    """Read PostgREST through a verified, owner-scoped Auth session."""

    def __init__(self, settings: dict[str, str]) -> None:
        self.reference = setting(settings, "SUPABASE_PROD_PROJECT_REF")
        self.url = setting(settings, "SUPABASE_PROD_URL")
        self.api_key = setting(settings, "SUPABASE_PROD_PUBLISHABLE_KEY")
        if self.reference != PROJECT_REF or self.url != API_URL:
            raise StoreError("Invalid Production Supabase project or API URL.")
        if not re.fullmatch(r"sb_publishable_[A-Za-z0-9_-]+", self.api_key):
            raise StoreError("Configure a Production publishable key.")
        self.http = build_opener(NoRedirect())
        self.session_token = ""

    def login(self, email: str, password: str) -> str:
        session = self.request("/auth/v1/token?grant_type=password", body={
            "email": email, "password": password,
        })
        token = session["access_token"]
        self.request("/auth/v1/user", token)
        return token

    def authenticated_owner(self, actor: int) -> tuple[str, str]:
        if not self.session_token:
            raise StoreError("Sign in to the Production dashboard.")
        user = self.request("/auth/v1/user", self.session_token)
        return self.session_token, str(UUID(user["id"]))


class ProductionStore:
    """Persist a bounded, intentionally single-owner Production workflow."""

    def __init__(self, settings: dict[str, str]) -> None:
        ProductionReader(settings)
        self.actor = snowflake(settings, "DISCORD_PROD_OWNER_ID")
        self.application = snowflake(settings, "DISCORD_PROD_APPLICATION_ID")
        self.guild = snowflake(settings, "DISCORD_PROD_GUILD_ID")
        self.host = setting(settings, "SUPABASE_PROD_DB_HOST")
        self.password = setting(settings, "SUPABASE_PROD_DB_PASSWORD")
        self.ca = Path(setting(settings, "SUPABASE_PROD_DB_CA"))
        if self.host != POOLER_HOST or not self.ca.is_absolute() or not self.ca.is_file():
            raise StoreError("Configure the reviewed Production pooler and an absolute CA file path.")
        if self.password == settings.get("SUPABASE_TEST_WRITER_PASSWORD"):
            raise StoreError("Use a separate Production database credential.")
        self.uri = setting(settings, "MONGODB_PROD_URI")
        validate_atlas_uri(self.uri, setting(settings, "MONGODB_PROD_HOST"))
        if self.uri == settings.get("MONGODB_TEST_URI"):
            raise StoreError("Use a separate Production Atlas credential.")
        try:
            self.owner = str(UUID(setting(settings, "SUPABASE_PROD_OWNER_UUID")))
            categories = json.loads(setting(settings, "SUPABASE_PROD_CATEGORY_IDS"))
            self.categories = {name.strip().casefold(): str(UUID(value)) for name, value in categories.items()}
            if not self.categories or len(self.categories) != len(categories) or "" in self.categories:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise StoreError("Invalid Production owner UUID or category mapping.") from None
        gate = settings.get("SPENDING_PROD_WRITES_ENABLED", "disabled")
        if gate not in ("disabled", "verified"):
            raise StoreError("Invalid SPENDING_PROD_WRITES_ENABLED.")
        self.writes = gate == "verified"
        self.supports_dated_expenses = False
        self.smoke_only = settings.get("SPENDING_PROD_SMOKE_ONLY", "0") == "1"
        if self.smoke_only and set(self.categories) != {"food"}:
            raise StoreError("Production smoke mode requires only the verified Food category.")
        self._smoke_lock = Lock()
        self._smoke_key: str | None = None

    def postgres(self):
        import psycopg

        return psycopg.connect(
            host=self.host, hostaddr="", port=5432, dbname="postgres",
            user=f"{LOGIN}.{PROJECT_REF}", password=self.password,
            sslmode="verify-full", sslrootcert=str(self.ca), connect_timeout=5,
            gssencmode="disable", options="-c statement_timeout=6000",
        )

    def mongo(self) -> MongoClient:
        return atlas_client(self.uri)

    @staticmethod
    def check_writer(connection) -> None:
        if not 170000 <= connection.info.server_version < 180000:
            raise StoreError("Production requires a verified PostgreSQL 17 server.")
        wrapper, original = writer_function_oids(connection)
        for expected_role, expected_execute in ((LOGIN, False), (WRITER, True)):
            if expected_execute:
                connection.execute("SET LOCAL ROLE spending_discord_expense_writer")
            row = connection.execute("""
                SELECT current_user, session_user,
                       has_function_privilege(current_user, %s::oid, 'EXECUTE'),
                       has_function_privilege(current_user, %s::oid, 'EXECUTE'),
                       rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication
                           OR rolinherit OR rolcanlogin <> (current_user = session_user),
                       pg_has_role(current_user, 'spending_discord_expense_owner', 'MEMBER'),
                       EXISTS (
                         SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                         WHERE ((n.nspname='public' AND c.relname IN ('users','categories',
                             'transactions','daily_summaries','spending_insights','report_rebuild_state'))
                             OR (n.nspname='spending_private' AND c.relname='production_discord_replay'))
                         AND (has_any_column_privilege(current_user, c.oid, 'SELECT,INSERT,UPDATE,REFERENCES')
                              OR has_table_privilege(current_user, c.oid, 'DELETE,TRUNCATE,TRIGGER,MAINTAIN'))
                       )
                FROM pg_roles WHERE rolname = current_user
                """, (wrapper, original)).fetchone()
            if row != (expected_role, LOGIN, expected_execute, False, False, False, False):
                raise StoreError("Production SQL writer permissions failed verification.")

    def preflight(self) -> None:
        with self.postgres() as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            self.check_writer(connection)
            secure, = connection.execute("""
                SELECT p.prosecdef AND pg_get_userbyid(p.proowner) = 'spending_discord_expense_owner'
                   AND 'search_path=pg_catalog, pg_temp' = ANY(p.proconfig)
                   AND (
                       SELECT count(*) = 6 FROM pg_class c
                       WHERE c.relnamespace = 'public'::regnamespace AND c.relrowsecurity
                          AND c.relname IN ('users','categories','transactions',
                              'daily_summaries','spending_insights','report_rebuild_state')
                   )
                   AND NOT EXISTS (
                       SELECT FROM aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) AS acl
                       WHERE acl.privilege_type = 'EXECUTE'
                         AND acl.grantee <> p.proowner
                         AND (acl.grantee <> to_regrole('spending_discord_expense_writer')::oid
                              OR acl.is_grantable)
                   )
                   AND NOT EXISTS (
                       SELECT FROM pg_roles AS api
                       WHERE api.rolname IN ('anon', 'authenticated', 'authenticator', 'service_role')
                         AND (has_function_privilege(api.oid, p.oid, 'EXECUTE')
                           OR pg_has_role(api.oid, 'spending_discord_expense_writer', 'SET')
                           OR pg_has_role(api.oid, 'spending_discord_expense_owner', 'SET'))
                   )
                   AND NOT EXISTS (
                       SELECT FROM pg_roles AS owner
                       WHERE owner.oid = p.proowner
                         AND (owner.rolcanlogin OR owner.rolsuper OR owner.rolbypassrls
                           OR has_schema_privilege(owner.oid, 'spending_private', 'CREATE'))
                   )
                FROM pg_proc AS p WHERE p.oid = to_regprocedure(%s)
                """, (SIGNATURE,)).fetchone()
            if secure is not True:
                raise StoreError("Production replay function security checks failed.")
            self.supports_dated_expenses, = connection.execute(
                "SELECT strpos(pg_get_functiondef(to_regprocedure(%s)), %s) > 0",
                (SIGNATURE, BOOKED_DATE_MIGRATION_MARKER),
            ).fetchone()
        with self.mongo() as client:
            client.admin.command("ping")
            verify_runtime(client[DATABASE])

    def list_expenses(self, actor: int) -> list[Transaction]:
        raise StoreError("View Production spending in the authenticated dashboard.")

    def event(self, expense: Expense) -> dict:
        if expense.actor != self.actor or expense.application != self.application:
            raise StoreError("Discord event is outside the Production scope.")
        now = datetime.now(timezone.utc)
        if not 0 < expense.interaction < 2**64:
            raise StoreError("Invalid Discord interaction ID.")
        if expense.occurred_at.utcoffset() is None or expense.occurred_at > now + timedelta(minutes=2):
            raise StoreError("Discord event is outside the acceptance window.")
        if expense.occurred_at < now - timedelta(days=1):
            if not self.supports_dated_expenses:
                raise StoreError("ระบบยังไม่เปิดให้กรอกวันที่ย้อนหลังเกิน 24 ชั่วโมง")
            received = datetime.fromtimestamp(((expense.interaction >> 22) + DISCORD_EPOCH_MS) / 1000, timezone.utc)
            if not now - timedelta(days=1) <= received <= now + timedelta(minutes=2):
                raise StoreError("Discord event is outside the acceptance window.")
        category = self.categories.get(expense.category.strip().casefold())
        if not category:
            raise StoreError("Select a configured Production category.")
        return {
            "_id": f"{expense.application}:{expense.interaction}", "owner": self.owner,
            "actor": str(expense.actor), "application": str(expense.application),
            "interaction": str(expense.interaction),
            "occurred_at": expense.occurred_at.astimezone(timezone.utc).isoformat(),
            "amount": format(parse_expense_amount(str(expense.amount)), ".2f"),
            "category": category, "note": validate_expense_description(expense.note),
        }

    def promote(self, collection, event: dict) -> None:
        identity = {key: event[key] for key in (
            "_id", "owner", "actor", "application", "interaction", "occurred_at", "amount", "category", "note"
        )}
        if (identity["owner"] != self.owner or identity["actor"] != str(self.actor)
                or identity["application"] != str(self.application)
                or identity["category"] not in self.categories.values()
                or identity["_id"] != f"{identity['application']}:{identity['interaction']}"):
            raise StoreError("Pending event is outside the Production scope.")
        digest = sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        with self.postgres() as connection:
            self.check_writer(connection)
            transaction_id, = connection.execute(
                f"SELECT {PROMOTE}(%s,%s,%s,%s,%s,%s,%s,%s)",
                (event["actor"], event["application"], event["interaction"],
                 datetime.fromisoformat(event["occurred_at"]), parse_expense_amount(event["amount"]),
                 UUID(event["category"]), UUID(event["owner"]), digest),
            ).fetchone()
        collection.update_one({"_id": event["_id"], "owner": self.owner, "status": "pending"},
                              {"$set": {"status": "committed", "transaction_id": str(transaction_id),
                                        "expires_at": datetime.now(timezone.utc) + timedelta(days=7)}})

    def save(self, expense: Expense) -> None:
        if not self.writes:
            raise StoreError("Production writes are disabled.")
        event = self.event(expense)
        if self.smoke_only:
            if (expense.category.strip().casefold(), event["amount"], event["note"]) != (
                "food", "1.00", "PRODUCTION SMOKE TEST"
            ):
                raise StoreError("Only the approved Production smoke expense is allowed.")
            with self._smoke_lock:
                if self._smoke_key not in (None, event["_id"]):
                    raise StoreError("The Production smoke expense has already been accepted.")
                self._smoke_key = event["_id"]
        try:
            with self.mongo() as client:
                collection = client[DATABASE][COLLECTION]
                try:
                    now = datetime.now(timezone.utc)
                    collection.insert_one({**event, "status": "pending", "retry_after": now,
                                           "expires_at": now + timedelta(days=8)})
                except DuplicateKeyError:
                    existing = collection.find_one({"_id": event["_id"], "owner": self.owner})
                    if not existing or any(existing.get(key) != value for key, value in event.items()):
                        raise StoreError("Discord event conflicts with an existing event.") from None
                    if existing.get("status") == "committed":
                        return
                self.promote(collection, event)
        except StoreError:
            raise
        except Exception:
            raise StoreError("Save could not be confirmed. Check the dashboard before submitting again.") from None

    def recover(self, limit: int = 20) -> tuple[int, int]:
        if not self.writes or not 1 <= limit <= 100:
            raise StoreError("Production recovery is disabled or the batch size is invalid.")
        completed = failed = 0
        scope = {"owner": self.owner}
        if self.smoke_only:
            with self._smoke_lock:
                if self._smoke_key is None:
                    return 0, 0
                scope["_id"] = self._smoke_key
        with self.mongo() as client:
            collection = client[DATABASE][COLLECTION]
            cutoff = datetime.now(timezone.utc)
            pending = collection.find({
                **scope, "status": "pending",
                "retry_after": {"$lte": cutoff}, "expires_at": {"$gt": cutoff},
            }).sort([("retry_after", 1), ("_id", 1)]).limit(limit)
            for event in pending:
                try:
                    self.promote(collection, event)
                    completed += 1
                except Exception:
                    failed += 1
                    collection.update_one(
                        {"_id": event["_id"], "owner": self.owner, "status": "pending",
                         "retry_after": {"$lte": cutoff}},
                        {"$set": {"retry_after": datetime.now(timezone.utc) + timedelta(minutes=5)}},
                    )
        return completed, failed
