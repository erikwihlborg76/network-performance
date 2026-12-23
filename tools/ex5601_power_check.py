#!/usr/bin/env python3
"""Read-only Zyxel EX5601-T0 Wi-Fi check for Linux/WSL with Python 3.8+ and ssh.

Examples
  python3 tools/ex5601_power_check.py root@ap.example
  python3 tools/ex5601_power_check.py --file /path/to/factory.bin

SSH mode verifies the exact 2 MiB Factory dump against a device-side SHA-256.
OpenSSH prompts for authentication and requires a trusted device host key.
The backup, checksum and report are saved in a private Linux directory.
Inspect saved backups offline with --file. Keep the binary and report private.
"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

SIZE = 0x200000
MT7986_ID = 0x7986
MT76_2G_START = 0x441
MT76_5G_START = 0x445
CHAINS = 4
GROUPS_5G = 5
SSH_TIMEOUT_SECONDS = 120
REMOTE = r"""
set -eu
fail() { echo "$1" >&2; exit 1; }
board=$(cat /tmp/sysinfo/board_name)
case "$board" in
  zyxel,ex5601-t0-ubootmod|zyxel,ex5601-t0-stock) ;;
  *) fail "Unexpected board: $board" ;;
esac
part=$(awk '
  tolower($4) == "\"factory\"" {
    count++
    if ($1 ~ /^mtd[0-9]+:$/ && tolower($2) == "00200000")
      partition = substr($1, 1, length($1) - 1)
  }
  END {
    if (count != 1 || partition == "") exit 1
    print partition
  }
' /proc/mtd) || fail "Expected one 2 MiB Factory MTD"
dev=/dev/${part}ro
[ -c "$dev" ] || dev=/dev/$part
[ -c "$dev" ] || fail "Missing MTD character device"
printf 'Board %s   Source %s\n' "$board" "$dev"
grep -E '^DISTRIB_(ID|RELEASE|REVISION)=' /etc/openwrt_release 2>/dev/null || :
awk '$1 ~ /^(mt_wifi|mt7915e|mt76|mt_wifi_ap|mt_wifi_mt7986|mt7986_wifi)$/ {print "Module", $1}' /proc/modules 2>/dev/null || :
echo 'UCI radio settings'
uci -q show wireless | grep -E '^wireless\.[^.]+(=wifi-device$|\.(type|phy|band|country|channel|htmode|txpower|disabled)=)' || :
echo 'MediaTek settings if available'
for f in /etc/wireless/*/*.dat /etc/wireless/*.dat; do
  [ -f "$f" ] || continue
  grep -HE '^(CountryCode|Channel|TxPower|PERCENTAGEenable|SKUenable|IEEE80211H|DfsEnable|DfsZeroWait)=' "$f" || :
done
if command -v iwinfo >/dev/null 2>&1; then
  echo 'Driver reports'
  iwinfo 2>/dev/null | awk '/ESSID:/ {dev=$1} /Channel:|Tx-Power:/ {if ($0 !~ /ESSID:/) print dev,$0}' || :
fi
sum=$(sha256sum "$dev") || fail "Unable to hash factory"
printf 'FACTORY-SHA256 %s\n' "${sum%% *}"
cat "$dev"
"""


def inspect(data):
    if len(data) != SIZE:
        raise ValueError("Expected exactly 2,097,152 bytes")
    chip = int.from_bytes(data[:2], "little")
    if chip != MT7986_ID:
        return f"Unexpected EEPROM ID 0x{chip:04X}. Skipping all table interpretations."

    rows = [
        "MT7986 EEPROM header at Factory offset 0x000.",
        "Raw hexadecimal bytes using the mt76 MT7976 reference layout.",
        "The proprietary mt_wifi firmware mapping remains unverified.",
        "Offsets are relative to the Factory partition. Values are raw bytes.",
        "",
    ]
    headings = ("2.4 GHz", "5G G0 (ch 36)", "5G G1", "5G G2 (ch 100)", "5G G3", "5G G4")
    rows.append("Chain  " + "  ".join(f"{label:<14}" for label in headings).rstrip())
    for chain in range(CHAINS):
        base_2g = MT76_2G_START + chain
        base_5g = MT76_5G_START + GROUPS_5G * chain
        offsets = [base_2g, *range(base_5g, base_5g + GROUPS_5G)]
        cells = [f"{data[offset]:02X} @ 0x{offset:03X}" for offset in offsets]
        rows.append(f"{chain:>5}  " + "  ".join(f"{cell:<14}" for cell in cells).rstrip())

    rows.append("")
    blocks = [
        ("2.4 GHz", data[MT76_2G_START:MT76_5G_START]),
        ("5 GHz", data[MT76_5G_START:MT76_5G_START + CHAINS * GROUPS_5G]),
    ]
    for band, block in blocks:
        if block == bytes(len(block)) or block == b"\xff" * len(block):
            rows.append(f"The {band} reference block is uniformly {block[0]:02X}.")
    rows.append("Keep the original Factory data intact.")
    return "\n".join(rows)


def unpack(raw):
    if len(raw) < SIZE:
        raise ValueError("Incomplete factory read")
    header, data = raw[:-SIZE], raw[-SIZE:]
    found = re.search(rb"^FACTORY-SHA256 ([0-9a-f]{64})\n\Z", header, re.MULTILINE)
    if not found or found[1].decode() != hashlib.sha256(data).hexdigest():
        raise ValueError("Incomplete transfer or checksum mismatch. No backup saved.")
    settings = header[:found.start()].decode("utf-8", "replace")
    return "".join(c for c in settings if c.isprintable() or c in "\n\t"), data

def save_backup(parent, data, report):
    # Stage privately and publish the completed backup directory in one rename.
    with tempfile.TemporaryDirectory(prefix=".ex5601-", dir=parent) as path:
        staging = Path(path)
        folder = staging.with_name(staging.name[1:])
        files = {
            "factory.bin": data,
            "factory.sha256": (hashlib.sha256(data).hexdigest() + "  factory.bin\n").encode(),
            "report.txt": report.encode(),
        }
        for name, content in files.items():
            dest = staging / name
            with os.fdopen(os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
                out.write(content)
        staging.rename(folder)
    return folder


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("host", nargs="?", help="SSH host, for example root@ap.example")
    choice.add_argument("--file", type=Path, help="inspect a local 2 MiB Factory backup")
    parser.add_argument("--output-dir", type=Path, help="existing private backup parent (default: Linux home)")
    args = parser.parse_args(argv)
    if args.file is not None:
        if args.output_dir is not None:
            parser.error("--output-dir applies to SSH collection")
        with args.file.open("rb") as src:
            print(inspect(src.read(SIZE + 1)))
        return

    if not re.fullmatch(r"(?:[a-zA-Z0-9_]+@)?[a-zA-Z0-9][a-zA-Z0-9._-]*", args.host):
        parser.error("Use a hostname or IPv4 address with optional user@ prefix")
    parent = args.output_dir or Path.home()
    if not parent.is_dir():
        parser.error("--output-dir must be an existing directory")
    command = [
        "ssh", "-T", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=12",
        "--", args.host, "sh", "-s",
    ]
    result = subprocess.run(
        command, input=REMOTE.encode(), stdout=subprocess.PIPE,
        timeout=SSH_TIMEOUT_SECONDS, check=True,
    )
    settings, data = unpack(result.stdout)
    report = settings + "\n" + inspect(data) + "\n"
    folder = save_backup(parent, data, report)
    print(report)
    print(f"Verified backup and report saved in {folder}. Keep factory.bin private.")


if __name__ == "__main__":
    try:
        main()
    except subprocess.TimeoutExpired:
        sys.exit(f"SSH collection timed out after {SSH_TIMEOUT_SECONDS} seconds. No backup saved.")
    except subprocess.CalledProcessError as e:
        sys.exit(f"SSH or remote read failed (status {e.returncode}).")
    except (OSError, ValueError) as e:
        sys.exit(str(e))
