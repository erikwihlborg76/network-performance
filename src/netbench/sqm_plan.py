"""Versioned configuration and workload scheduling for local wired SQM."""

from dataclasses import dataclass
import ipaddress
import math
import re

from . import observe


IPERF = ("iperf-normal", "iperf-reverse", "iperf-bidir")
FLENT = ("tcp_ndown", "tcp_nup", "rrul_be")
SANITY = (100, 100)
GOAL = (880, 880)
EXAMPLES = tuple(ipaddress.ip_network(net) for net in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24"))


@dataclass(frozen=True)
class Stage:
    id: str
    rates: tuple
    profiles: tuple


def rate_pair(value):
    try:
        if isinstance(value, str):
            if not re.fullmatch(r"[0-9]{1,5}(?:,[0-9]{1,5})?", value):
                raise ValueError()
            value = [int(item) for item in value.split(",")]
            if len(value) == 1:
                value *= 2
        if len(value) != 2 or any(type(rate) is not int or not 1 <= rate <= 10000 for rate in value):
            raise ValueError()
        return tuple(value)
    except (ValueError, TypeError) as error:
        raise ValueError("use down,up rates as whole Mbps from 1 to 10000") from error


def address(value, live):
    if not isinstance(value, str):
        raise ValueError("provide a numeric IPv4 address")
    ip = ipaddress.IPv4Address(value)
    if ip.is_unspecified or ip.is_loopback or ip.is_multicast or ip.is_link_local:
        raise ValueError("provide an explicit unicast IPv4 address for the lab")
    if live and (ip.is_reserved or any(ip in prefix for prefix in EXAMPLES)):
        raise ValueError("replace the example IPv4 addresses before starting a live suite")
    return str(ip)


def text(value, field, limit=120):
    if not isinstance(value, str) or not value.strip() or not value.isprintable() or len(value) > limit:
        raise ValueError(f"{field} must be a non-empty single line of up to {limit} printable characters")
    return value


def integer(value, field, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{field} must be a whole number between {low} and {high}")
    return value


def real(value, field, low, high):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{field} must be a finite number between {low} and {high}")
    return value


def mapping(value, name, allowed):
    if not isinstance(value, dict) or set(value) - set(allowed):
        raise ValueError(f"{name} must be an object using supported keys: {', '.join(allowed)}")
    return value


def load(path, *, live=False):
    return validate(observe.read_json(path), live=live)


def validate(data, *, live=False):
    data = mapping(data, "SQM plan", ("schema_version", "target", "device", "firmware", "queue_discipline",
        "overhead_bytes", "acceleration", "competing_traffic", "link_mbps", "lan_gateway", "wan_source",
        "iperf3_port", "duration", "repeats", "idle", "cooldown", "warmup", "rates_mbps", "include_rrul",
        "smoke", "policy", "router"))
    if data.get("schema_version") != 1:
        raise ValueError("expected SQM plan schema_version 1")
    plan = dict(data)
    for field in ("device", "firmware", "queue_discipline", "acceleration", "competing_traffic"):
        plan[field] = text(plan.get(field), field)
    if live and plan["firmware"].startswith("REPLACE_"):
        raise ValueError("record the exact firmware build before starting a live suite")
    if not observe.DEVICE.fullmatch(plan["device"]):
        raise ValueError("device must be a portable identifier")
    plan["target"] = address(plan.get("target"), live)
    for name in ("lan_gateway", "wan_source"):
        plan[name] = address(plan[name], live) if plan.get(name) else None
        if plan[name] == plan["target"]:
            raise ValueError(f"{name} must differ from the benchmark target")
    plan["link_mbps"] = rate_pair(plan["link_mbps"]) if plan.get("link_mbps") else None
    plan["overhead_bytes"] = (integer(plan["overhead_bytes"], "overhead_bytes", -128, 512)
                              if plan.get("overhead_bytes") is not None else None)
    for name, default, low, high in (
            ("duration", 60, 3, 3600), ("repeats", 3, 1, 25), ("idle", 10, 2, 300),
            ("cooldown", 10, 1, 600), ("warmup", 5, 0, 60), ("iperf3_port", 5201, 1, 65535)):
        plan[name] = integer(plan.get(name, default), name, low, high)
    if plan["warmup"] >= plan["duration"] - 1:
        raise ValueError("warmup leaves too little load time")
    for flag in ("smoke", "include_rrul"):
        plan[flag] = plan.get(flag, False)
        if type(plan[flag]) is not bool:
            raise ValueError(f"{flag} must be true or false")
    rates = plan.get("rates_mbps", [SANITY, (250, 250), (500, 500), GOAL])
    if not isinstance(rates, list) or not 1 <= len(rates) <= 100:
        raise ValueError("rates_mbps must have 1–100 pairs")
    plan["rates_mbps"] = list(dict.fromkeys([SANITY, *(rate_pair(rate) for rate in rates)]))
    policy = mapping(plan.get("policy", {}), "policy", ("accepted", "payload_fraction", "payload_mbps",
                     "added_p95_ms", "added_p99_ms", "min_coverage", "cap_tolerance", "min_queue_byte_ratio",
                     "control_headroom"))
    plan["policy"] = dict(policy)
    plan["policy"]["accepted"] = policy.get("accepted", False)
    if type(plan["policy"]["accepted"]) is not bool:
        raise ValueError("policy.accepted must be true or false")
    for key, default, low, high in (
            ("payload_fraction", .9, .1, 1), ("added_p95_ms", 10, 0, 10000), ("added_p99_ms", 25, 0, 10000),
            ("min_coverage", .8, .5, 1), ("cap_tolerance", .12, .02, .25), ("min_queue_byte_ratio", .6, .3, 1),
            ("control_headroom", 1.02, 1, 1.5)):
        plan["policy"][key] = real(policy.get(key, default), key, low, high)
    goals = policy.get("payload_mbps", {})
    if not isinstance(goals, dict):
        raise ValueError("payload_mbps must be keyed by down,up shaping rate")
    plan["policy"]["payload_mbps"] = {}
    for rate, workloads in goals.items():
        pair = rate_pair(rate)
        workload_goals = mapping(workloads, "workload goals", FLENT + ("rrul",))
        if pair not in plan["rates_mbps"]:
            raise ValueError("payload_mbps contains a rate that is absent from the sweep")
        plan["policy"]["payload_mbps"][f"{pair[0]},{pair[1]}"] = {
            workload: rate_pair(values) for workload, values in workload_goals.items()
        }
        if any(value > cap for values in workload_goals.values()
               for value, cap in zip(rate_pair(values), pair)):
            raise ValueError("a payload goal exceeds its configured shaping rate")
    router = mapping(plan.get("router", {}), "router", ("ssh_alias", "wan_network", "upload_device", "download_device"))
    plan["router"] = {**router, "wan_network": router.get("wan_network", "wan")}
    if router.get("ssh_alias") is not None and (not isinstance(router["ssh_alias"], str)
                                               or not observe.SSH_ALIAS.fullmatch(router["ssh_alias"])):
        raise ValueError("router.ssh_alias must be a trusted SSH config alias")
    for key in ("wan_network", "upload_device", "download_device"):
        value = plan["router"].get(key)
        if value is not None and (not isinstance(value, str) or not observe.DEVICE.fullmatch(value)):
            raise ValueError(f"invalid router.{key}")
    if plan["router"].get("upload_device") and plan["router"]["upload_device"] == plan["router"].get("download_device"):
        raise ValueError("upload and download queues must use different devices")
    return plan


def stage_id(rates):
    return f"{rates[0]}-{rates[1]}"


def schedule(plan, *, stage=None, rate=None):
    if rate is not None and stage is not None:
        raise ValueError("--rate and --stage are mutually exclusive")
    workloads = FLENT + (("rrul",) if plan["include_rrul"] else ())
    if stage == "control":
        return [Stage("control", (), IPERF)]
    if stage == "baseline":
        return [Stage("baseline", (), IPERF + workloads)]
    if rate is not None:
        if rate not in plan["rates_mbps"]:
            raise ValueError("the selected rate is absent from the plan")
        return [Stage(stage_id(rate), rate, workloads)]
    return [Stage("baseline", (), IPERF + workloads)] + [
        Stage(stage_id(pair), pair, workloads) for pair in plan["rates_mbps"]]


def duration(plan, workload):
    return plan["duration"] + (2 * plan["idle"] if workload in FLENT + ("rrul",) else 0)


def goal(plan, rates, workload):
    overrides = plan["policy"]["payload_mbps"].get(f"{rates[0]},{rates[1]}", {})
    values = overrides.get(workload, tuple(rate * plan["policy"]["payload_fraction"] for rate in rates))
    return dict(zip(("download", "upload"), values))
