"""Local evidence and bounded read-only command execution."""

import base64
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


DATA = Path(__file__).parent
SSH_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
DEVICE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,31}")


def now():
    return datetime.now(timezone.utc).isoformat()


def atomic_write(path, text):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(text.encode("utf-8"))
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def save_json(path, data):
    atomic_write(path, json.dumps(data, indent=2, allow_nan=False) + "\n")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def query(args, *, script=None, timeout=5):
    """Return decoded output in memory only. Errors contain no remote output."""
    try:
        executable = shutil.which(args[0]) or args[0]
        result = subprocess.run([executable, *args[1:]], input=script.encode("utf-8") if script else None,
                                stdin=subprocess.DEVNULL if script is None else None,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=True)
    except FileNotFoundError as error:
        raise ValueError(f"{args[0]} is unavailable") from error
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"{args[0]} observation timed out") from error
    except (OSError, subprocess.CalledProcessError) as error:
        raise ValueError(f"{args[0]} observation failed") from error
    return result.stdout.decode("utf-8-sig", errors="replace")


def ssh_command(alias, *arguments):
    if not isinstance(alias, str) or not SSH_ALIAS.fullmatch(alias):
        raise ValueError("use a trusted SSH config alias")
    if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", value) for value in arguments):
        raise ValueError("invalid read-only observation argument")
    return ["ssh", "-T", "-x", "-a", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "ClearAllForwardings=yes", "-o", "PermitLocalCommand=no", "-o", "ConnectTimeout=3",
            "-o", "ServerAliveInterval=2", "-o", "ServerAliveCountMax=2", "--", alias,
            "sh", "-s", "--", *arguments]


def linux_route(address):
    route = json.loads(query(["ip", "-j", "route", "get", address], timeout=3))
    if len(route) != 1 or not route[0].get("dev"):
        raise ValueError("the outgoing interface is ambiguous")
    row = route[0]
    return {key: row.get(key) for key in ("dev", "gateway", "prefsrc")}


def windows_route(address, *, wireless=False):
    address = str(ipaddress.ip_address(address))
    if "%" in address and not re.fullmatch(r"[A-Za-z0-9_.%-]+", address):
        raise ValueError("invalid address scope")
    script = (DATA / "wireless_windows.ps1").read_text(encoding="utf-8")
    script = "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n" + script
    script = script.replace("__TARGET__", address).replace("__MODE__", "wireless" if wireless else "route")
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return json.loads(query([("powershell" if os.name == "nt" else "powershell.exe"), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                            timeout=8))


def wsl_mode():
    try:
        value = query(["wslinfo", "--networking-mode"], timeout=2).strip().lower()
        return value if value in ("nat", "mirrored", "virtioproxy", "none", "bridged") else "unknown"
    except ValueError:
        return "unknown"
