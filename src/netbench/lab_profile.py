"""Private lab profile validation for guided configuration and benchmarking."""

from dataclasses import dataclass, field
import ipaddress
from pathlib import Path
from typing import Optional
import re

from . import flent, observe
from .sqm_plan import EXAMPLES, integer, mapping, real, text


PRIVATE = Path(__file__).resolve().parents[2] / "config" / "local"
SECTION = re.compile(r"[A-Za-z0-9_]{1,48}")
BANDS = ("2.4ghz", "5ghz")
SECURITY = {"wpa2": "psk2", "wpa2-wpa3": "sae-mixed"}


@dataclass
class Profile:
    device: str
    ssh: dict
    wifi: dict = field(repr=False)
    rrul: dict
    firmware_label: Optional[str]

    def apply_lines(self):
        lines = [self.wifi["country"] or "keep", str(self.wifi["startup_timeout"])]
        for band in BANDS:
            radio = self.wifi[band]
            lines.extend((radio["radio"] or "auto", radio["interface"] or "auto", str(radio["channel"]),
                          f"{radio['mode']}{radio['width_mhz']}", SECURITY[radio["security"]],
                          radio["ssid"], radio["password"]))
        return lines


def profile_path(name):
    if not observe.DEVICE.fullmatch(name):
        raise ValueError("use a profile name such as lab")
    root = PRIVATE.resolve()
    path = (root / f"{name}.json").resolve()
    if path.parent != root or root != PRIVATE:
        raise ValueError("profiles belong directly in the ignored config/local/ directory")
    return path


def strings(value, label, pattern):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f"invalid {label}")
    return value


def host(value, label, *, live):
    value = strings(value, label, re.compile(r"[A-Za-z0-9:][A-Za-z0-9.:%_-]{0,253}"))
    if live:
        try:
            ip = ipaddress.ip_address(value.split("%", 1)[0])
        except ValueError:
            if value.rstrip(".").lower().endswith(".invalid"):
                raise ValueError(f"replace the example {label} in the private profile")
        else:
            if ip.is_unspecified or ip.is_loopback or ip.is_multicast or any(ip in prefix for prefix in EXAMPLES):
                raise ValueError(f"replace the example {label} in the private profile")
    return value


def wifi_band(data, band, require_credentials):
    data = mapping(data, band, ("ssid", "password", "channel", "width_mhz", "security", "mode", "radio", "interface"))
    defaults = {"2.4ghz": (1, 20, "wpa2"), "5ghz": (100, 80, "wpa2-wpa3")}
    channel, width, security = defaults[band]
    rf = {**data, "channel": data.get("channel", channel), "width_mhz": data.get("width_mhz", width),
          "security": data.get("security", security), "mode": data.get("mode", "HE")}
    if not isinstance(rf["security"], str) or rf["security"] not in SECURITY:
        raise ValueError(f"{band}.security must be wpa2 or wpa2-wpa3")
    if rf["channel"] != "auto":
        integer(rf["channel"], f"{band}.channel", 1 if band == "2.4ghz" else 32, 14 if band == "2.4ghz" else 177)
    if type(rf["width_mhz"]) is not int or rf["width_mhz"] not in ((20, 40) if band == "2.4ghz" else (20, 40, 80, 160)):
        raise ValueError(f"unsupported {band} channel width")
    modes = ("HT", "HE", "EHT") if band == "2.4ghz" else ("HT", "VHT", "HE", "EHT")
    if rf["mode"] not in modes or (rf["mode"] == "HT" and rf["width_mhz"] > 40):
        raise ValueError(f"unsupported {band} mode for the selected channel width")
    for option in ("radio", "interface"):
        value = rf.get(option)
        rf[option] = None if value is None else strings(value, f"{band}.{option}", SECTION)
        if rf[option] == "auto":
            raise ValueError(f"use null to discover {band}.{option}")
    ssid, password = rf.get("ssid", ""), rf.get("password", "")
    if not isinstance(ssid, str) or (ssid and (not ssid.isprintable() or not ssid.strip()
                                               or len(ssid.encode("utf-8")) > 32)):
        raise ValueError(f"{band}.ssid must be printable and at most 32 UTF-8 bytes")
    if not isinstance(password, str) or (password and not re.fullmatch(r"[ -~]{8,63}", password)):
        raise ValueError(f"{band}.password must be 8–63 printable ASCII characters")
    if require_credentials and (not ssid or not password):
        raise ValueError(f"set {band}.ssid and {band}.password in your private profile")
    rf.update(ssid=ssid, password=password)
    return rf


