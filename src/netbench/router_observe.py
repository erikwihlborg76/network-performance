"""Read-only router evidence for wired SQM trials."""

from datetime import datetime
import json
import re
import os
from statistics import median
import subprocess
import sys

from . import observe
from .process import stop


QUEUE_SCRIPT = '''
device="$(ubus call "network.interface.$1" status 2>/dev/null | jsonfilter -e '@.l3_device')"
printf '%s\\n' "$device"
tc -s -j qdisc show || exit 4
printf '\\n---filters---\\n'
if [ "$2" != auto ]; then device="$2"; fi
case "$device" in ''|*[!a-zA-Z0-9._-]*) printf '[]\\n';;
    *) tc -j filter show dev "$device" ingress 2>/dev/null || printf '[]\\n';;
esac
printf '\\n---classes---\\n'
tc -j class show 2>/dev/null || printf '[]\\n'
'''
CPU_SCRIPT = '''
i=0
while [ "$i" -lt "$1" ]; do
    date +%s
    grep '^cpu[0-9]' /proc/stat || exit 4
    i=$((i + 1))
    sleep 1
done
'''


def redirects(filters):
    devices = set()
    for entry in filters:
        for action in (entry.get("options") or {}).get("actions", []):
            if action.get("kind") == "mirred" and action.get("mirred_action", action.get("eaction")) in ("redirect", None):
                name = action.get("to_dev") or action.get("dev")
                if isinstance(name, str) and observe.DEVICE.fullmatch(name):
                    devices.add(name)
    return devices


def snapshot(router, directory, when, manual=None, fixture_name=None):
    target = directory / f"queues-{when}.json"
    try:
        if manual is not None:
            data = observe.read_json(manual / f"{fixture_name}-{when}.json")
            if not isinstance(data.get("qdiscs"), list) or not data.get("observed_at"):
                raise ValueError("a manual snapshot needs observed_at and qdiscs")
            data["source"] = "operator snapshot"
        elif router.get("ssh_alias"):
            args = observe.ssh_command(router["ssh_alias"], router["wan_network"],
                                       router.get("upload_device") or "auto")
            output = observe.query(args, script=QUEUE_SCRIPT, timeout=8)
            device, _, payload = output.partition("\n")
            queues, _, filters = payload.partition("---filters---")
            filters, _, classes = filters.partition("---classes---")
            discovered = redirects(json.loads(filters))
            try:
                classes = json.loads(classes)
            except ValueError:
                classes = []
            data = {"source": "SSH", "observed_at": observe.now(), "wan_device": device.strip() or None,
                    "qdiscs": json.loads(queues), "ingress_filters": json.loads(filters), "classes": classes,
                    "download_device": next(iter(discovered)) if len(discovered) == 1 else None}
        else:
            data = {"source": "unavailable", "reason": "No router observation was enabled."}
        if "qdiscs" in data:
            data["upload_device"] = router.get("upload_device") or data.get("upload_device") or data.get("wan_device")
            data["download_device"] = router.get("download_device") or data.get("download_device")
    except (OSError, ValueError, TypeError, AttributeError) as error:
        data = {"source": "unavailable", "observed_at": observe.now(),
                "reason": "The router queue observation could not be collected."}
    try:
        observe.save_json(target, data)
    except OSError:
        print(f"Warning: could not save the {when} queue observation.", file=sys.stderr)
    return data


def cpu_start(router, directory, seconds):
    if not router.get("ssh_alias"):
        return None
    target = directory / "router-cpu.log"
    command = observe.ssh_command(router["ssh_alias"], str(seconds))
    try:
        with target.open("wb") as raw, (directory / "router-cpu.stderr.log").open("wb") as errors:
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=raw, stderr=errors,
                                       start_new_session=os.name == "posix")
            try:
                process.stdin.write(CPU_SCRIPT.encode("ascii"))
                process.stdin.close()
            except (OSError, KeyboardInterrupt):
                stop(process)
                raise
            return process
    except OSError:
        return None


