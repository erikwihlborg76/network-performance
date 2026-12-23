"""Read-only, route-specific wireless observations and comparison eligibility."""

import base64
from contextlib import contextmanager
import hashlib
import hmac
import os
from pathlib import Path
import re
import secrets
import sys

from . import observe


ARTIFACT = "wireless.json"
CONFIG = Path(os.environ.get("NETBENCH_WIRELESS_CONFIG") or
              Path(__file__).resolve().parents[2] / "config" / "wireless.local.json")
KEY = CONFIG.with_name("wireless-key.local.json")
MAC = re.compile(r"(?:[a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}")
CLIENT = ("ssid", "bssid", "state", "frequency_mhz", "band", "channel", "standard", "auth", "cipher",
          "width_mhz", "rx_rate_mbps", "tx_rate_mbps", "rssi_dbm", "quality_percent", "mcs", "nss", "guard_interval")
CONFIGURED = ("radio", "interface", "country", "band", "channel", "width_mhz", "htmode", "tx_power_dbm", "tx_power_percent", "encryption",
              "wmm", "ieee80211k", "ieee80211v", "ieee80211r", "bss_transition", "band_steering", "type")
EFFECTIVE = ("interface", "bssid", "driver", "channel", "frequency_mhz", "center_frequency_mhz", "width_mhz",
             "tx_power_dbm", "dfs_state", "dfs_cac_time_ms", "station_count", "station_tx_retries", "station_tx_failed")
STABLE_CLIENT = ("ssid", "band", "channel", "width_mhz", "auth", "cipher")
STABLE_AP = ("channel", "frequency_mhz", "center_frequency_mhz", "width_mhz", "tx_power_dbm")
STABLE_CONFIG = ("country", "band", "channel", "htmode", "tx_power_dbm", "tx_power_percent", "encryption", "wmm",
                 "ieee80211k", "ieee80211v", "ieee80211r", "bss_transition", "band_steering")
PHY = {4: "802.11a", 5: "802.11b", 6: "802.11g", 7: "802.11n", 8: "802.11ac",
       9: "802.11ad", 10: "802.11ax", 11: "802.11be"}


def fields(source, keys):
    return {key: source.get(key) for key in keys}


def frequency_channel(frequency):
    if not isinstance(frequency, int):
        return None, None
    if frequency == 2484:
        return "2.4 GHz", 14
    if 2412 <= frequency <= 2472:
        return "2.4 GHz", (frequency - 2407) // 5
    if 5000 <= frequency < 5925:
        return "5 GHz", (frequency - 5000) // 5
    if frequency == 5935:
        return "6 GHz", 2
    if 5955 <= frequency <= 7115:
        return "6 GHz", (frequency - 5950) // 5
    return None, None


def parse_iw(link_text, info_text):
    assoc = re.search(r"^Connected to ([0-9a-f:]{17})", link_text, re.M | re.I)
    if not assoc:
        return {"state": "disconnected"}
    link = {"state": "connected", "bssid": assoc[1].lower()}
    for key, pattern, convert in (
            ("ssid", r"^\s*SSID:\s*(.+)$", str),
            ("frequency_mhz", r"^\s*freq:\s*(\d+)", int),
            ("rssi_dbm", r"^\s*signal:\s*(-?\d+)\s*dBm", int),
            ("tx_rate_mbps", r"^\s*tx bitrate:\s*([\d.]+)\s*MBit/s", float),
            ("rx_rate_mbps", r"^\s*rx bitrate:\s*([\d.]+)\s*MBit/s", float)):
        match = re.search(pattern, link_text, re.M)
        if match:
            link[key] = convert(match[1])
    link["band"], link["channel"] = frequency_channel(link.get("frequency_mhz"))
    tx = re.search(r"^\s*tx bitrate:[^\n]+", link_text, re.M)
    if tx:
        text = tx[0]
        for marker, standard in (("EHT", "802.11be"), ("HE", "802.11ax"), ("VHT", "802.11ac"), ("MCS", "802.11n")):
            if re.search(r"\b" + marker + r"\b", text):
                link["standard"] = standard
                break
        for key, pattern in (("width_mhz", r"\b(\d+)\s*MHz"), ("mcs", r"\bMCS\s+(\d+)"), ("nss", r"\bNSS\s+(\d+)")):
            match = re.search(pattern, text)
            if match:
                link[key] = int(match[1])
        gi = re.search(r"\b(?:GI\s+(\d+)|(short GI))\b", text)
        if gi:
            link["guard_interval"] = gi[1] or gi[2]
    # The interface address identifies the tested station for a targeted AP query.
    address = re.search(r"^\s*addr\s+([0-9a-f:]{17})", info_text, re.M | re.I)
    if address:
        link["client_mac"] = address[1].lower()
    return link


