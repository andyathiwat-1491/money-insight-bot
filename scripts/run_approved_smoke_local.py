"""Execute the authorized smoke test after its read-only checks pass."""

import asyncio
import logging
from decimal import Decimal
from uuid import UUID

import psycopg

from discord_bot.bot import MoneyInsightBot
from services.production import COLLECTION, DATABASE, ProductionStore
from test_supabase_production_connection import HOST, PORT, USER
from onboard_smoke_test_owner_approved_local import verify_session
from verify_smoke_test_owner_local import ReadinessError


class SmokeBot(MoneyInsightBot):
    async def setup_hook(self) -> None:
        if self.application_id != self.store.application:
            raise ReadinessError("Connected Discord application differs from the approved app.")
        commands = await self.tree.fetch_commands(guild=self.development_guild)
        if not {"help", "expense"} <= {command.name for command in commands if command.type.value == 1}:
            raise ReadinessError("Required Discord guild slash commands are missing.")
        guild = await self.fetch_guild(self.store.guild)
        member = await guild.fetch_member(self.store.actor)
        if guild.name != "Money Insight Lab" or member.bot or member.pending or not any(
            name and name.casefold() == "andrew" for name in (member.name, member.global_name, member.nick)
        ):
            raise ReadinessError("The configured Discord actor did not match the authorized TEST member.")
        self.recover_pending.start()


def read_event(store: ProductionStore) -> dict | None:
    key = store._smoke_key
    if key is None:
        return None
    with store.mongo() as client:
        return client[DATABASE][COLLECTION].find_one({"_id": key, "owner": store.owner})


async def listen(store: ProductionStore, token: str, report) -> dict:
    bot = SmokeBot(store.guild, store, store.actor)
    async with bot:
        task = asyncio.create_task(bot.start(token, reconnect=False))
        try:
            async with asyncio.timeout(25):
                while not bot.is_ready():
                    if task.done():
                        await task
                        raise ReadinessError("Discord gateway stopped before becoming ready.")
                    await asyncio.sleep(0.5)
            report("BOT READY: submit exactly one approved /expense from the TEST Discord account.")
            async with asyncio.timeout(240):
                while True:
                    if task.done():
                        await task
                        raise ReadinessError("Discord gateway stopped during the smoke window.")
                    event = await asyncio.to_thread(read_event, store)
                    if event and event.get("status") == "committed":
                        return event
                    await asyncio.sleep(2)
        finally:
            await bot.close()
            await asyncio.gather(task, return_exceptions=True)
            report("Discord bot and recovery stopped.")


def run(store: ProductionStore, settings, test_reader, main_reader, test_token, main_token, main_owner, password,
        ca, main_before, ledger_before, report) -> None:
    token = (settings.get("DISCORD_PROD_BOT_TOKEN") or settings.get("DISCORD_BOT_TOKEN") or "").strip()
    if not token or token.startswith("<") or store.writes or not store.smoke_only:
        raise ReadinessError("Verified local Discord token or the disabled TEST-only gate is unavailable.")
    logging.disable(logging.CRITICAL)
    store.writes = True
    try:
        event = asyncio.run(listen(store, token, report))
        with store.mongo() as client:
            collection = client[DATABASE][COLLECTION]
            if collection.count_documents({"owner": store.owner}) != 1:
                raise ReadinessError("Expected exactly one TEST Atlas event before replay.")
            store.promote(collection, event)
            if (collection.count_documents({"owner": store.owner}) != 1
                    or collection.find_one({"_id": event["_id"]}, {"transaction_id": 1}).get("transaction_id")
                    != event["transaction_id"]):
                raise ReadinessError("Atlas event count or linked transaction changed on replay.")
    finally:
        store.writes = False
        report("Temporary TEST write gate disabled.")
    with psycopg.connect(host=HOST, hostaddr="", port=PORT, dbname="postgres", user=USER, password=password,
                         sslmode="verify-full", sslrootcert=str(ca), gssencmode="disable",
                         autocommit=True, connect_timeout=10) as db:
        db.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        try:
            transaction = db.execute("""
                SELECT t.id, t.user_id, t.amount, t.currency, c.name, t.verification_status, t.processing_status
                FROM spending_private.production_discord_replay AS r
                JOIN public.transactions AS t ON t.id=r.transaction_id
                JOIN public.categories AS c ON c.id=t.category_id AND c.user_id=t.user_id
                WHERE r.application_id=%s AND r.interaction_id=%s
            """, (event["application"], event["interaction"])).fetchall()
            if transaction != [(UUID(event["transaction_id"]), UUID(store.owner), Decimal("1.00"),
                                "THB", "Food", "verified", "processed")]:
                raise ReadinessError("Ledger and transaction do not match the approved TEST expense.")
            ledger_after, = db.execute("""
                SELECT count(*) FROM spending_private.production_discord_replay WHERE application_id=%s
            """, (event["application"],)).fetchone()
            if ledger_after != ledger_before + 1:
                raise ReadinessError("Unexpected number of new application ledger entries.")
            for owner, expected in ((main_owner, main_before), (UUID(store.owner), (1, Decimal("1.00")))):
                actual = db.execute("""
                    SELECT count(*), COALESCE(sum(amount),0) FROM public.transactions
                    WHERE user_id=%s AND transaction_type='expense' AND verification_status='verified'
                    AND processing_status='processed' AND currency='THB'
                """, (owner,)).fetchone()
                if actual != expected:
                    raise ReadinessError("MAIN or TEST transaction totals differ from expected.")
        finally:
            db.execute("ROLLBACK")
    verify_session(main_reader, main_token, main_owner, UUID(store.owner))
    verify_session(test_reader, test_token, UUID(store.owner), main_owner)
    test_reader.session_token = test_token
    try:
        expenses, categories = test_reader.expenses_and_categories(0)
    finally:
        test_reader.session_token = ""
    if len(expenses) != 1 or expenses[0].amount != Decimal("1.00") or categories != ("Food",):
        raise ReadinessError("The TEST session did not return the expected dashboard data.")
    report("Atlas 1, replay ledger 1, TEST expense 1 at THB 1.00; MAIN unchanged; same-key replay PASS.")
    report("TEST dashboard data source and bidirectional RLS: PASS. Visual verification pending.")
    report("SMOKE CLOUD PIPELINE: PASS.")
