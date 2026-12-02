"""Validate TEST Auth and Discord binding before saving report credentials."""

import argparse
import asyncio
from hashlib import sha256
import json
import re
import subprocess
from urllib.parse import urlencode
from urllib.error import HTTPError, URLError

import aiohttp
import discord

from services.mvp import ROOT, StoreError, config
from services.production import ProductionReader, setting, snowflake


async def validate_discord(settings: dict[str, str], recipient: int) -> None:
    async with discord.Client(intents=discord.Intents.none()) as client:
        await client.login(setting(settings, "DISCORD_PROD_BOT_TOKEN"))
        if client.application_id != snowflake(settings, "DISCORD_PROD_APPLICATION_ID"):
            raise ValueError("Unexpected Discord application.")
        user = await client.fetch_user(recipient)
        if user.bot or "andrew" not in {user.name.casefold(), (user.global_name or "").casefold()}:
            raise ValueError("Unexpected TEST Discord recipient.")


def upstream_status(status: int) -> int:
    if status == 429:
        return 21
    if status >= 500:
        return 22
    return 23


SAFE_AUTH_CODES = {
    "invalid_credentials", "email_not_confirmed", "user_banned", "user_not_found",
    "validation_failed", "over_request_rate_limit", "over_email_send_rate_limit",
    "unexpected_failure", "email_provider_disabled", "provider_disabled", "bad_jwt",
}


def auth_http_failure(error: HTTPError, endpoint: str) -> tuple[int, dict]:
    try:
        payload = json.loads(error.read(8192))
        code = payload.get("error_code") or payload.get("code") if isinstance(payload, dict) else None
    except (ValueError, OSError, AttributeError):
        code = None
    status = upstream_status(error.code)
    if isinstance(code, str) and code in SAFE_AUTH_CODES:
        if endpoint == "password grant" and error.code in {400, 401, 403, 422}:
            if code == "invalid_credentials":
                status = 11
            elif code in {"email_not_confirmed", "user_banned", "user_not_found"}:
                status = 12
    else:
        code = "unavailable"
    return status, {"diagnostic": f"{endpoint}: HTTP {error.code}; Auth code: {code}."}


def validate_supabase(stage: str, settings: dict[str, str]) -> tuple[int, dict]:
    if stage == "key" and not re.fullmatch(
        r"sb_publishable_[A-Za-z0-9_-]+", settings.get("SUPABASE_PROD_PUBLISHABLE_KEY", "").strip()
    ):
        return 10, {}
    reader = ProductionReader(settings)
    if stage == "key":
        try:
            reader.request("/auth/v1/settings")
        except HTTPError as error:
            status, detail = auth_http_failure(error, "settings")
            return (10 if error.code in {401, 403} else status), detail
        return 0, {}

    email = settings.get("SUPABASE_PROD_REPORT_EMAIL", "").strip()
    password = settings.get("SUPABASE_PROD_REPORT_PASSWORD", "")
    fingerprint = (ROOT / ".local-archive" / "release-dashboard-owner.sha256").read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
        return 24, {}
    if "@" not in email or not password:
        return 12 if "@" not in email else 11, {}
    try:
        session = reader.request("/auth/v1/token?grant_type=password", body={"email": email, "password": password})
    except HTTPError as error:
        return auth_http_failure(error, "password grant")
    if not isinstance(session, dict) or not isinstance(session.get("access_token"), str) or not session["access_token"]:
        return 23, {"diagnostic": "password grant: invalid success response format."}
    reader.session_token = session["access_token"]
    try:
        token, owner = reader.authenticated_owner(0)
    except HTTPError as error:
        return auth_http_failure(error, "Auth user lookup")
    except (AttributeError, KeyError, TypeError, ValueError):
        return 23, {"diagnostic": "Auth user lookup: invalid response format."}
    if sha256(owner.encode("ascii")).hexdigest() != fingerprint:
        return 12, {}
    try:
        recipient = read_test_mapping(reader, token, owner)
    except HTTPError as error:
        return auth_http_failure(error, "PostgREST owner mapping")
    except StoreError:
        return 24, {"diagnostic": "PostgREST owner mapping: expected one bound TEST profile."}
    return 0, {"owner": owner, "recipient": recipient}


def read_test_mapping(reader: ProductionReader, token: str, owner: str) -> str:
    # The owner ID is a primary key. This lookup needs no cursor pagination.
    query = urlencode({"select": "discord_user_id", "id": f"eq.{owner}", "limit": "2"})
    profiles = reader.request(f"/rest/v1/users?{query}", token)
    if not isinstance(profiles, list) or len(profiles) != 1 or not isinstance(profiles[0], dict):
        raise StoreError("Expected one TEST profile.")
    recipient = str(profiles[0].get("discord_user_id", ""))
    if not re.fullmatch(r"[1-9][0-9]{0,19}", recipient) or int(recipient) >= 2**64:
        raise StoreError("Expected a valid TEST Discord mapping.")
    return recipient


