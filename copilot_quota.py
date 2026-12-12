"""Read the allowance of the account signed in to GitHub Copilot CLI."""
import io
import json
import os
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from quota import number


def copilot_executable():
    local = os.environ.get("LOCALAPPDATA")
    if local:
        # Launch the runtime directly so the VS Code shim cannot leave a child running on timeout.
        native = Path(local) / "GitHubCopilotCLI" / "copilot.exe"
        if native.is_file():
            return str(native)
    cli = shutil.which("copilot")
    return cli if cli and Path(cli).parent.name != "copilot-shim" else None


def rpc_quota(cli):
    body = b'{"jsonrpc":"2.0","id":1,"method":"account.getQuota","params":{}}'
    request = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body
    process = subprocess.run(
        [cli, "--headless", "--stdio", "--no-auto-update", "--log-level", "error"],
        input=request, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True,
    )
    stream = io.BytesIO(process.stdout)
    while line := stream.readline():
        if not line.lower().startswith(b"content-length:"):
            continue
        length = int(line.split(b":", 1)[1])
        while stream.readline() not in (b"\r\n", b"\n", b""):
            pass
        message = json.loads(stream.read(length))
        if message.get("id") == 1:
            return message.get("result")
    return None


def copilot_window(result, now):
    snapshots = result.get("quotaSnapshots") if isinstance(result, dict) else None
    if not isinstance(snapshots, dict):
        return None
    for key in ("premium_interactions", "chat"):
        snapshot = snapshots.get(key)
        if not isinstance(snapshot, dict):
            continue
        entitlement = snapshot.get("entitlementRequests")
        if snapshot.get("isUnlimitedEntitlement") is True or entitlement == -1:
            used = 0
        elif snapshot.get("hasQuota") is True or number(entitlement):
            remaining = number(snapshot.get("remainingPercentage"))
            if remaining is None or remaining > 100:
                continue
            used = 100 - remaining
        else:
            continue

        month = datetime.fromtimestamp(now, timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        next_month = (month + timedelta(days=32)).replace(day=1)
        try:
            reset = datetime.fromisoformat(snapshot.get("resetDate"))
            reset_at = reset.replace(tzinfo=reset.tzinfo or timezone.utc).timestamp()
        except (ValueError, TypeError, OverflowError, OSError):
            reset_at = 0
        # Some CLI versions report their fetch time in resetDate. GitHub renews the allowance at UTC month start.
        return {
            "used_percentage": used,
            "resets_at": reset_at if reset_at > now else next_month.timestamp(),
            "window_seconds": (next_month - month).total_seconds(),
        }
    return None


def copilot_quota():
    cli = copilot_executable()
    if cli:
        try:
            return copilot_window(rpc_quota(cli), time.time())
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
            pass
    return None