def load(name, *, action, dry_run=False, role=None):
    path = profile_path(name)
    try:
        data = observe.read_json(path)
    except FileNotFoundError as error:
        raise ValueError(f"Copy config/lab.example.json to config/local/{name}.json and edit it") from error
    except ValueError as error:
        raise ValueError("The private lab profile is not valid JSON") from error
    return validate(data, action=action, dry_run=dry_run, role=role)


def validate(data, *, action, dry_run=False, role=None):
    data = mapping(data, "lab profile", ("schema_version", "device", "ssh", "wifi", "rrul", "firmware_label"))
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("expected lab profile schema_version 1")
    device = strings(data.get("device"), "device", observe.DEVICE)
    ssh = mapping(data.get("ssh", {}), "ssh", ("host", "user", "port"))
    ssh = {"host": host(ssh.get("host"), "SSH host", live=not dry_run),
           "user": strings(ssh.get("user", "root"), "SSH user", re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}")),
           "port": integer(ssh.get("port", 22), "SSH port", 1, 65535)}
    wifi = mapping(data.get("wifi", {}), "wifi", ("country", "startup_timeout", *BANDS))
    country = wifi.get("country")
    if country is not None:
        strings(country, "country", re.compile(r"[A-Z]{2}"))
    wifi = {"country": country, "startup_timeout": integer(wifi.get("startup_timeout", 150), "startup_timeout", 30, 600),
            **{band: wifi_band(wifi.get(band, {}), band, action == "apply" and not dry_run) for band in BANDS}}
    if wifi[BANDS[0]]["radio"] is not None and wifi[BANDS[0]]["radio"] == wifi[BANDS[1]]["radio"]:
        raise ValueError("the two band mappings must identify different radios")
    rrul = mapping(data.get("rrul", {}), "rrul", ("netperf_server", "length", "delay", "step_size", "ip_version",
                                                "repeats", "cooldown", "roles", "plots"))
    rrul = {**rrul, "netperf_server": host(rrul.get("netperf_server"), "netperf server", live=False),
            "length": integer(rrul.get("length", 60), "RRUL length", 3, 3600),
            "delay": integer(rrul.get("delay", 5), "RRUL delay", 1, 300),
            "step_size": real(rrul.get("step_size", .2), "RRUL step size", .1, 2),
            "repeats": integer(rrul.get("repeats", 3), "RRUL repeats", 1, 50),
            "cooldown": integer(rrul.get("cooldown", 10), "RRUL cooldown", 0, 600),
            "ip_version": rrul.get("ip_version", 4)}
    if type(rrul["ip_version"]) is not int or rrul["ip_version"] not in (4, 6):
        raise ValueError("RRUL ip_version must be 4 or 6")
    plots = mapping(rrul.get("plots", {}), "rrul.plots", ("throughput_max_mbps", "latency_max_ms"))
    rrul["plots"] = {
        "throughput_max_mbps": integer(plots.get("throughput_max_mbps", flent.THROUGHPUT_MAX_MBPS),
                                       "rrul.plots.throughput_max_mbps", 1, 1000000),
        "latency_max_ms": integer(plots.get("latency_max_ms", flent.LATENCY_MAX_MS),
                                  "rrul.plots.latency_max_ms", 1, 60000),
    }
    roles = mapping(rrul.get("roles", {}), "rrul.roles", ("ap", "router"))
    rrul["roles"] = {}
    for name in ("ap", "router"):
        values = mapping(roles.get(name, {}), f"rrul.roles.{name}", ("netperf_server", "setup"))
        target = values.get("netperf_server")
        rrul["roles"][name] = {
            "netperf_server": host(rrul["netperf_server"] if target is None else target, f"{name} netperf server",
                                   live=action == "test" and not dry_run and name == role),
            "setup": strings(values.get("setup", "lab"), f"{name} setup", observe.DEVICE),
        }
    label = data.get("firmware_label")
    if label is not None:
        label = text(label, "firmware_label", 80)
    return Profile(device, ssh, wifi, rrul, label)
