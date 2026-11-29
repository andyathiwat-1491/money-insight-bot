"""Run one credentialed MongoDB Atlas ping using the local .env file."""

import logging
import warnings
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from dotenv import dotenv_values
from pymongo import MongoClient
from pymongo.errors import (
    ConfigurationError,
    ConnectionFailure,
    InvalidURI,
    OperationFailure,
    PyMongoError,
)

EXPECTED_DATABASE = "spending_behavior"
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
TIMEOUT_MS = 5_000


def report(database: str, category: str, authentication: str) -> int:
    successful = category == "none"
    print(f"Connection: {'successful' if successful else 'failed'}")
    print(f"Error category: {category}")
    print(f"Database: {database}")
    print(f"Authentication: {authentication}")
    return 0 if successful else 1


def main() -> int:
    # Driver diagnostics may include connection details. Emit only fixed labels.
    logging.disable(logging.CRITICAL)
    warnings.filterwarnings("ignore")
    database = "not verified"
    try:
        config = dotenv_values(ENV_FILE, interpolate=False)
        if config.get("MONGODB_DATABASE") != EXPECTED_DATABASE:
            return report(database, "database configuration mismatch", "not verified")
        database = EXPECTED_DATABASE

        uri = config.get("MONGODB_URI") or ""
        parts = urlsplit(uri)
        if parts.scheme not in {"mongodb", "mongodb+srv"} or not parts.netloc:
            return report(database, "invalid connection configuration", "not verified")

        # A credential-free ping can succeed, so require a password-based URI.
        options = {key.lower(): value.upper() for key, value in parse_qsl(parts.query)}
        if any(options.get(key) == "TRUE" for key in (
            "tlsinsecure", "tlsallowinvalidcertificates", "tlsallowinvalidhostnames"
        )):
            return report(database, "unsafe TLS configuration", "not verified")
        mechanism = options.get("authmechanism", "DEFAULT")
        if not parts.username or not parts.password or mechanism not in {
            "DEFAULT", "SCRAM-SHA-1", "SCRAM-SHA-256"
        }:
            return report(database, "password authentication not configured", "not verified")

        with MongoClient(
            uri,
            tls=True,
            connectTimeoutMS=TIMEOUT_MS,
            serverSelectionTimeoutMS=TIMEOUT_MS,
            timeoutMS=TIMEOUT_MS,
        ) as client:
            client.admin.command("ping")
    except OperationFailure as error:
        if error.code == 18 or (error.code == 8000 and "auth" in str(error).lower()):
            return report(database, "authentication rejected", "failed")
        return report(database, "server rejected the operation", "not verified")
    except ConnectionFailure:
        return report(database, "network or connection timeout", "not verified")
    except InvalidURI:
        return report(database, "invalid connection configuration", "not verified")
    except ConfigurationError:
        return report(database, "driver configuration or DNS resolution", "not verified")
    except (OSError, ValueError):
        return report(database, "invalid local configuration", "not verified")
    except PyMongoError:
        return report(database, "driver error", "not verified")
    return report(database, "none", "succeeded")


if __name__ == "__main__":
    raise SystemExit(main())
