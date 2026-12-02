"""Load the current Windows user's Atlas credential for a read-only runtime check."""

import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
VAULT = Path(os.environ["LOCALAPPDATA"]) / "MoneyInsightRecovery" / "AtlasRuntime"


def main() -> int:
    # SecureString uses the current Windows user's DPAPI keys. The helper returns
    # the value only through a private pipe to this Python process.
    command = (
        "$ErrorActionPreference='Stop'; "
        "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
        "$s=[Console]::In.ReadToEnd().Trim() | ConvertTo-SecureString; "
        "$p=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($s); "
        "try {[Console]::Out.Write([Runtime.InteropServices.Marshal]::PtrToStringBSTR($p))} "
        "finally {[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($p)}"
    )
    try:
        host = (VAULT / "MONGODB_PROD_HOST").read_text(encoding="ascii").strip()
        uri = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            input=(VAULT / "MONGODB_PROD_URI.dpapi").read_bytes(),
            capture_output=True, check=True, timeout=15,
        ).stdout.decode("utf-8")
        parsed = urlsplit(uri)
        if (parsed.hostname != host or host.split(".")[0] != "ai-spending-cluster"
                or parsed.username != "money_insight_runtime"):
            raise ValueError
        environment = {**os.environ, "MONGODB_PROD_URI": uri, "MONGODB_PROD_HOST": host,
                       "SPENDING_PROD_WRITES_ENABLED": "disabled"}
        return subprocess.run(
            [sys.executable, "-B", "-m", "database.mongodb.verify_production_queue", "--runtime"],
            cwd=ROOT, env=environment, timeout=30,
        ).returncode
    except (OSError, ValueError, subprocess.SubprocessError):
        print("Could not load or verify the protected Atlas runtime credential.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