def linux_client(address):
    route = observe.linux_route(address)
    interface = route["dev"]
    source = Path("/sys/class/net") / interface
    if not observe.DEVICE.fullmatch(interface):
        raise ValueError("the outgoing interface name cannot be queried")
    adapter = {"interface": interface, "adapter_id": interface}
    if not (source / "phy80211").exists() and not (source / "wireless").is_dir():
        return adapter, {}, "wired-or-virtual"
    adapter["driver"] = (source / "device/driver").resolve().name if (source / "device/driver").exists() else None
    try:
        extra = observe.query(["ethtool", "-i", interface], timeout=2)
        versions = dict(line.split(": ", 1) for line in extra.splitlines() if ": " in line)
        adapter["driver_version"] = versions.get("version")
        adapter["adapter"] = versions.get("driver")
    except ValueError:
        pass
    link = parse_iw(observe.query(["iw", "dev", interface, "link"], timeout=3),
                    observe.query(["iw", "dev", interface, "info"], timeout=3))
    if link["state"] == "connected":
        try:
            status = observe.query(["wpa_cli", "-i", interface, "status"], timeout=2)
            association = dict(line.split("=", 1) for line in status.splitlines() if "=" in line)
            if association.get("bssid", "").lower() == link["bssid"]:
                link.update(auth=association.get("key_mgmt"), cipher=association.get("pairwise_cipher"))
        except ValueError:
            pass
    return adapter, link, "verified"


def windows_client(address, machine):
    host = observe.windows_route(address, wireless=True)
    status = host.get("state", "unavailable")
    adapter = fields(host, ("adapter", "adapter_id", "driver", "interface"))
    if status != "wireless":
        return adapter, {}, status
    native = host.get("link") or {}
    if native.get("error"):
        code = native["error"]
        reason = "location-or-access-denied" if code == 5 else ("disconnected" if code == 5023 else "wlan-query-failed")
        return adapter, {}, reason
    if not native.get("connected"):
        return adapter, {"state": "disconnected"}, "verified"
    link = fields(native, CLIENT)
    if native.get("ssid"):
        link["ssid"] = base64.b64decode(native["ssid"]).decode("utf-8", errors="replace")
    link["state"] = "connected"
    link["standard"] = PHY.get(native.get("phy"))
    band, cached_channel = frequency_channel(link.get("frequency_mhz"))
    if cached_channel == link.get("channel"):
        link["band"] = band
    else:
        link["frequency_mhz"] = None
    link["client_mac"] = host.get("client_mac")
    link["auth"] = f"WLAN auth {native['auth']}" if native.get("auth") is not None else None
    link["cipher"] = f"WLAN cipher {native['cipher']}" if native.get("cipher") is not None else None
    if machine == "wsl":
        mode = observe.wsl_mode()
        adapter["wsl_mode"] = mode
        route = observe.linux_route(address)
        if mode != "mirrored" or not route["prefsrc"] or route["prefsrc"] != host.get("source_ip"):
            return adapter, link, "wsl-host-route-ambiguous"
    return adapter, link, "verified"


def parse_ap(text):
    rows = []
    for line in text.splitlines():
        key, sep, value = line.partition("\t")
        if not sep or not value:
            continue
        if key == "interface" and observe.DEVICE.fullmatch(value):
            rows.append({"configured": {"interface": value}, "effective": {"interface": value}})
        elif rows and key.startswith("cfg_"):
            name = {"txpower": "tx_power_dbm"}.get(key[4:], key[4:])
            if name in CONFIGURED and re.fullmatch(r"[A-Za-z0-9+_.-]{1,48}", value):
                rows[-1]["configured"][name] = value
        elif rows:
            runtime = rows[-1]["effective"]
            key = {"frequency": "frequency_mhz", "txpower": "tx_power_dbm"}.get(key, key)
            if key == "htmode":
                match = re.fullmatch(r"(?:HT|VHT|HE|EHT)(\d+)", value)
                if match:
                    runtime["width_mhz"] = int(match[1])
            elif key == "bssid" and MAC.fullmatch(value):
                runtime[key] = value.lower()
            elif key in ("driver", "dfs_state") and re.fullmatch(r"[A-Za-z0-9_-]{1,48}", value):
                runtime[key] = value
            elif key in EFFECTIVE and key not in ("interface", "bssid", "driver", "dfs_state"):
                if re.fullmatch(r"-?\d{1,9}(?:\.\d{1,3})?", value):
                    runtime[key] = float(value) if key == "tx_power_dbm" else int(float(value))
    for row in rows:
        config = row["configured"]
        if config.get("type") == "mtwifi" and "tx_power_dbm" in config:
            config["tx_power_percent"] = config.pop("tx_power_dbm")
        mode = config.get("htmode", "")
        match = re.fullmatch(r"(?:HT|VHT|HE|EHT)(\d+)", mode)
        if match:
            row["configured"]["width_mhz"] = int(match[1])
    return rows