def read_cpu(path, started, end):
    if not path.is_file():
        return None
    frames = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.isdigit():
            frames.append((int(line), {}))
        elif frames and re.match(r"^cpu[0-9]+\s", line):
            fields = line.split()
            try:
                values = [int(value) for value in fields[1:9]]
                if len(values) >= 7:
                    frames[-1][1][fields[0]] = values
            except ValueError:
                continue
    samples = {}
    for (first, left), (last, right) in zip(frames, frames[1:]):
        if first < started or last > end or not 1 <= last - first <= 3:
            continue
        for core in left.keys() & right.keys():
            delta = [y - x for x, y in zip(left[core], right[core])]
            total = sum(delta)
            if total <= 0 or any(value < 0 for value in delta):
                continue
            busy = 100 * (1 - (delta[3] + delta[4]) / total)
            samples.setdefault(core, []).append((busy, 100 * delta[6] / total))
    if not samples:
        return None
    core = max(samples, key=lambda key: (median(busy for busy, _ in samples[key]), key))
    metrics = {}
    for name, readings in samples.items():
        usage = sorted(busy for busy, _ in readings)
        pos = .95 * (len(usage) - 1)
        p95 = usage[int(pos)] + (usage[min(int(pos) + 1, len(usage) - 1)] - usage[int(pos)]) * (pos % 1)
        metrics[name] = {"samples": len(readings), "p95_utilization_percent": round(p95, 2),
                         "median_utilization_percent": round(median(usage), 2),
                         "median_softirq_percent": round(median(soft for _, soft in readings), 2),
                         "sustained_saturation": len(usage) >= 3 and sum(value >= 95 for value in usage) >= .8 * len(usage)}
    return {"busiest_core": core, "cores": metrics}


def queue_entry(snapshot, direction):
    device = snapshot.get(f"{direction}_device")
    rows = [row for row in snapshot.get("qdiscs", []) if row.get("dev") == device]
    # Count traffic at CAKE or the HTB root. fq_codel children below HTB carry the same bytes.
    entries = [row for row in rows if row.get("root") is True and row.get("kind") in ("cake", "htb")]
    return entries[0] if device and len(entries) == 1 else None


def rate_mbps(snapshot, row, direction):
    manual = (snapshot.get("configured_mbps") or {}).get(direction)
    if type(manual) in (float, int) and 0 <= manual <= 10000:
        return manual
    if row["kind"] == "cake":
        rate = (row.get("options") or {}).get("bandwidth")
    else:
        classes = [item for item in snapshot.get("classes", []) if item.get("dev") == row["dev"]
                   and item.get("kind") == "htb" and (item.get("root") or item.get("parent") == row.get("handle"))]
        rate = (classes[0].get("options") or {}).get("ceil") if len(classes) == 1 else None
    # iproute2's tc JSON prints numeric rates in bytes per second.
    return rate * 8 / 1e6 if type(rate) is int and rate >= 0 else None


def counters(row):
    stats = row.get("stats") or row
    values = {key: stats.get(key) for key in ("bytes", "drops", "overlimits", "marks")}
    if values["marks"] is None:
        tins = (row.get("xstats") or {}).get("tins", [])
        marks = [entry.get("ecn_mark", entry.get("ecn_marks")) for entry in tins]
        if marks and all(type(value) is int for value in marks):
            values["marks"] = sum(marks)
    return {key: value if type(value) is int and value >= 0 else None for key, value in values.items()}


def epoch(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("timestamps must include a UTC offset")
    return stamp.timestamp()


def brackets_trial(before, after, timing):
    try:
        pre, post = epoch(before["observed_at"]), epoch(after["observed_at"])
        started, ended = epoch(timing["started"]), epoch(timing["ended"])
        return started - 30 <= pre <= started <= ended <= post <= ended + 30
    except (KeyError, ValueError, AttributeError, TypeError):
        return False


def queue_deltas(before, after, timing, discipline=None):
    result = {}
    if not brackets_trial(before, after, timing):
        return {key: {"reason": "Missing or stale queue observations."} for key in ("download", "upload")}
    if before.get("wan_device") != after.get("wan_device"):
        return {key: {"reason": "The effective WAN device changed."} for key in ("download", "upload")}
    for direction in ("download", "upload"):
        one, two = queue_entry(before, direction), queue_entry(after, direction)
        if not (one and two and one.get("handle") and
                all(one.get(key) == two.get(key) for key in ("dev", "handle", "kind", "options"))):
            result[direction] = {"reason": "Queue devices, handles or settings are missing or changed."}
            continue
        if discipline and discipline.lower().split()[0] in ("cake", "htb") and (
                one["kind"] != discipline.lower().split()[0]):
            result[direction] = {"reason": "Observed queue discipline differs from the plan."}
            continue
        first_rate, last_rate = rate_mbps(before, one, direction), rate_mbps(after, two, direction)
        if first_rate is not None and last_rate is not None and first_rate != last_rate:
            result[direction] = {"reason": "The observed shaper rate changed during the trial."}
            continue
        left, right = counters(one), counters(two)
        if any(right[key] is not None and left[key] is not None and right[key] < left[key] for key in left):
            result[direction] = {"reason": "Queue counters reset during the trial."}
            continue
        result[direction] = {key: right[key] - left[key] if None not in (left[key], right[key]) else None
                             for key in left}
        result[direction].update(device=one["dev"], handle=one["handle"], kind=one["kind"],
                                 observed_rate_mbps=last_rate if last_rate is not None else first_rate)
    return result
