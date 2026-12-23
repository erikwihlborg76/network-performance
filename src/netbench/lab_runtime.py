"""Allowlisted OpenWrt evidence and before/after comparison for guided RRUL."""

from contextlib import contextmanager
from hashlib import sha256
import json
import re
import sys

from . import observe


ARTIFACT = "device-runtime.json"
RADIO = "type|band|channel|htmode|country|txpower|whnat|disabled"
QUEUE = "enabled|interface|download|upload|qdisc|script|linklayer|overhead"
FIELDS = re.compile(
    r"board\.(distribution|version|revision|description|target|board_name|model|kernel)"
    r"|os\.(ID|VERSION_ID|BUILD_ID|PRETTY_NAME)"
    r"|release\.(ID|RELEASE|REVISION|DESCRIPTION)"
    r"|module\.(mt76|mt7915e|mt7996e|mt7921e|mt7925e|mt_wifi|mtk_warp|mtkhnat)"
    r"|wed\.(mt76|mt7915e|mt7996e|mt7921e|mt7925e|mt_wifi|mtk_warp|mtkhnat|vendor_interfaces|warp_registered)"
    rf"|radio\.[A-Za-z0-9_]+\.({RADIO})|sqm\.[A-Za-z0-9_]+\.({QUEUE})"
    r"|bss\.[A-Za-z0-9_.-]+\.(driver|channel|width_mhz|tx_power_dbm)"
    r"|firewall\.(flow_offloading|flow_offloading_hw)|wan_device|sqm_service|brand\.milkflint"
)


def sections(fields, prefix):
    result = {}
    for key, value in fields.items():
        if key.startswith(prefix + "."):
            name, option = key[len(prefix) + 1:].rsplit(".", 1)
            result.setdefault(name, {})[option] = value
    return result


def firmware_identity(fields, vendor, override):
    evidence = {k: v.strip("'\x22") for k, v in fields.items()
                if k.split(".", 1)[0] in ("board", "os", "release", "brand")}
    distribution = next((evidence[k] for k in ("board.distribution", "release.ID", "os.ID") if evidence.get(k)), "")
    version = next((evidence[k] for k in ("board.version", "release.RELEASE", "os.VERSION_ID") if evidence.get(k)), "")
    revision = next((evidence[k] for k in ("board.revision", "release.REVISION", "os.BUILD_ID") if evidence.get(k)), "")
    brands = [value for key, value in evidence.items()
              if key in ("board.distribution", "board.description", "os.ID", "os.PRETTY_NAME",
                         "release.ID", "release.DESCRIPTION")]
    flavor = next((brand for brand in ("MilkFlint", "ImmortalWrt", "OpenWrt")
                   if any(re.search(rf"\b{brand}(?=\b|\d)", value, re.I) for value in brands)), distribution)
    if evidence.get("brand.milkflint") == "milkflint.tuning" and not flavor.startswith("MilkFlint"):
        flavor = "MilkFlint"
    if vendor:
        flavor = f"{flavor} (mt_wifi)" if flavor else "MediaTek vendor build"
    build = " ".join(dict.fromkeys(value for value in (version, revision) if value))
    label = " ".join(value for value in (override or flavor, build) if value)
    return {"label": (label or "Unknown firmware")[:80], "flavor": flavor or None, "version": version or None,
            "revision": revision or None, "source": "profile" if override else "device-release",
            "evidence": evidence}


def qdisc_entries(raw):
    if raw is None:
        return None
    try:
        entries = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(entries, list):
        return None
    queues = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        kind, dev = entry.get("kind"), entry.get("dev")
        if kind not in ("cake", "cake_mq", "htb") or not isinstance(dev, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]+", dev):
            continue
        options = entry.get("options")
        selected = {}
        if isinstance(options, dict):
            for key in ("bandwidth", "diffserv", "flowmode", "nat", "wash", "overhead", "mpu", "atm", "ingress"):
                value = options.get(key)
                if type(value) in (str, int, bool):
                    selected[key] = value
        queues.append({"kind": kind, "device": dev, "root": entry.get("root") is True, "options": selected})
    return sorted(queues, key=lambda row: json.dumps(row, sort_keys=True))


def sqm_state(fields, raw):
    configured = sections(fields, "sqm")
    installed = qdisc_entries(raw)
    wan = fields.get("wan_device")
    devices = {wan if device in ("wan", "@wan") else device for queue in configured.values()
               if queue.get("enabled") == "1" and (device := queue.get("interface"))}
    devices.discard(None)
    if installed is None:
        state = "unknown"
    elif any(queue["root"] and queue["device"] in devices for queue in installed):
        state = "shaping-qdisc-on-configured-interface"
    elif installed:
        state = "shaping-qdisc-found"
    else:
        state = "no-cake-or-htb-observed"
    return {"state": state, "service_enabled_at_boot": fields.get("sqm_service") == "enabled",
            "wan_device": wan, "configured": configured, "installed": installed}


