"""Check the Production Discord install with GET requests only."""

import argparse
import json
import sys
from getpass import GetPassWarning
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from verify_smoke_test_owner_local import ROOT, ReadinessError, ask, ask_discord, config
from services.supabase_read import NoRedirect

STATUS = ROOT / ".local-archive" / "smoke-test-discord.log"


def report(message: str) -> None:
    print(message, flush=True)
    with STATUS.open("a", encoding="utf-8") as log:
        log.write(message + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-existing-token", action="store_true",
                        help="Check the existing local DISCORD_BOT_TOKEN against the intended app without promoting it.")
    parser.add_argument("--guild-only", action="store_true",
                        help="Prompt only for the guild and verify the bot's membership.")
    args = parser.parse_args()
    STATUS.write_text("", encoding="utf-8")
    stage = "local input"
    try:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise ReadinessError("Use the visible PowerShell window.")
        settings = config()
        attempts: dict[str, int] = {}
        if settings.get("SPENDING_PROD_WRITES_ENABLED", "disabled") != "disabled":
            raise ReadinessError("Production write gate is not closed.")

        def configured(field: str, valid) -> str:
            value = settings.get(field, "").strip()
            return value if valid(value) else ask(attempts, field, valid, "Check the value and try again.")

        def snowflake(value: str) -> bool:
            return (value.isascii() and value.isdecimal() and 0 < len(value) <= 20
                    and not value.startswith("0") and int(value) < 2**64)

        def token_format(value: str) -> bool:
            return bool(value) and not value.startswith("<") and value.count(".") == 2 and not any(
                char.isspace() for char in value
            )

        if args.guild_only:
            token = (settings.get("DISCORD_PROD_BOT_TOKEN") or settings.get("DISCORD_BOT_TOKEN") or "").strip()
            application = settings.get("DISCORD_PROD_APPLICATION_ID", "").strip()
            if not token_format(token) or not snowflake(application):
                raise ReadinessError("Previously verified local bot token or application ID is unavailable.")
        else:
            field = "DISCORD_BOT_TOKEN" if args.verify_existing_token else "DISCORD_PROD_BOT_TOKEN"
            token = configured(field, token_format)
            application = configured("DISCORD_PROD_APPLICATION_ID", snowflake)
        if not (args.verify_existing_token or args.guild_only) and token == settings.get("DISCORD_BOT_TOKEN"):
            raise ReadinessError("Production token matches the development token.")
        opener = build_opener(NoRedirect())

        def read(path: str):
            request = Request("https://discord.com/api/v10" + path,
                              headers={"Authorization": f"Bot {token}", "User-Agent": "MoneyInsightBot/1.0"},
                              method="GET")
            with opener.open(request, timeout=8) as response:
                return json.load(response)

        stage = "bot token and application"
        bot = read("/users/@me")
        if bot.get("bot") is not True or read("/oauth2/applications/@me").get("id") != application:
            raise ReadinessError("Bot token and configured Production application do not match.")
        report("Bot token and application match: PASS.")
        if args.guild_only:
            stage = "bot guild membership"
            while True:
                guild = ask(attempts, "DISCORD_PROD_GUILD_ID", snowflake,
                            "In Discord, use Copy Server ID and enter digits only.")
                try:
                    server = read(f"/guilds/{guild}")
                    if server.get("id") != guild or server.get("name") != "Money Insight Lab":
                        print("That server is not Money Insight Lab.", flush=True)
                        continue
                    member = read(f"/guilds/{guild}/members/{bot['id']}")
                    if member.get("user", {}).get("id") != bot["id"]:
                        raise ReadinessError("Discord did not confirm the authenticated bot as a member.")
                except HTTPError as error:
                    if error.code != 404:
                        raise
                    print("Discord returned HTTP 404. Check the server ID and confirm the bot is installed in that server.", flush=True)
                    continue
                report("DISCORD GUILD PREFLIGHT: PASS. Money Insight Lab and bot membership verified.")
                return 0
        guild = configured("DISCORD_PROD_GUILD_ID", snowflake)
        actor = ask_discord(attempts)
        main_actor = ask(attempts, "MAIN DISCORD USER ID", snowflake,
                         "Enter the numeric ID for the existing MAIN owner.")
        if actor == main_actor:
            raise ReadinessError("TEST Discord ID matches MAIN. Use the separate TEST identity.")
        stage = "guild membership"
        if read(f"/guilds/{guild}").get("name") != "Money Insight Lab":
            raise ReadinessError("The configured guild is not Money Insight Lab.")
        read(f"/guilds/{guild}/members/{bot['id']}")
        member = read(f"/guilds/{guild}/members/{actor}")
        if (member.get("user", {}).get("id") != actor or member["user"].get("bot")
                or member.get("pending")):
            raise ReadinessError("TEST actor is not an active human guild member.")
        report("Bot and TEST actor guild membership: PASS.")
        stage = "slash command registration"
        prefix = f"/applications/{application}/guilds/{guild}/commands"
        commands = read(prefix)
        if not {"help", "expense"} <= {command["name"] for command in commands if command["type"] == 1}:
            raise ReadinessError("The guild does not have both /help and /expense registered.")
        report("Guild /help and /expense registration: PASS.")
        report("DISCORD REST PREFLIGHT: PASS. Confirm command visibility from the TEST client's target channel.")
        return 0
    except ReadinessError as error:
        report(f"DISCORD REST PREFLIGHT: FAIL. {stage}. {error}")
    except HTTPError as error:
        report(f"DISCORD REST PREFLIGHT: FAIL. {stage}. HTTP {error.code}.")
    except (URLError, OSError, ValueError, KeyError, TypeError, EOFError, GetPassWarning, KeyboardInterrupt) as error:
        report(f"DISCORD REST PREFLIGHT: FAIL. {stage}. {type(error).__name__}.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