async def validate_discord_stage(stage: str, settings: dict[str, str]) -> int:
    if stage == "recipient":
        try:
            recipient = snowflake(settings, "DISCORD_PROD_REPORT_OWNER_ID")
        except StoreError:
            return 10
        if str(recipient) != settings.get("SPENDING_EXPECTED_TEST_REPORT_RECIPIENT"):
            return 10
    token = settings.get("DISCORD_PROD_BOT_TOKEN", "").strip()
    if not token or token.startswith("<"):
        return 10 if stage == "bot" else 24
    async with discord.Client(intents=discord.Intents.none()) as client:
        try:
            await client.login(token)
        except discord.LoginFailure:
            return 10 if stage == "bot" else 24
        if client.application_id != snowflake(settings, "DISCORD_PROD_APPLICATION_ID"):
            return 10 if stage == "bot" else 24
        if stage == "recipient":
            user = await client.fetch_user(recipient)
            if user.bot or "andrew" not in {user.name.casefold(), (user.global_name or "").casefold()}:
                return 24
    return 0


def validate_stage(stage: str, settings: dict[str, str]) -> tuple[int, dict]:
    try:
        if stage in {"key", "auth"}:
            return validate_supabase(stage, settings)
        return asyncio.run(validate_discord_stage(stage, settings)), {}
    except HTTPError as error:
        return upstream_status(error.code), {}
    except discord.HTTPException as error:
        return upstream_status(error.status), {}
    except discord.RateLimited:
        return 21, {}
    except (URLError, TimeoutError, ConnectionError, aiohttp.ClientConnectionError):
        return 20, {"diagnostic": "Network/TLS connection failed or timed out."}
    except json.JSONDecodeError:
        return 23, {"diagnostic": "Service returned invalid JSON."}
    except (StoreError, FileNotFoundError):
        return 24, {}
    except Exception:
        return 23, {"diagnostic": "Unexpected local validation error."}

async def existing_application_token(settings: dict[str, str]) -> str | None:
    application = snowflake(settings, "DISCORD_PROD_APPLICATION_ID")
    candidates = dict.fromkeys(
        settings.get(key, "").strip() for key in ("DISCORD_PROD_BOT_TOKEN", "DISCORD_BOT_TOKEN")
    )
    for token in candidates:
        if not token or token.startswith("<"):
            continue
        async with discord.Client(intents=discord.Intents.none()) as client:
            try:
                await client.login(token)
            except discord.LoginFailure:
                continue
            if client.application_id == application:
                return token
    return None


def protect_token(token: str) -> str:
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "$ErrorActionPreference = 'Stop'; "
         "$secret = ConvertTo-SecureString ([Console]::In.ReadToEnd()) -AsPlainText -Force; "
         "try { ConvertFrom-SecureString $secret } finally { $secret.Dispose() }"],
        input=token, capture_output=True, text=True, timeout=15, check=True,
    )
    return result.stdout.strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--application-id", action="store_true")
    mode.add_argument("--check-local-bot-token", action="store_true")
    mode.add_argument("--protect-local-bot-token", action="store_true")
    mode.add_argument("--stage", choices=("key", "auth", "bot", "recipient"))
    args = parser.parse_args()
    settings = config()
    if args.stage:
        status, result = validate_stage(args.stage, settings)
        if status == 0 and result:
            print(json.dumps(result))  # Captured by the initializer, never written to its console.
        return status
    if args.application_id:
        try:
            application = snowflake(settings, "DISCORD_PROD_APPLICATION_ID")
        except Exception:
            return 1
        print(application)  # Captured by the initializer.
        return 0
    if args.check_local_bot_token or args.protect_local_bot_token:
        try:
            token = asyncio.run(existing_application_token(settings))
            if token and args.protect_local_bot_token:
                print(protect_token(token))  # Only DPAPI ciphertext is written to the pipe.
        except Exception:
            return 2
        if args.check_local_bot_token:
            print("TOKEN FOUND" if token else "NOT FOUND")
        return 0 if token else 1
    try:
        reader = ProductionReader(settings)
        reader.session_token = reader.login(
            setting(settings, "SUPABASE_PROD_REPORT_EMAIL"),
            setting(settings, "SUPABASE_PROD_REPORT_PASSWORD"),
        )
        token, owner = reader.authenticated_owner(0)
        fingerprint = ROOT / ".local-archive" / "release-dashboard-owner.sha256"
        if sha256(owner.encode("ascii")).hexdigest() != fingerprint.read_text(encoding="ascii").strip():
            raise ValueError("Unexpected TEST Auth identity.")
        recipient = snowflake(settings, "DISCORD_PROD_REPORT_OWNER_ID")
        if read_test_mapping(reader, token, owner) != str(recipient):
            raise ValueError("Discord recipient differs from TEST mapping.")
        asyncio.run(validate_discord(settings, recipient))
    except Exception:
        return 1
    print(owner)  # Consumed by the local setup process, which encrypts it without displaying it.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