def sqm_directory_label(sqm):
    state = sqm.get("state")
    if state == "shaping-qdisc-on-configured-interface":
        return "sqm-on"
    if state == "no-cake-or-htb-observed":
        enabled = any(queue.get("enabled") == "1" for queue in sqm["configured"].values())
        if not enabled:
            return "sqm-off"
    return None


def parse(lines, role, override=None):
    fields, raw = {}, None
    for line in lines:
        key, sep, value = line.partition("\t")
        if not sep or not value.isprintable():
            continue
        if key == "qdiscs" and len(value) <= 65536:
            raw = value
        elif FIELDS.fullmatch(key) and 0 < len(value) <= (2048 if key == "wed.vendor_interfaces" else 200):
            fields[key] = value
    radios = sections(fields, "radio")
    modules = sorted(key.split(".")[1] for key in fields if key.startswith("module."))
    vendor = "mt_wifi" in modules or any(row.get("type") == "mtwifi" for row in radios.values())
    mt76 = any(module.startswith(("mt76", "mt79")) for module in modules)
    family = "mixed" if vendor and mt76 else "mt_wifi" if vendor else "mt76" if mt76 else "unknown"
    for radio in radios.values():
        if "txpower" in radio:
            radio["txpower_unit"] = {"mtwifi": "percent", "mac80211": "dBm"}.get(radio.get("type"), "unknown")
    settings = {"driver": family, "modules": modules, "radios": radios, "active_interfaces": sections(fields, "bss"),
                "wed": {key[4:]: value for key, value in fields.items() if key.startswith("wed.")}}
    if role == "router":
        settings.update(sqm=sqm_state(fields, raw),
                        flow_offload={key[9:]: value for key, value in fields.items() if key.startswith("firewall.")})
    return {"observed_at": observe.now(), "firmware": firmware_identity(fields, vendor, override), "settings": settings}


def read(session, role, override):
    try:
        status, lines = session.request(f"runtime-{role}", timeout=15)
    except (ValueError, OSError):
        return None
    return parse(lines, role, override) if status == 0 else None


def comparison(before, after):
    if before is None or after is None:
        return "unverified", "A before or after device observation was unavailable."
    if any(before[key] != after[key] for key in ("firmware", "settings")):
        return "changed", "The captured firmware or device settings changed during load."
    settings = before["settings"]
    if (before["firmware"]["label"] == "Unknown firmware" or not settings["radios"]
            or settings.get("sqm", {}).get("state") == "unknown"):
        return "unverified", "Some device settings could not be verified."
    return "stable", "The captured device settings matched before and after load."


@contextmanager
def capture(directory, role, before, read_after):
    def save(after):
        status, reason = comparison(before, after)
        try:
            observe.save_json(directory / ARTIFACT, {"schema_version": 1, "run_id": directory.name, "role": role,
                              "before": before, "after": after, "status": status, "reason": reason})
        except OSError:
            print(f"Warning: could not write {ARTIFACT}.", file=sys.stderr)
        return status, reason

    save(None)
    try:
        yield
    finally:
        interrupted = sys.exc_info()[0] is not None
        try:
            after = read_after()
        except KeyboardInterrupt:
            if not interrupted:
                raise
            after = None
        status, reason = save(after)
        if status != "stable":
            print(f"Warning: {reason} See {ARTIFACT}.", file=sys.stderr)


def describe(data):
    before = data.get("before")
    if not isinstance(before, dict) or not isinstance(before.get("settings"), dict):
        return "Device settings"
    settings = before["settings"]
    labels = [str(settings.get("driver", "Unknown driver"))]
    wed = settings.get("wed") or {}
    if isinstance(wed, dict):
        values = {value.upper() for key, value in wed.items()
                  if key.startswith("mt") and isinstance(value, str)}
        if values & {"Y", "1"}:
            labels.append("WED parameter on")
        elif values & {"N", "0"}:
            labels.append("WED parameter off")
        elif settings.get("driver") == "mt_wifi":
            labels.append("Vendor offload evidence")
    sqm = settings.get("sqm")
    if isinstance(sqm, dict) and sqm.get("state"):
        label = {
            "shaping-qdisc-on-configured-interface": "SQM queue observed",
            "shaping-qdisc-found": "Shaping queue observed",
            "no-cake-or-htb-observed": "No CAKE/HTB observed",
        }.get(sqm["state"], "SQM unknown")
        labels.append(label)
    return " · ".join(labels)


def report_snapshot(directory, role, expected):
    if not expected:
        return "legacy", "", {}
    try:
        data = observe.read_json(directory / ARTIFACT)
        if data["schema_version"] != 1 or data["run_id"] != directory.name or data["role"] != role:
            raise ValueError()
        before = data["before"]
        state, reason = comparison(before, data["after"])
        data.update(status=state, reason=reason)
        if before is None:
            return state, "", data
        identity = {key: before[key] for key in ("firmware", "settings")}
        fingerprint = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:8]
        return state, fingerprint, data
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return "unverified", "", {"reason": "The saved device observation could not be read."}