def privacy_key():
    try:
        descriptor = os.open(KEY, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(descriptor, "w", encoding="ascii") as output:
            output.write('{"key":"' + secrets.token_hex(32) + '"}\n')
    key = bytes.fromhex(observe.read_json(KEY)["key"])
    if len(key) != 32:
        raise ValueError("invalid private wireless key")
    return key


def identifier(value, kind, key, clear):
    if not value:
        return None
    if clear:
        return value
    if key is not None:
        digest = hmac.new(key, f"{kind}\0{value}".encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{kind}-{digest[:24]}"
    return None


def configuration(device):
    try:
        data = observe.read_json(CONFIG)
        settings = data.get("devices", {}).get(device, {})
        settings = {"alias": settings.get("ssh_alias"), "bssids": settings.get("bssids", [])}
        if settings["alias"] is not None and not observe.SSH_ALIAS.fullmatch(settings["alias"]):
            raise ValueError()
        if not isinstance(settings["bssids"], list) or not all(MAC.fullmatch(value) for value in settings["bssids"]):
            raise ValueError()
        return settings, data.get("clear_identifiers") is True, []
    except FileNotFoundError:
        return {}, False, []
    except (OSError, ValueError, TypeError, AttributeError):
        return {}, False, ["Invalid wireless.local.json. AP SSH and BSSID mapping were skipped."]


def observation(address, machine, device, settings, key, clear, *, remote_snapshot=None, routed=False):
    observed_at = observe.now()
    warnings = []
    try:
        if address is None:
            raise ValueError("the traffic target could not be resolved")
        if machine == "linux":
            adapter, link, route = linux_client(address)
        elif machine in ("windows", "wsl"):
            adapter, link, route = windows_client(address, machine)
        else:
            raise ValueError("the client platform is unsupported")
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        # Only known local query errors may be printed. Never emit native or remote payloads.
        adapter, link, route = {}, {}, "client-query-unavailable"
        warnings.append("The client route or wireless interface could not be queried.")
    configured, effective, candidates = {}, {}, []
    ap_state = "not-configured"
    mac = link.get("bssid")
    mac = mac.lower() if isinstance(mac, str) and MAC.fullmatch(mac) else None
    alias = settings.get("alias")
    if (remote_snapshot or alias) and address is None:
        ap_state = "unavailable"
    if (remote_snapshot or alias) and address is not None and (not routed or mac):
        peer = link.get("client_mac") or ""
        peer = peer.lower() if MAC.fullmatch(peer) else "none"
        try:
            if remote_snapshot:
                payload = remote_snapshot(peer)
            else:
                script = (observe.DATA / "wireless_ap.inc").read_text(encoding="utf-8")
                payload = observe.query(observe.ssh_command(alias, peer), script=script, timeout=7)
            candidates = parse_ap(payload)
            matched = [item for item in candidates if mac and item["effective"].get("bssid") == mac]
            if len(matched) == 1:
                configured, effective = matched[0]["configured"], matched[0]["effective"]
                ap_state = "matched"
                if link.get("band") is None:
                    link["band"], _ = frequency_channel(effective.get("frequency_mhz"))
            else:
                ap_state = "mismatch" if mac and any(row["effective"].get("bssid") for row in candidates) else "unverified"
        except (ValueError, OSError):
            ap_state = "unavailable"
    if ap_state not in ("matched", "not-configured"):
        warnings.append(f"AP observation was {ap_state}.")
    non_wifi = routed and route in ("non-wifi", "wired-or-virtual")
    if route != "verified" and not non_wifi:
        warnings.append(f"Physical Wi-Fi route: {route}.")
    if link.get("state") != "connected" and not non_wifi:
        warnings.append("The client association was unavailable or disconnected.")
    link["ssid"] = identifier(link.get("ssid"), "ssid", key, clear)
    link["bssid"] = identifier(mac, "bssid", key, clear)
    mapped = (remote_snapshot is not None and ap_state == "matched"
              or mac in {value.lower() for value in settings.get("bssids", [])})
    for item in candidates:
        runtime = item["effective"]
        runtime["bssid"] = identifier(runtime.get("bssid"), "bssid", key, clear)
    client = fields(link, CLIENT)
    configured = fields(configured, CONFIGURED)
    effective = fields(effective, EFFECTIVE)
    return {
        "observed_at": observed_at, "source": machine, "route": route, "adapter": adapter,
        "interface": adapter.get("interface"), "client": client, "configured_ap": configured,
        "effective_ap": effective, "ap_state": ap_state, "ap_candidates": candidates if ap_state != "matched" else [],
        "ap_identity": f"mapped:{device}" if mapped else client["bssid"],
        "missing": [f"{name}.{field}" for name, section in (("client", client), ("configured_ap", configured),
                                                            ("effective_ap", effective))
                    for field, value in section.items() if value is None],
        "warnings": warnings,
    }


def stable_fields(sample):
    return {
        "adapter": sample["adapter"].get("adapter_id"), "ap_identity": sample["ap_identity"],
        **{f"client.{key}": sample["client"][key] for key in STABLE_CLIENT},
        **{f"ap.{key}": sample["effective_ap"][key] for key in STABLE_AP},
        **{f"configured.{key}": sample["configured_ap"][key] for key in STABLE_CONFIG},
    }


def eligibility(before, after, *, routed=False):
    first, last = stable_fields(before), stable_fields(after)
    # A mapped AP may legitimately change BSSID between firmware installs, but not during a trial.
    changes = {key: {"before": first[key], "after": last[key]} for key in first if first[key] != last[key]}
    for key in ("bssid", "state"):
        if before["client"][key] != after["client"][key]:
            changes[f"client.{key}"] = {"before": before["client"][key], "after": after["client"][key]}
    for key in ("route", "ap_state", "interface"):
        if before[key] != after[key]:
            changes[key] = {"before": before[key], "after": after[key]}
    if routed and not changes and before["route"] in ("non-wifi", "wired-or-virtual"):
        return "non-wifi", changes, "The client route used the same non-Wi-Fi interface at both observations."
    if changes or any(row["ap_state"] == "mismatch" or row["client"]["state"] == "disconnected"
                      or row["route"] in ("wired-or-virtual", "non-wifi", "virtual") for row in (before, after)):
        return "excluded", changes, "Association, AP settings, or route changed or did not match the AP test."
    if (any(row["route"] != "verified" or row["ap_state"] not in ("matched", "not-configured")
            for row in (before, after)) or not all(
                first[key] for key in ("adapter", "ap_identity", "client.ssid", "client.channel", "client.band"))):
        return "unverified", changes, "Route, AP matching or key association settings could not be verified."
    return "verified", changes, "The captured settings matched before and after load."


@contextmanager
def capture(directory, address, machine, device, *, remote_snapshot=None, routed=False):
    settings, clear, warnings = configuration(device)
    try:
        key = None if clear else privacy_key()
    except (OSError, ValueError, TypeError, KeyError):
        key = None
        warnings.append("The private wireless key is unavailable. SSID and BSSID were omitted.")
    options = {"remote_snapshot": remote_snapshot} if remote_snapshot else {}
    if routed:
        options["routed"] = True
    before = observation(address, machine, device, settings, key, clear, **options)
    data = {"schema_version": 1, "run_id": directory.name, "before": before, "after": None,
            "changes": {}, "warnings": warnings + before["warnings"],
            "comparison": {"status": "unverified", "reason": "Only the before sample is available."},
            "identifiers": "clear" if clear else "pseudonymous", "traffic_started_at": observe.now()}

    if routed:
        data["routed"] = True

    def save():
        try:
            observe.save_json(directory / ARTIFACT, data)
        except OSError:
            print("Warning: could not write wireless.json", file=sys.stderr)

    save()
    try:
        yield
    finally:
        interrupted = sys.exc_info()[0] is not None
        data["traffic_finished_at"] = observe.now()
        try:
            after = observation(address, machine, device, settings, key, clear, **options)
            state, changes, reason = eligibility(before, after, routed=routed)
            data.update(after=after, changes=changes, comparison={"status": state, "reason": reason},
                        warnings=list(dict.fromkeys(data["warnings"] + after["warnings"])))
        except (Exception, KeyboardInterrupt):
            if not interrupted and isinstance(sys.exc_info()[1], KeyboardInterrupt):
                raise
            data["warnings"].append("The after observation could not be completed.")
        save()
        if data["comparison"]["status"] not in ("verified", "non-wifi"):
            print(f"Warning: wireless capture {data['comparison']['status']}. "
                  f"{data['comparison']['reason']} See wireless.json.", file=sys.stderr)


def report_snapshot(directory):
    try:
        data = observe.read_json(directory / ARTIFACT)
        if data["schema_version"] != 1 or data["run_id"] != directory.name:
            raise ValueError()
        before, after = data["before"], data["after"]
        if after is None:
            return "unverified", stable_fields(before), data
        state, _, _ = eligibility(before, after, routed=data.get("routed") is True)
        return state, stable_fields(before), data
    except FileNotFoundError:
        return "legacy", {}, {"comparison": {"reason": "Legacy run without a wireless snapshot."}}
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return "unverified", {}, {"comparison": {"reason": "The saved wireless snapshot could not be read."}}
